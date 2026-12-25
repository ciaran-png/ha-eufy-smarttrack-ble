"""Wire protocol, address derivation, decoders, debounce and manifest parity."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import struct

import pytest

from custom_components.eufy_smarttrack_ble.const import DEFAULT_RING_DURATION
from custom_components.eufy_smarttrack_ble.models import SmartTrackState
from custom_components.eufy_smarttrack_ble.protocol import (
    APPLE_COMPANY_ID,
    BATTERY_LEVELS,
    CMD_CONNECT,
    CMD_RING,
    FIND_PHONE_IBEACON_PREFIX,
    RING_START_PAYLOAD,
    RING_STOP_PAYLOAD,
    UUID_CHAR_BATTERY,
    UUID_CHAR_FIRMWARE,
    UUID_CHAR_MANUFACTURER,
    UUID_CHAR_MODEL,
    UUID_CHAR_TX_POWER,
    UUID_COMMAND_PIPE,
    UUID_FIND_MY,
    BurstDebouncer,
    FrameAssembler,
    SmartTrackProtocolError,
    build_connect_frame,
    build_frame,
    build_ring_frame,
    decode_ascii,
    decode_battery_state,
    decode_firmware,
    decode_tx_power,
    derive_button_address,
    is_button_burst,
    is_find_phone_advertisement,
    is_smarttrack_advertisement,
    normalize_mac,
    parse_frame,
    reply_cmd,
    short_id_from_local_name,
    xor8,
)

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "eufy_smarttrack_ble"

# Frames captured from hardware and published in docs/protocol-spec.md.
RING_START_FRAME = bytes.fromhex("ff091a0003000100e45b41ec057ed63196b7cfaebe3c22eca2ce")
RING_STOP_FRAME = bytes.fromhex("ff091a0003000100e47b1f4d8bb6446e22a23f8ed0fd9279d615")
CONNECT_REPLY_FRAME = bytes.fromhex("ff090e00030001080100a1010053")
RING_REPLY_FRAME = bytes.fromhex("ff091a0003000108e4589cadcde8266223e9ead5ff1f26ba42c1")


# --- FF09 framing ---------------------------------------------------------


def test_xor8() -> None:
    assert xor8(b"") == 0
    assert xor8(b"\xff") == 0xFF
    assert xor8(b"\xff\x09\x0a") == 0xFF ^ 0x09 ^ 0x0A
    assert xor8(RING_START_FRAME[:-1]) == 0xCE
    assert xor8(RING_START_FRAME) == 0  # a valid frame XORs to zero


def test_ring_frames_match_hardware_captures_byte_for_byte() -> None:
    assert build_frame(CMD_RING, RING_START_PAYLOAD) == RING_START_FRAME
    assert build_frame(CMD_RING, RING_STOP_PAYLOAD) == RING_STOP_FRAME
    assert build_ring_frame(start=True) == RING_START_FRAME
    assert build_ring_frame(start=False) == RING_STOP_FRAME
    assert len(RING_START_FRAME) == len(RING_STOP_FRAME) == 26


def test_frame_layout() -> None:
    frame = build_frame(0x00E4, b"\x01\x02\x03")
    assert frame[:2] == b"\xff\x09"
    assert struct.unpack("<H", frame[2:4])[0] == len(frame) == 13  # u16 little-endian
    assert frame[4:7] == b"\x03\x00\x01"
    assert frame[7:9] == b"\x00\xe4"  # command id is big-endian
    assert frame[9:-1] == b"\x01\x02\x03"
    assert frame[-1] == xor8(frame[:-1])
    # An empty payload still gets a header and checksum.
    assert build_frame(0x0003) == bytes.fromhex("ff090a000300010003fd")


def test_connect_frame_carries_little_endian_unix_time() -> None:
    frame = build_connect_frame(0x65432100)
    assert len(frame) == 18
    assert frame[:9] == bytes.fromhex("ff0912000300010001")
    assert frame[9:17] == b"\xa1\x04" + struct.pack("<I", 0x65432100) + b"\xa2\x00"
    assert frame[9:17] == bytes.fromhex("a10400214365a200")
    assert frame[-1] == xor8(frame[:-1])
    parsed = parse_frame(frame)
    assert parsed.cmd == CMD_CONNECT and not parsed.is_reply
    # A clock past 2106 must not raise; the field is 32 bits wide.
    assert len(build_connect_frame(2**32 + 5)) == 18


def test_parse_replies_from_hardware() -> None:
    connect = parse_frame(CONNECT_REPLY_FRAME)
    assert connect.cmd == 0x0801 == reply_cmd(CMD_CONNECT)
    assert connect.is_reply
    assert connect.payload == bytes.fromhex("00a10100")

    ring = parse_frame(RING_REPLY_FRAME)
    assert ring.cmd == 0x08E4 == reply_cmd(CMD_RING)
    assert len(ring.payload) == 16


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"\xff\x09\x0a", "too short"),
        (b"\xfe" + RING_START_FRAME[1:], "magic"),
        (RING_START_FRAME + b"\x00", "declared length"),
        (RING_START_FRAME[:-1] + b"\x00", "checksum"),
    ],
)
def test_parse_frame_rejects_malformed(raw: bytes, message: str) -> None:
    with pytest.raises(SmartTrackProtocolError, match=message):
        parse_frame(raw)


def test_build_frame_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError):
        build_frame(0x10000)
    with pytest.raises(ValueError):
        build_frame(CMD_RING, bytes(600))


def test_assembler_whole_split_and_coalesced_frames() -> None:
    assembler = FrameAssembler()
    assert [f.cmd for f in assembler.feed(CONNECT_REPLY_FRAME)] == [0x0801]

    # Split across three indications, mid-header and mid-payload.
    assert assembler.feed(RING_REPLY_FRAME[:3]) == []
    assert assembler.feed(RING_REPLY_FRAME[3:20]) == []
    assert [f.cmd for f in assembler.feed(RING_REPLY_FRAME[20:])] == [0x08E4]

    # Two frames in one indication.
    both = assembler.feed(CONNECT_REPLY_FRAME + RING_REPLY_FRAME)
    assert [f.cmd for f in both] == [0x0801, 0x08E4]


def test_assembler_resynchronises_after_garbage_and_bad_checksum() -> None:
    assembler = FrameAssembler()
    corrupt = RING_REPLY_FRAME[:-1] + b"\x00"
    frames = assembler.feed(b"\x00\x01\xff" + corrupt + b"junk" + CONNECT_REPLY_FRAME)
    assert [f.cmd for f in frames] == [0x0801]
    # A lone 0xFF is kept: it may be the first byte of the next frame's magic.
    assert assembler.feed(b"\xff") == []
    assert [f.cmd for f in assembler.feed(CONNECT_REPLY_FRAME[1:])] == [0x0801]
    # An absurd declared length is skipped rather than waited for.
    assert assembler.feed(b"\xff\x09\xff\xff") == []
    assert [f.cmd for f in assembler.feed(RING_REPLY_FRAME)] == [0x08E4]


# --- Addresses ------------------------------------------------------------


@pytest.mark.parametrize(
    ("base", "button"),
    [
        ("AA:BB:CC:00:00:01", "AA:BB:CC:01:01:02"),
        ("AA:BB:CC:12:34:56", "AA:BB:CC:13:35:57"),
        # Each byte wraps on its own; there is no carry into the next byte.
        ("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DE:EF:00"),
        ("AA:BB:CC:FF:FF:FF", "AA:BB:CC:00:00:00"),
        ("AA:BB:CC:00:FF:00", "AA:BB:CC:01:00:01"),
        ("aa-bb-cc-7f-80-fe", "AA:BB:CC:80:81:FF"),
    ],
)
def test_button_address_is_base_plus_one_per_low_byte(base: str, button: str) -> None:
    assert derive_button_address(base) == button
    # The upper three bytes never change.
    assert derive_button_address(base)[:8] == normalize_mac(base)[:8]


def test_button_address_differs_from_plain_integer_addition() -> None:
    """+0x010101 on the 24-bit value would carry; the tag does not."""
    base = "AA:BB:CC:00:00:FF"
    as_integer = (0x0000FF + 0x010101) & 0xFFFFFF  # 0x010200
    assert as_integer == 0x010200
    assert derive_button_address(base) == "AA:BB:CC:01:01:00"


@pytest.mark.parametrize(
    "raw",
    [
        "aa:bb:cc:dd:ee:ff",
        "AA-BB-CC-DD-EE-FF",
        "aabbccddeeff",
        "AABB.CCDD.EEFF",
        "  aa bb cc dd ee ff ",
    ],
)
def test_normalize_mac_accepts_common_formats(raw: str) -> None:
    assert normalize_mac(raw) == "AA:BB:CC:DD:EE:FF"


@pytest.mark.parametrize(
    "raw", ["", "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:00", "gg:bb:cc:dd:ee:ff", "T87B0_ABCD"]
)
def test_normalize_mac_rejects_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_mac(raw)


# --- Advertisement classification -----------------------------------------


def test_smarttrack_recognised_by_name_or_find_my_product_prefix() -> None:
    pairing = bytes.fromhex("3815cc15133bedb70100") + bytes(11)
    assert is_smarttrack_advertisement("T87B0_ABCD", {})
    assert is_smarttrack_advertisement("T87B0", None)
    assert is_smarttrack_advertisement(None, {UUID_FIND_MY: pairing})
    assert is_smarttrack_advertisement("", {UUID_FIND_MY: b"\x38\x15"})


def test_other_find_my_accessories_are_rejected() -> None:
    # Same service data UUID as an AirTag in pairing mode, different product bytes.
    assert not is_smarttrack_advertisement(None, {UUID_FIND_MY: bytes.fromhex("0719") + bytes(19)})
    assert not is_smarttrack_advertisement("AirTag", {UUID_FIND_MY: b"\x15\x38"})
    assert not is_smarttrack_advertisement(None, {UUID_FIND_MY: b"\x38"})
    assert not is_smarttrack_advertisement("Keys", {})
    assert not is_smarttrack_advertisement(None, None)


def test_button_burst_from_a_known_tag_accepts_any_uuid() -> None:
    """A never-paired tag's double press, 12/17/2026: same shape, another UUID."""
    other_uuid = bytes.fromhex("0215") + bytes(range(16)) + bytes.fromhex("01020304c4")
    assert is_button_burst({APPLE_COMPANY_ID: other_uuid})
    assert is_button_burst({APPLE_COMPANY_ID: FIND_PHONE_IBEACON_PREFIX})
    assert is_button_burst({})
    assert not is_button_burst({APPLE_COMPANY_ID: other_uuid[:-1]})
    assert not is_button_burst({APPLE_COMPANY_ID: other_uuid[:-5] + bytes(5)})
    assert not is_button_burst({APPLE_COMPANY_ID: bytes.fromhex("1219") + bytes(25)})


def test_find_phone_burst_recognition() -> None:
    assert len(FIND_PHONE_IBEACON_PREFIX) == 18
    ibeacon = FIND_PHONE_IBEACON_PREFIX + bytes.fromhex("01020304c4")
    assert is_find_phone_advertisement({APPLE_COMPANY_ID: ibeacon})
    assert is_find_phone_advertisement({76: FIND_PHONE_IBEACON_PREFIX})
    # A scanner that strips Apple manufacturer data still counts.
    assert is_find_phone_advertisement({})
    assert is_find_phone_advertisement(None)
    assert is_find_phone_advertisement({0x0757: b"\x01"})
    # Any other Apple payload from that address does not.
    other_ibeacon = bytes.fromhex("0215") + bytes(16) + bytes.fromhex("01020304c4")
    assert not is_find_phone_advertisement({76: other_ibeacon})
    assert not is_find_phone_advertisement({76: bytes.fromhex("1219") + bytes(25)})


def test_short_id_from_local_name() -> None:
    assert short_id_from_local_name("T87B0_ABCD") == "ABCD"
    assert short_id_from_local_name("T87B0_0a1f") == "0A1F"
    assert short_id_from_local_name("T87B0") is None
    assert short_id_from_local_name("T87B0_") is None
    assert short_id_from_local_name("Other_ABCD") is None
    assert short_id_from_local_name(None) is None


# --- Characteristic decoders ----------------------------------------------


@pytest.mark.parametrize(
    ("raw", "level", "percent", "low"),
    [
        (b"\x00", "full", 100, False),
        (b"\x01", "medium", 60, False),
        (b"\x02", "low", 25, True),
        (b"\x03", "critical", 5, True),
    ],
)
def test_battery_mapping(raw: bytes, level: str, percent: int, low: bool) -> None:
    reading = decode_battery_state(raw)
    assert reading is not None
    assert (reading.level, reading.percent, reading.low) == (level, percent, low)

    state = SmartTrackState(name="Keys", battery_level=level)
    assert state.battery_percent == percent
    assert state.battery_low is low


def test_battery_unknown_values() -> None:
    assert decode_battery_state(b"\x04") is None
    assert decode_battery_state(b"\xff") is None
    assert decode_battery_state(b"") is None
    assert decode_battery_state(None) is None
    assert BATTERY_LEVELS == ("full", "medium", "low", "critical")
    unknown = SmartTrackState(name="Keys")
    assert unknown.battery_percent is None and unknown.battery_low is None


def test_firmware_decoding() -> None:
    assert decode_firmware(bytes([0x04, 0x06, 0x02, 0x00])) == "2.6.4"
    assert decode_firmware(bytes([10, 0, 3, 0])) == "3.0.10"
    assert decode_firmware(b"\x04\x06") is None
    assert decode_firmware(None) is None


def test_tx_power_is_signed() -> None:
    assert decode_tx_power(b"\x04") == 4
    assert decode_tx_power(b"\x00") == 0
    assert decode_tx_power(b"\xfc") == -4
    assert decode_tx_power(b"\xec") == -20
    assert decode_tx_power(b"") is None


def test_ascii_decoding_strips_nul_padding() -> None:
    assert decode_ascii(b"Anker Innovations Limited".ljust(64, b"\x00")) == "Anker Innovations Limited"
    assert decode_ascii(b"eufy Security Smart Finder\x00garbage") == "eufy Security Smart Finder"
    assert decode_ascii(bytes(64)) is None
    assert decode_ascii(None) is None


def test_command_pipe_is_not_one_of_the_readable_characteristics() -> None:
    readable = {
        UUID_CHAR_BATTERY,
        UUID_CHAR_FIRMWARE,
        UUID_CHAR_TX_POWER,
        UUID_CHAR_MANUFACTURER,
        UUID_CHAR_MODEL,
    }
    assert len(readable) == 5
    assert UUID_COMMAND_PIPE not in readable
    assert UUID_COMMAND_PIPE == "6e400002-b5a3-f393-e0a9-e50e24dcca9e"


# --- Double-tap burst debounce --------------------------------------------


def _burst(start: float, packets: int = 96, interval: float = 0.15) -> list[float]:
    return [start + i * interval for i in range(packets)]


def test_one_burst_of_96_packets_is_exactly_one_press() -> None:
    debouncer = BurstDebouncer()
    times = _burst(1000.0)
    assert times[-1] - times[0] < 15.0
    assert sum(debouncer.observe(t) for t in times) == 1


def test_each_separate_burst_is_one_press() -> None:
    debouncer = BurstDebouncer()
    presses = 0
    # Back to back (20 s apart), a minute apart, and an hour apart.
    for start in (0.0, 20.0, 80.0, 3680.0):
        presses += sum(debouncer.observe(t) for t in _burst(start))
    assert presses == 4


def test_burst_boundaries() -> None:
    debouncer = BurstDebouncer()
    assert debouncer.observe(100.0) is True
    assert debouncer.observe(104.4) is False  # inside 16 s window & < 12 s gap
    assert debouncer.observe(111.5) is False  # 7.1 s Wi-Fi proxy scan hole: still same burst!
    assert debouncer.observe(115.9) is False  # 15.9 s after the burst started
    assert debouncer.observe(116.0) is True  # 16.0 s after the start: a new press
    assert debouncer.observe(128.0) is True  # 12.0 s of silence: a new press
    assert debouncer.observe(128.1) is False


def test_lossy_burst_and_late_packets() -> None:
    debouncer = BurstDebouncer()
    # Only every 20th packet arrives (3 s apart): still one press.
    assert sum(debouncer.observe(t) for t in _burst(50.0)[::20]) == 1
    # A packet delivered late with an older timestamp never starts a burst.
    assert debouncer.observe(51.0) is False
    assert debouncer.idle_for(70.0) == pytest.approx(70.0 - _burst(50.0)[::20][-1])


def test_debouncer_seed_restores_a_counted_burst() -> None:
    debouncer = BurstDebouncer()
    assert debouncer.idle_for(5.0) is None
    debouncer.seed(burst_start=200.0, last_packet=203.0)
    assert debouncer.observe(204.0) is False
    assert debouncer.observe(216.5) is True


# --- State model ----------------------------------------------------------


def test_state_store_round_trip() -> None:
    now = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
    state = SmartTrackState(
        name="Keys",
        rssi=-55,
        source="scanner",
        scanner_name="Hallway Proxy",
        last_seen=now,
        local_name="T87B0_ABCD",
        manufacturer="Anker Innovations Limited",
        model="eufy Security Smart Finder",
        fw_version="2.6.4",
        battery_level="medium",
        tx_power=4,
        last_poll=now,
        last_button_press=now,
        button_press_count=7,
        ring_duration=12,
    )
    stored = json.loads(json.dumps(state.to_store()))
    # Live-only radio values are not persisted.
    assert not {"rssi", "source", "scanner_name"} & set(stored)

    restored = SmartTrackState(name="Keys")
    restored.restore_from_store(stored)
    assert restored.to_store() == state.to_store()
    assert restored.last_button_press == now
    assert restored.button_press_count == 7
    assert restored.ring_duration == 12
    assert restored.battery_percent == 60
    assert restored.rssi is None


def test_state_restore_ignores_malformed_values() -> None:
    state = SmartTrackState(name="Keys")
    state.restore_from_store(None)
    state.restore_from_store(
        {
            "battery_level": "enormous",
            "tx_power": 900,
            "button_press_count": -1,
            "ring_duration": 31,
            "fw_version": 264,
            "last_button_press": "not a date",
            "last_seen": "2026-01-02T03:04:05",  # naive timestamps are refused
            "last_poll": True,
        }
    )
    assert state == SmartTrackState(name="Keys")
    assert state.ring_duration == DEFAULT_RING_DURATION == 5


def test_presence_window_is_900_seconds() -> None:
    now = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
    state = SmartTrackState(name="Keys")
    assert not state.is_present(now)
    state.last_seen = now - dt.timedelta(seconds=900)
    assert state.is_present(now)
    state.last_seen = now - dt.timedelta(seconds=901)
    assert not state.is_present(now)


# --- Repository metadata --------------------------------------------------


def test_manifest_matches_the_published_contract() -> None:
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    assert manifest["domain"] == "eufy_smarttrack_ble"
    assert manifest["name"] == "eufy SmartTrack BLE"
    assert manifest["version"] == "0.3.0"
    assert manifest["documentation"] == "https://github.com/ciaran-png/ha-eufy-smarttrack-ble"
    assert manifest["issue_tracker"] == f"{manifest['documentation']}/issues"
    assert manifest["codeowners"] == ["@ciaran-png"]
    assert manifest["dependencies"] == ["bluetooth_adapters", "frontend", "http", "lovelace"]
    assert manifest["requirements"] == ["bleak>=0.21.1", "bleak-retry-connector>=3.5.0"]
    assert manifest["iot_class"] == "local_push"
    assert manifest["integration_type"] == "device"
    assert manifest["config_flow"] is True
    matchers = manifest["bluetooth"]
    assert {"local_name": "T87B0*", "connectable": True} in matchers
    assert {"service_uuid": UUID_FIND_MY, "connectable": True} in matchers
    assert {"service_data_uuid": UUID_FIND_MY, "connectable": True} in matchers
    # hassfest wants domain and name first, then the remaining keys sorted.
    keys = list(manifest)
    assert keys[:2] == ["domain", "name"] and keys[2:] == sorted(keys[2:])


def test_translations_mirror_strings() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text())
    english = json.loads((COMPONENT / "translations" / "en.json").read_text())
    assert strings == english
    assert set(strings["entity"]["sensor"]["battery_level"]["state"]) == set(BATTERY_LEVELS)


def test_brand_assets_have_the_documented_sizes() -> None:
    def png_size(name: str) -> tuple[int, int]:
        data = (COMPONENT / "brand" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
        return struct.unpack(">II", data[16:24])

    assert png_size("icon.png") == (256, 256)
    assert png_size("icon@2x.png") == (512, 512)
    width, height = png_size("logo.png")
    width_2x, height_2x = png_size("logo@2x.png")
    assert (width_2x, height_2x) == (width * 2, height * 2)
    assert 128 <= min(width, height) <= 256

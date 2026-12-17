"""Wire protocol for the eufy Security SmartTrack Link (T87B0).

Pure Python with no Home Assistant imports, so it can be tested and reused on
its own. See docs/protocol-spec.md for the capture notes behind every constant.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import struct

# --- GATT layout -----------------------------------------------------------

UUID_SERVICE_COMMAND = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
# Write / indicate pipe for FF09 frames. NEVER issue a GATT read on it.
UUID_COMMAND_PIPE = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"

UUID_SERVICE_INFO = "87290102-3c51-43b1-a1a9-11b9dc38478b"
UUID_CHAR_MANUFACTURER = "6aa50002-6352-4d57-a7b4-003a416fbb0b"
UUID_CHAR_MODEL = "6aa50003-6352-4d57-a7b4-003a416fbb0b"
UUID_CHAR_FIRMWARE = "6aa50007-6352-4d57-a7b4-003a416fbb0b"
UUID_CHAR_BATTERY = "6aa5000a-6352-4d57-a7b4-003a416fbb0b"

UUID_SERVICE_TX_POWER = "00001804-0000-1000-8000-00805f9b34fb"
UUID_CHAR_TX_POWER = "00002a07-0000-1000-8000-00805f9b34fb"

# --- Advertising -----------------------------------------------------------

LOCAL_NAME_PREFIX = "T87B0"
# Find My service data carried while the tag is unpaired / in its pairing window.
UUID_FIND_MY = "0000fd44-0000-1000-8000-00805f9b34fb"
FIND_MY_PRODUCT_PREFIX = b"\x38\x15"

APPLE_COMPANY_ID = 0x004C  # 76
# iBeacon type + length, then UUID 5f848136-ed6f-12e1-91d8-0b73d5de6570.
# Major 0x0102, minor 0x0304 and measured power 0xC4 (-60 dBm) follow it.
FIND_PHONE_IBEACON_PREFIX = bytes.fromhex("02155f848136ed6f12e191d80b73d5de6570")
# A never-paired tag sends the same burst with another UUID (seen 12/17/2026), so
# only the parts around the UUID are the same on every tag.
IBEACON_HEADER = b"\x02\x15"
FIND_PHONE_IBEACON_TAIL = bytes.fromhex("01020304c4")
IBEACON_LENGTH = 23

# A double-tap produces one ~15 s burst of ~96 identical packets.
# Because HA's advertisement-history poll runs every 2 s and Wi-Fi proxies can
# experience multi-second scan gaps, gap is set to 12.0 s so a mid-burst hole
# never splits one physical double-tap into two events.
BURST_WINDOW_SECONDS = 16.0
BURST_GAP_SECONDS = 12.0

# --- FF09 frames -----------------------------------------------------------

FRAME_MAGIC = b"\xff\x09"
FRAME_PATTERN = b"\x03\x00\x01"
FRAME_HEADER_LEN = 9  # magic(2) + length(2) + pattern(3) + cmd(2)
FRAME_MIN_LEN = FRAME_HEADER_LEN + 1
FRAME_MAX_LEN = 512

CMD_CONNECT = 0x0001
CMD_RING = 0x00E4
REPLY_FLAG = 0x0800

RING_START_PAYLOAD = bytes.fromhex("5b41ec057ed63196b7cfaebe3c22eca2")
RING_STOP_PAYLOAD = bytes.fromhex("7b1f4d8bb6446e22a23f8ed0fd9279d6")

# --- Battery ---------------------------------------------------------------

BATTERY_FULL = "full"
BATTERY_MEDIUM = "medium"
BATTERY_LOW = "low"
BATTERY_CRITICAL = "critical"
BATTERY_LEVELS: tuple[str, ...] = (
    BATTERY_FULL,
    BATTERY_MEDIUM,
    BATTERY_LOW,
    BATTERY_CRITICAL,
)


class SmartTrackProtocolError(Exception):
    """A frame or reply did not match the documented protocol."""


@dataclass(frozen=True, slots=True)
class Frame:
    """One decoded FF09 frame."""

    cmd: int
    payload: bytes

    @property
    def is_reply(self) -> bool:
        """Return True when the tag set the reply bit on the command id."""
        return bool(self.cmd & REPLY_FLAG)


@dataclass(frozen=True, slots=True)
class BatteryReading:
    """Decoded battery state characteristic."""

    level: str
    percent: int
    low: bool


_BATTERY_TABLE: dict[int, BatteryReading] = {
    0x00: BatteryReading(BATTERY_FULL, 100, False),
    0x01: BatteryReading(BATTERY_MEDIUM, 60, False),
    0x02: BatteryReading(BATTERY_LOW, 25, True),
    0x03: BatteryReading(BATTERY_CRITICAL, 5, True),
}
BATTERY_PERCENT_BY_LEVEL: dict[str, int] = {
    reading.level: reading.percent for reading in _BATTERY_TABLE.values()
}
BATTERY_LOW_LEVELS: frozenset[str] = frozenset(
    reading.level for reading in _BATTERY_TABLE.values() if reading.low
)


# --- Framing ---------------------------------------------------------------


def xor8(data: bytes) -> int:
    """Return the XOR of every byte in data."""
    result = 0
    for byte in data:
        result ^= byte
    return result


def reply_cmd(cmd: int) -> int:
    """Return the command id the tag answers a request with."""
    return cmd | REPLY_FLAG


def build_frame(cmd: int, payload: bytes = b"") -> bytes:
    """Build ``ff 09 <len_u16_le> 03 00 01 <cmd_u16_be> <payload> <xor8>``."""
    if not 0 <= cmd <= 0xFFFF:
        raise ValueError(f"command id out of range: {cmd!r}")
    total_len = FRAME_HEADER_LEN + len(payload) + 1
    if total_len > FRAME_MAX_LEN:
        raise ValueError(f"payload too long: {len(payload)} bytes")
    body = (
        FRAME_MAGIC
        + struct.pack("<H", total_len)
        + FRAME_PATTERN
        + struct.pack(">H", cmd)
        + bytes(payload)
    )
    return body + bytes([xor8(body)])


def parse_frame(raw: bytes) -> Frame:
    """Decode and validate one complete FF09 frame."""
    raw = bytes(raw)
    if len(raw) < FRAME_MIN_LEN:
        raise SmartTrackProtocolError(f"frame too short ({len(raw)} bytes)")
    if raw[:2] != FRAME_MAGIC:
        raise SmartTrackProtocolError("bad frame magic")
    (declared_len,) = struct.unpack("<H", raw[2:4])
    if declared_len != len(raw):
        raise SmartTrackProtocolError(
            f"declared length {declared_len} does not match {len(raw)} bytes"
        )
    if xor8(raw[:-1]) != raw[-1]:
        raise SmartTrackProtocolError("bad frame checksum")
    (cmd,) = struct.unpack(">H", raw[7:9])
    return Frame(cmd=cmd, payload=raw[FRAME_HEADER_LEN:-1])


class FrameAssembler:
    """Turn a stream of indication chunks into validated frames.

    Frames normally arrive whole (the tag negotiates a 247-byte MTU), but a
    small buffer keeps a split or coalesced indication from being lost. Bytes
    that cannot belong to a frame are dropped so the stream resynchronises.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, chunk: bytes) -> list[Frame]:
        """Add received bytes and return every complete, valid frame."""
        self._buffer.extend(chunk)
        frames: list[Frame] = []
        while True:
            start = self._buffer.find(FRAME_MAGIC)
            if start < 0:
                # Keep a trailing 0xFF: it may be the first half of the magic.
                keep = 1 if self._buffer[-1:] == FRAME_MAGIC[:1] else 0
                del self._buffer[: len(self._buffer) - keep]
                return frames
            if start:
                del self._buffer[:start]
            if len(self._buffer) < 4:
                return frames
            (declared_len,) = struct.unpack("<H", self._buffer[2:4])
            if not FRAME_MIN_LEN <= declared_len <= FRAME_MAX_LEN:
                del self._buffer[:2]
                continue
            if len(self._buffer) < declared_len:
                return frames
            candidate = bytes(self._buffer[:declared_len])
            try:
                frames.append(parse_frame(candidate))
            except SmartTrackProtocolError:
                del self._buffer[:2]
                continue
            del self._buffer[:declared_len]


def build_connect_frame(unix_time: int) -> bytes:
    """Build the 0x0001 CONNECT handshake: TLV A1 = u32 LE time, A2 = empty."""
    payload = b"\xa1\x04" + struct.pack("<I", unix_time & 0xFFFFFFFF) + b"\xa2\x00"
    return build_frame(CMD_CONNECT, payload)


def build_ring_frame(*, start: bool) -> bytes:
    """Build the 0x00E4 buzzer frame that starts or stops the ring."""
    return build_frame(CMD_RING, RING_START_PAYLOAD if start else RING_STOP_PAYLOAD)


# --- Addresses -------------------------------------------------------------

_MAC_SEPARATORS = re.compile(r"[\s:.\-]")
_MAC_HEX = re.compile(r"[0-9A-F]{12}")


def normalize_mac(value: str) -> str:
    """Return a MAC as ``AA:BB:CC:DD:EE:FF`` or raise ValueError.

    Accepts colons, hyphens, dots, spaces or no separators, in any case.
    """
    compact = _MAC_SEPARATORS.sub("", str(value)).upper()
    if not _MAC_HEX.fullmatch(compact):
        raise ValueError(f"not a Bluetooth MAC address: {value!r}")
    return ":".join(compact[i : i + 2] for i in range(0, 12, 2))


def derive_button_address(base_address: str) -> str:
    """Return the address the double-tap iBeacon burst is sent from.

    Each of the three low address bytes is incremented by one, modulo 256,
    with no carry between bytes.
    """
    b0, b1, b2, b3, b4, b5 = bytes.fromhex(normalize_mac(base_address).replace(":", ""))
    return (
        f"{b0:02X}:{b1:02X}:{b2:02X}:"
        f"{(b3 + 1) & 0xFF:02X}:{(b4 + 1) & 0xFF:02X}:{(b5 + 1) & 0xFF:02X}"
    )


# --- Advertisement classification ------------------------------------------


def is_smarttrack_advertisement(
    local_name: str | None, service_data: dict[str, bytes] | None
) -> bool:
    """Return True for a SmartTrack Link, False for other Find My accessories."""
    if local_name and local_name.startswith(LOCAL_NAME_PREFIX):
        return True
    find_my = (service_data or {}).get(UUID_FIND_MY)
    return find_my is not None and bytes(find_my).startswith(FIND_MY_PRODUCT_PREFIX)


def is_button_burst(manufacturer_data: dict[int, bytes] | None) -> bool:
    """Return True for a double-press advert heard from a known tag's button address.

    The address already says which tag it is, so the iBeacon UUID may be any.
    """
    if is_find_phone_advertisement(manufacturer_data):
        return True
    apple = bytes((manufacturer_data or {}).get(APPLE_COMPANY_ID, b""))
    return (
        len(apple) == IBEACON_LENGTH
        and apple.startswith(IBEACON_HEADER)
        and apple.endswith(FIND_PHONE_IBEACON_TAIL)
    )


def is_find_phone_advertisement(manufacturer_data: dict[int, bytes] | None) -> bool:
    """Return True when an advert from the button address is the double-tap burst.

    Scanners that drop Apple manufacturer data still count: nothing else
    transmits from the derived address. A different Apple payload does not.
    """
    apple = (manufacturer_data or {}).get(APPLE_COMPANY_ID)
    if apple is None:
        return True
    return bytes(apple).startswith(FIND_PHONE_IBEACON_PREFIX)


def short_id_from_local_name(local_name: str | None) -> str | None:
    """Return ``XXXX`` from ``T87B0_XXXX``, or None."""
    if not local_name or not local_name.startswith(LOCAL_NAME_PREFIX):
        return None
    _, sep, suffix = local_name.partition("_")
    suffix = suffix.strip()
    return suffix.upper() if sep and suffix else None


# --- Characteristic decoders -----------------------------------------------


def decode_battery_state(raw: bytes | None) -> BatteryReading | None:
    """Decode the 1-byte battery state characteristic."""
    if not raw:
        return None
    return _BATTERY_TABLE.get(raw[0])


def decode_firmware(raw: bytes | None) -> str | None:
    """Decode the 4-byte firmware characteristic (``04 06 02 00`` -> ``2.6.4``)."""
    if raw is None or len(raw) < 3:
        return None
    return f"{raw[2]}.{raw[1]}.{raw[0]}"


def decode_tx_power(raw: bytes | None) -> int | None:
    """Decode the signed 1-byte TX power level in dBm."""
    if not raw:
        return None
    return struct.unpack("b", bytes(raw[:1]))[0]


def decode_ascii(raw: bytes | None) -> str | None:
    """Decode a NUL-padded ASCII characteristic."""
    if not raw:
        return None
    text = bytes(raw).split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    return text or None


# --- Double-tap burst debounce ---------------------------------------------


class BurstDebouncer:
    """Collapse one ~15 s, ~96-packet iBeacon burst into a single press.

    A packet starts a new burst when at least ``window`` seconds have passed
    since the current burst started, or at least ``gap`` seconds since the
    last packet. All times are monotonic seconds.
    """

    def __init__(
        self, window: float = BURST_WINDOW_SECONDS, gap: float = BURST_GAP_SECONDS
    ) -> None:
        self.window = window
        self.gap = gap
        self.burst_start: float | None = None
        self.last_packet: float | None = None

    def seed(self, *, burst_start: float | None, last_packet: float | None) -> None:
        """Restore state for a burst that was already counted (e.g. before a reload)."""
        self.burst_start = burst_start
        self.last_packet = last_packet

    def observe(self, now: float) -> bool:
        """Record a packet seen at ``now`` and return True if it is a new press."""
        is_new = (
            self.burst_start is None
            or self.last_packet is None
            or now - self.burst_start >= self.window
            or now - self.last_packet >= self.gap
        )
        if is_new:
            self.burst_start = now
        if self.last_packet is None or now > self.last_packet:
            self.last_packet = now
        return is_new

    def idle_for(self, now: float) -> float | None:
        """Return seconds since the last packet, or None if none was seen."""
        if self.last_packet is None:
            return None
        return now - self.last_packet

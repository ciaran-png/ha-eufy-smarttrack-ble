"""Coordinator and entity behaviour against a real Home Assistant core.

The Bluetooth manager is Home Assistant's own, so these tests see the same
advertisement de-duplication a live install does. GATT is a scripted fake tag.
"""
from __future__ import annotations

import logging

import asyncio
from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

from bleak import BleakClient
from bleak.exc import BleakError
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
import pytest

from custom_components.eufy_smarttrack_ble.const import (
    BUTTON_POLL_INTERVAL_SECONDS,
    CACHE_REFRESH_INTERVAL_SECONDS,
    DOMAIN,
    TELEMETRY_POLL_INTERVAL_SECONDS,
)
from custom_components.eufy_smarttrack_ble.coordinator import (
    SmartTrackCoordinator,
    scanner_friendly_name,
)
from custom_components.eufy_smarttrack_ble.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.eufy_smarttrack_ble.protocol import (
    CMD_CONNECT,
    RING_START_PAYLOAD,
    RING_STOP_PAYLOAD,
    UUID_CHAR_BATTERY,
    UUID_CHAR_FIRMWARE,
    UUID_CHAR_MANUFACTURER,
    UUID_CHAR_MODEL,
    UUID_CHAR_TX_POWER,
    UUID_COMMAND_PIPE,
    parse_frame,
)

from .common import (
    SCANNER_SOURCE,
    TAG_ADDRESS,
    TAG_BUTTON_ADDRESS,
    TAG_LOCAL_NAME,
    FakeTag,
    MockConfigEntry,
    async_fire_time_changed,
    button_advert,
    idle_advert,
    inject,
    make_entry,
    setup_entry,
)

pytestmark = pytest.mark.usefixtures("bt")

RING_START_FRAME = bytes.fromhex("ff091a0003000100e45b41ec057ed63196b7cfaebe3c22eca2ce")
RING_STOP_FRAME = bytes.fromhex("ff091a0003000100e47b1f4d8bb6446e22a23f8ed0fd9279d615")
FAST_READS = [UUID_CHAR_BATTERY, UUID_CHAR_FIRMWARE, UUID_CHAR_TX_POWER]
ALL_READS = [*FAST_READS, UUID_CHAR_MANUFACTURER, UUID_CHAR_MODEL]


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    """Look an entity up by its unique id."""
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{TAG_ADDRESS}_{key}")
    assert found is not None, (platform, key)
    return found


def state_of(hass: HomeAssistant, platform: str, key: str) -> str:
    state = hass.states.get(entity_id(hass, platform, key))
    assert state is not None
    return state.state


async def tick(hass: HomeAssistant, seconds: float = BUTTON_POLL_INTERVAL_SECONDS + 0.5) -> None:
    """Let the coordinator's interval timers fire."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def refresh_tick(hass: HomeAssistant) -> None:
    await tick(hass, CACHE_REFRESH_INTERVAL_SECONDS + 1)
    await hass.async_block_till_done(wait_background_tasks=True)


async def press(hass: HomeAssistant, key: str) -> None:
    await hass.services.async_call(
        "button", "press", {ATTR_ENTITY_ID: entity_id(hass, "button", key)}, blocking=True
    )


async def setup_tag_in_range(hass: HomeAssistant, tag: FakeTag) -> MockConfigEntry:
    """Set the entry up, let the tag be heard and finish the initial telemetry poll."""
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, idle_advert())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.connections == 1
    tag.reset()
    return entry


def coordinator_of(entry: MockConfigEntry) -> SmartTrackCoordinator:
    return entry.runtime_data


# --- Setup and entities ---------------------------------------------------


async def test_setup_creates_every_entity_without_connecting(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """A sleeping tag sets up cleanly; nothing connects until it is heard."""
    entry = make_entry()
    await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert tag.connect_calls == []

    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert sorted(e.entity_id for e in entries) == [
        "binary_sensor.keys_battery_low",
        "button.keys_refresh_telemetry",
        "button.keys_ring_tag",
        "button.keys_stop_ring",
        "device_tracker.keys",
        "event.keys_button",
        "number.keys_ring_duration",
        "sensor.keys_battery",
        "sensor.keys_battery_level",
        "sensor.keys_button_press_count",
        "sensor.keys_last_button_press",
        "sensor.keys_last_seen",
        "sensor.keys_nearest_scanner",
        "sensor.keys_signal_strength",
        "sensor.keys_tx_power",
        "switch.keys_stops_on_command",
    ]
    assert all(e.disabled_by is None for e in entries)

    assert hass.states.get("sensor.keys_battery").state == STATE_UNKNOWN
    assert hass.states.get("sensor.keys_button_press_count").state == "0"
    assert hass.states.get("device_tracker.keys").state == "not_home"
    assert hass.states.get("event.keys_button").state == STATE_UNKNOWN
    assert hass.states.get("number.keys_ring_duration").state == "5"
    assert hass.states.get("switch.keys_stops_on_command").state == "on"

    coordinator = coordinator_of(entry)
    assert coordinator.address == TAG_ADDRESS
    assert coordinator.button_address == TAG_BUTTON_ADDRESS


async def test_entity_metadata(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    await refresh_tick(hass)

    def attrs(eid: str) -> dict[str, Any]:
        return dict(hass.states.get(eid).attributes)

    assert attrs("button.keys_ring_tag")["icon"] == "mdi:bell-ring"
    assert attrs("button.keys_stop_ring")["icon"] == "mdi:bell-off"
    assert attrs("button.keys_refresh_telemetry")["icon"] == "mdi:refresh"

    number = attrs("number.keys_ring_duration")
    assert (number["min"], number["max"], number["step"]) == (0, 30, 1)
    assert number["unit_of_measurement"] == "s"

    event = attrs("event.keys_button")
    assert event["device_class"] == "button"
    assert event["event_types"] == ["double_press"]

    battery = attrs("sensor.keys_battery")
    assert battery["device_class"] == "battery"
    assert battery["unit_of_measurement"] == "%"
    assert battery["state_class"] == "measurement"

    level = attrs("sensor.keys_battery_level")
    assert level["device_class"] == "enum"
    assert level["options"] == ["full", "medium", "low", "critical"]

    assert attrs("sensor.keys_nearest_scanner")["icon"] == "mdi:bluetooth-audio"
    assert attrs("sensor.keys_last_button_press")["device_class"] == "timestamp"
    count = attrs("sensor.keys_button_press_count")
    assert count["icon"] == "mdi:gesture-double-tap"
    assert count["state_class"] == "total_increasing"
    rssi = attrs("sensor.keys_signal_strength")
    assert rssi["device_class"] == "signal_strength"
    assert rssi["unit_of_measurement"] == "dBm"
    assert attrs("sensor.keys_tx_power")["unit_of_measurement"] == "dBm"
    assert attrs("binary_sensor.keys_battery_low")["device_class"] == "battery"
    assert attrs("device_tracker.keys")["source_type"] == "bluetooth_le"

    registry = er.async_get(hass)
    assert registry.async_get("number.keys_ring_duration").entity_category == "config"
    assert registry.async_get("switch.keys_stops_on_command").entity_category == "config"
    for diagnostic in (
        "button.keys_refresh_telemetry",
        "sensor.keys_signal_strength",
        "sensor.keys_tx_power",
    ):
        assert registry.async_get(diagnostic).entity_category == "diagnostic"


async def test_no_raw_address_in_any_state_or_attribute(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    inject(hass, button_advert())
    await refresh_tick(hass)

    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        state = hass.states.get(registered.entity_id)
        text = json.dumps(state.as_dict(), default=str).upper()
        for private in (TAG_ADDRESS, TAG_BUTTON_ADDRESS, TAG_LOCAL_NAME):
            assert private not in text, registered.entity_id


# --- Passive advertisements -----------------------------------------------


async def test_passive_advert_updates_signal_scanner_and_presence(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, idle_advert(rssi=-71))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert state_of(hass, "sensor", "rssi") == "-71"
    # No scanner object is registered for the synthetic source, so the id shows.
    assert state_of(hass, "sensor", "nearest_scanner") == SCANNER_SOURCE
    assert hass.states.get("device_tracker.keys").state == "home"
    state = coordinator_of(entry).state
    assert state.local_name == TAG_LOCAL_NAME
    assert abs((dt_util.utcnow() - state.last_seen).total_seconds()) < 5


async def test_unchanged_idle_adverts_are_picked_up_from_history(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Home Assistant does not call back for identical payloads; the timer covers it."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    first_seen = coordinator.state.last_seen

    calls = 0
    original = coordinator._async_on_base_advertisement

    def counting(*args: Any) -> None:
        nonlocal calls
        calls += 1
        original(*args)

    with patch.object(coordinator, "_async_on_base_advertisement", counting):
        await asyncio.sleep(0.05)
        inject(hass, idle_advert(rssi=-88))
        await hass.async_block_till_done()
    assert calls == 0
    assert state_of(hass, "sensor", "rssi") == "-60"

    await refresh_tick(hass)
    assert state_of(hass, "sensor", "rssi") == "-88"
    assert coordinator.state.last_seen > first_seen


async def test_presence_follows_the_900_second_window(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)

    inject(hass, idle_advert(age=901))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("device_tracker.keys").state == "not_home"
    assert state_of(hass, "sensor", "rssi") == STATE_UNKNOWN
    assert state_of(hass, "sensor", "nearest_scanner") == STATE_UNKNOWN
    assert tag.connect_calls == []  # a stale advert never triggers a connection

    inject(hass, idle_advert(age=0))
    await refresh_tick(hass)
    assert hass.states.get("device_tracker.keys").state == "home"
    assert state_of(hass, "sensor", "rssi") == "-60"


async def test_scanner_friendly_name_resolution(hass: HomeAssistant) -> None:
    class Scanner:
        def __init__(self, name: str | None) -> None:
            self.name = name

    target = "custom_components.eufy_smarttrack_ble.coordinator.bluetooth.async_scanner_by_source"
    with patch(target, return_value=Scanner("Hallway Proxy (AA:BB:CC:00:00:10)")):
        assert scanner_friendly_name(hass, SCANNER_SOURCE) == "Hallway Proxy"
    with patch(target, return_value=Scanner("hci0")):
        assert scanner_friendly_name(hass, SCANNER_SOURCE) == "hci0"
    with patch(target, return_value=Scanner(None)):
        assert scanner_friendly_name(hass, SCANNER_SOURCE) == SCANNER_SOURCE
    with patch(target, return_value=None):
        assert scanner_friendly_name(hass, SCANNER_SOURCE) == SCANNER_SOURCE
    assert scanner_friendly_name(hass, None) is None


# --- Lazy telemetry poll --------------------------------------------------


async def test_initial_poll_reads_metadata_and_battery_but_never_the_pipe(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, idle_advert())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert tag.ops == [
        ("connect",),
        *[("read", uuid) for uuid in ALL_READS],
        ("disconnect",),
    ]
    assert UUID_COMMAND_PIPE not in tag.reads
    args, kwargs = tag.connect_calls[0]
    assert args[0] is BleakClient
    assert args[1].address == TAG_ADDRESS
    assert args[2] == "Keys"
    assert kwargs == {"max_attempts": 3}

    assert state_of(hass, "sensor", "battery") == "100"
    assert state_of(hass, "sensor", "battery_level") == "full"
    assert state_of(hass, "binary_sensor", "battery_low") == "off"
    assert state_of(hass, "sensor", "tx_power") == "4"

    state = coordinator_of(entry).state
    assert state.manufacturer == "Anker Innovations Limited"
    assert state.model == "eufy Security Smart Finder"
    assert state.fw_version == "2.6.4"

    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device is not None
    assert device.sw_version == "2.6.4"
    assert device.manufacturer == "Anker Innovations Limited"
    assert device.model == "SmartTrack Link" and device.model_id == "T87B0"
    assert device.name == "Keys"


async def test_poll_repeats_only_after_twelve_hours(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    state = coordinator_of(entry).state

    inject(hass, idle_advert(rssi=-61))
    await refresh_tick(hass)
    assert tag.connect_calls == []

    state.last_poll -= timedelta(seconds=TELEMETRY_POLL_INTERVAL_SECONDS - 60)
    inject(hass, idle_advert(rssi=-62))
    await refresh_tick(hass)
    assert tag.connect_calls == []

    state.last_poll -= timedelta(seconds=120)
    tag.characteristics[UUID_CHAR_BATTERY] = b"\x01"
    tag.characteristics[UUID_CHAR_FIRMWARE] = bytes([5, 6, 2, 0])
    inject(hass, idle_advert(rssi=-63))
    await refresh_tick(hass)

    assert tag.connections == 1 and tag.disconnects == 1
    assert tag.reads == FAST_READS  # identity strings are already known
    assert state_of(hass, "sensor", "battery") == "60"
    assert state_of(hass, "sensor", "battery_level") == "medium"
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device.sw_version == "2.6.5"


async def test_failed_poll_backs_off_instead_of_retrying_every_advert(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    tag.connect_error = BleakError("out of range")
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, idle_advert())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(tag.connect_calls) == 1

    for rssi in (-61, -62, -63):
        inject(hass, idle_advert(rssi=rssi))
        await refresh_tick(hass)
    assert len(tag.connect_calls) == 1

    coordinator = coordinator_of(entry)
    coordinator._next_telemetry_attempt_mono = 0.0  # the back-off has elapsed
    tag.connect_error = None
    inject(hass, idle_advert(rssi=-64))
    await refresh_tick(hass)
    assert len(tag.connect_calls) == 2
    assert state_of(hass, "sensor", "battery") == "100"


async def test_tag_heard_only_by_a_passive_scanner_is_not_connected_to(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, idle_advert(connectable=False))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert tag.connect_calls == []
    assert hass.states.get("device_tracker.keys").state == "home"
    with pytest.raises(HomeAssistantError, match="is out of reach"):
        await press(hass, "ring")
    assert tag.connect_calls == []


@pytest.mark.parametrize(
    ("raw", "percent", "level", "low"),
    [
        (b"\x00", "100", "full", "off"),
        (b"\x01", "60", "medium", "off"),
        (b"\x02", "25", "low", "on"),
        (b"\x03", "5", "critical", "on"),
    ],
)
async def test_battery_mapping_reaches_the_entities(
    hass: HomeAssistant, tag: FakeTag, raw: bytes, percent: str, level: str, low: str
) -> None:
    tag.characteristics[UUID_CHAR_BATTERY] = raw
    await setup_tag_in_range(hass, tag)
    assert state_of(hass, "sensor", "battery") == percent
    assert state_of(hass, "sensor", "battery_level") == level
    assert state_of(hass, "binary_sensor", "battery_low") == low


async def test_refresh_button_and_unknown_battery_byte(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    tag.characteristics[UUID_CHAR_BATTERY] = b"\x07"  # undocumented value
    tag.characteristics[UUID_CHAR_TX_POWER] = b"\xfc"
    await press(hass, "refresh_telemetry")

    assert tag.ops == [("connect",), *[("read", u) for u in FAST_READS], ("disconnect",)]
    assert state_of(hass, "sensor", "battery") == "100"  # last known level is kept
    assert state_of(hass, "sensor", "tx_power") == "-4"

    for uuid in FAST_READS:
        del tag.characteristics[uuid]
    with pytest.raises(HomeAssistantError, match="did not answer"):
        await press(hass, "refresh_telemetry")
    assert tag.disconnects == 2


# --- Ring and stop --------------------------------------------------------


async def test_ring_gatt_sequence(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator_of(entry).async_set_ring_duration(0)

    before = int(dt_util.utcnow().timestamp())
    await press(hass, "ring")

    kinds = [op[0] for op in tag.ops]
    assert kinds == [
        "connect",
        "start_notify",
        "write",
        "write",
        "stop_notify",
        "read",
        "read",
        "read",
        "disconnect",
    ]
    assert tag.reads == FAST_READS
    assert ("read", UUID_COMMAND_PIPE) not in tag.ops
    assert tag.ops[1] == ("start_notify", UUID_COMMAND_PIPE)
    assert tag.ops[4] == ("stop_notify", UUID_COMMAND_PIPE)

    _, connect_uuid, connect_frame, connect_response = tag.ops[2]
    assert connect_uuid == UUID_COMMAND_PIPE and connect_response is False
    parsed = parse_frame(connect_frame)
    assert parsed.cmd == CMD_CONNECT and len(connect_frame) == 18
    assert parsed.payload[:2] == b"\xa1\x04" and parsed.payload[6:] == b"\xa2\x00"
    sent_time = int.from_bytes(parsed.payload[2:6], "little")
    assert before - 2 <= sent_time <= before + 5

    assert tag.ops[3] == ("write", UUID_COMMAND_PIPE, RING_START_FRAME, False)
    assert tag.ring_payloads == [RING_START_PAYLOAD]
    args, kwargs = tag.connect_calls[0]
    assert args[0] is BleakClient and kwargs == {"max_attempts": 3}


async def test_stop_ring_sends_the_stop_frame(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    await press(hass, "stop_ring")
    assert tag.ops[3] == ("write", UUID_COMMAND_PIPE, RING_STOP_FRAME, False)
    assert tag.reads == []  # stop_ring skips redundant telemetry reads for speed
    assert tag.ring_payloads == [RING_STOP_PAYLOAD]
    assert tag.connections == tag.disconnects == 1


async def test_ring_piggybacks_fresh_telemetry(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    coordinator.state.last_poll -= timedelta(hours=11)
    stale_poll = coordinator.state.last_poll

    tag.characteristics[UUID_CHAR_BATTERY] = b"\x02"
    await press(hass, "ring")

    assert state_of(hass, "sensor", "battery") == "25"
    assert state_of(hass, "binary_sensor", "battery_low") == "on"
    assert coordinator.state.last_poll > stale_poll  # the 12 h poll is pushed back
    assert tag.connections == 1


async def test_ring_still_works_when_a_telemetry_read_fails(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator_of(entry).async_set_ring_duration(0)
    del tag.characteristics[UUID_CHAR_FIRMWARE]
    del tag.characteristics[UUID_CHAR_TX_POWER]
    await press(hass, "ring")
    assert tag.ring_payloads == [RING_START_PAYLOAD]


async def test_replies_split_across_indications_are_reassembled(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator_of(entry).async_set_ring_duration(0)
    tag.split_replies = True
    await press(hass, "ring")
    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert tag.disconnects == 1


@pytest.mark.parametrize(
    ("missing", "message", "writes", "stop_scheduled"),
    [
        ("answer_connect", "no 0x0801 reply", 1, False),
        ("answer_ring", "no 0x08E4 reply", 2, True),
    ],
)
async def test_missing_acknowledgement_fails_and_still_disconnects(
    hass: HomeAssistant,
    tag: FakeTag,
    missing: str,
    message: str,
    writes: int,
    stop_scheduled: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No answer is an error in plain words; the protocol detail goes to the log."""
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_smarttrack_ble")
    entry = await setup_tag_in_range(hass, tag)
    setattr(tag, missing, False)
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="Keys did not answer") as err,
    ):
        await press(hass, "ring")
    assert "0x" not in str(err.value)
    assert message in caplog.text
    ring = hass.states.get("button.keys_ring_tag").attributes
    assert ring["ringing"] is False  # never shown as ringing without an answer

    assert len(tag.writes) == writes
    assert [op[0] for op in tag.ops][-2:] == ["stop_notify", "disconnect"]
    # Without the ring frame there is nothing to stop. Once it was sent the
    # tag may be ringing, answer or not, so the automatic stop is pending.
    assert (coordinator_of(entry)._auto_stop_task is not None) is stop_scheduled


async def test_connection_failure_is_reported(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    tag.connect_error = BleakError("device disappeared")
    with pytest.raises(HomeAssistantError, match="Keys did not answer"):
        await press(hass, "ring")
    assert tag.ops == []


async def test_ring_out_of_range_raises(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_entry(hass, make_entry())
    with pytest.raises(HomeAssistantError, match="Keys is out of reach"):
        await press(hass, "ring")
    assert tag.connect_calls == []


async def test_concurrent_commands_share_one_connection_at_a_time(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    await asyncio.gather(coordinator.async_ring(), coordinator.async_stop_ring())

    kinds = [op[0] for op in tag.ops]
    assert kinds.count("connect") == 2
    first_disconnect = kinds.index("disconnect")
    assert kinds.index("connect", 1) > first_disconnect  # never two links at once
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_STOP_PAYLOAD]


# --- Ring duration and automatic stop -------------------------------------


async def test_ring_duration_number_is_bounded_and_drives_auto_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    number = entity_id(hass, "number", "ring_duration")

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {ATTR_ENTITY_ID: number, "value": 31}, blocking=True
        )
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: number, "value": 1}, blocking=True
    )
    assert hass.states.get(number).state == "1"
    assert coordinator_of(entry).state.ring_duration == 1

    await press(hass, "ring")
    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert coordinator_of(entry)._auto_stop_task is not None

    await hass.async_block_till_done(wait_background_tasks=True)  # ~1 s of real time
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_STOP_PAYLOAD]
    assert tag.connections == tag.disconnects == 1  # the ring's own connection
    assert coordinator_of(entry)._auto_stop_task is None


async def test_ring_whose_answer_is_lost_is_still_stopped_automatically(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """The ring frame went out, so the tag may be ringing without having said so."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(1)
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="Keys did not answer"),
    ):
        await press(hass, "ring")

    assert tag.ring_payloads == [RING_START_PAYLOAD]
    ring = hass.states.get("button.keys_ring_tag").attributes
    assert ring["ringing"] is False  # still never shown as ringing without an answer
    assert coordinator._auto_stop_task is not None

    tag.answer_ring = True
    await hass.async_block_till_done(wait_background_tasks=True)  # ~1 s of real time
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_STOP_PAYLOAD]
    assert tag.connections == tag.disconnects == 2
    assert coordinator._auto_stop_task is None
    assert hass.states.get("button.keys_ring_tag").attributes["stop_failed"] is False


async def test_ring_write_reported_as_failed_is_still_stopped_automatically(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """A write the link reports as failed may have reached the tag all the same."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)
    tag.ring_write_error = BleakError("link lost")
    with pytest.raises(HomeAssistantError, match="Keys did not answer"):
        await press(hass, "ring")

    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert hass.states.get("button.keys_ring_tag").attributes["ringing"] is False
    pending = coordinator._auto_stop_task
    assert pending is not None and not pending.done()


async def test_unanswered_ring_with_duration_zero_schedules_no_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Ring Duration 0 means no automatic stop, answered or not."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="Keys did not answer"),
    ):
        await press(hass, "ring")
    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert coordinator._auto_stop_task is None


async def test_unanswered_ring_keeps_the_stop_of_the_ring_before_it(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """A stop that is already pending stays as it is, and so does the ring record."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)
    await press(hass, "ring")
    pending = coordinator._auto_stop_task
    record = dict(hass.states.get("button.keys_ring_tag").attributes)
    assert pending is not None and record["ringing"] is True

    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="Keys did not answer"),
    ):
        await press(hass, "ring")
    await asyncio.sleep(0)
    assert coordinator._auto_stop_task is pending and not pending.done()
    assert dict(hass.states.get("button.keys_ring_tag").attributes) == record


async def test_answered_ring_survives_a_telemetry_read_that_times_out(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """The tag said it is ringing; a read that outlasts the session is not an error."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    tag.read_delay = 5.0
    with patch(
        "custom_components.eufy_smarttrack_ble.coordinator.GATT_SESSION_TIMEOUT_SECONDS", 0.5
    ):
        await press(hass, "ring")

    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert tag.reads == FAST_READS[:1]  # the first read never came back
    assert tag.ops[-1] == ("disconnect",)
    ring = hass.states.get("button.keys_ring_tag").attributes
    assert ring["ringing"] is True and ring["stop_failed"] is False


async def test_ring_given_up_on_after_the_frame_went_out_is_still_stopped(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """A caller that stops waiting, such as a restarted automation, leaves a stop behind."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)
    tag.answer_ring = False

    call = hass.async_create_task(coordinator.async_ring())
    async with asyncio.timeout(5):
        await tag.ring_written.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert tag.ops[-1] == ("disconnect",)
    pending = coordinator._auto_stop_task
    assert pending is not None and not pending.done()


async def test_duration_zero_never_schedules_a_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    await press(hass, "ring")
    assert coordinator._auto_stop_task is None
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [RING_START_PAYLOAD]


async def test_stop_ring_cancels_the_pending_auto_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)

    await press(hass, "ring")
    pending = coordinator._auto_stop_task
    assert pending is not None and not pending.done()

    await press(hass, "stop_ring")
    await asyncio.sleep(0)
    assert pending.cancelled()
    assert coordinator._auto_stop_task is None
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_STOP_PAYLOAD]  # exactly one stop


async def test_new_ring_replaces_the_pending_auto_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)

    await press(hass, "ring")
    first = coordinator._auto_stop_task
    await press(hass, "ring")
    await asyncio.sleep(0)
    second = coordinator._auto_stop_task

    assert first is not None and first.cancelled()
    assert second is not None and second is not first and not second.done()
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_START_PAYLOAD]


async def test_unload_cancels_the_pending_auto_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(30)
    await press(hass, "ring")
    pending = coordinator._auto_stop_task
    assert pending is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert pending.cancelled()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert tag.ring_payloads == [RING_START_PAYLOAD]

    # Adverts after unload are ignored: every callback and timer is gone.
    inject(hass, button_advert())
    await tick(hass)
    assert coordinator.state.button_press_count == 0
    with pytest.raises(HomeAssistantError):
        await coordinator.async_ring()


# --- Double-tap button ----------------------------------------------------


def press_listener(coordinator: SmartTrackCoordinator) -> list[str]:
    fired: list[str] = []
    coordinator.async_add_button_listener(fired.append)
    return fired


async def test_double_tap_burst_fires_exactly_one_event(hass: HomeAssistant, tag: FakeTag) -> None:
    """96 packets, 150 ms apart, through Home Assistant's Bluetooth manager."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = coordinator_of(entry)
    fired = press_listener(coordinator)

    ages = [14.25 - i * 0.15 for i in range(96)]
    inject(hass, button_advert(age=ages[0]))
    await hass.async_block_till_done()
    # The very first packet is enough; no timer and no connection is involved.
    assert fired == ["double_press"]
    assert tag.connect_calls == []

    for index, age in enumerate(ages[1:], start=1):
        inject(hass, button_advert(age=age))
        if index % 12 == 0:
            await tick(hass)
    await tick(hass)

    assert fired == ["double_press"]
    assert coordinator.state.button_press_count == 1
    assert state_of(hass, "sensor", "button_press_count") == "1"

    event = hass.states.get(entity_id(hass, "event", "button"))
    assert event.state != STATE_UNKNOWN
    assert event.attributes["event_type"] == "double_press"
    assert event.attributes["press_count"] == 1

    pressed_at = dt_util.parse_datetime(state_of(hass, "sensor", "last_button_press"))
    age = (dt_util.utcnow() - pressed_at).total_seconds()
    assert 13 < age < 17  # stamped when the burst started, not when it was processed


async def test_every_packet_of_a_burst_fed_directly_is_one_press(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """The same burst with every single packet reaching the coordinator."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = coordinator_of(entry)
    fired = press_listener(coordinator)

    for burst_age in (60.0, 30.0):
        for i in range(96):
            coordinator._ingest_button_advertisement(button_advert(age=burst_age - i * 0.15))
    assert fired == ["double_press", "double_press"]
    assert coordinator.state.button_press_count == 2


async def test_repeat_double_taps_call_back_at_once_after_history_is_cleared(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Identical bursts would be de-duplicated; clearing history prevents that."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = coordinator_of(entry)
    fired = press_listener(coordinator)

    inject(hass, button_advert(age=40))
    inject(hass, button_advert(age=38))
    await hass.async_block_till_done()
    assert len(fired) == 1
    assert bluetooth.async_last_service_info(hass, TAG_BUTTON_ADDRESS, connectable=False)

    await tick(hass)  # the burst went quiet 38 s ago: history is dropped
    assert len(fired) == 1
    assert not bluetooth.async_last_service_info(hass, TAG_BUTTON_ADDRESS, connectable=False)

    inject(hass, button_advert(age=5))  # second double-tap, same payload
    await hass.async_block_till_done()
    assert len(fired) == 2  # straight from the callback, no timer tick needed
    assert coordinator.state.button_press_count == 2


async def test_repeat_double_taps_are_caught_by_polling_when_history_cannot_be_cleared(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Without the clear API the manager swallows the second burst's callback."""
    entry = make_entry()
    with patch.object(bluetooth, "async_clear_advertisement_history", None):
        await setup_entry(hass, entry)
        coordinator = coordinator_of(entry)
        fired = press_listener(coordinator)

        inject(hass, button_advert(age=40))
        await hass.async_block_till_done()
        await tick(hass)
        assert len(fired) == 1

        inject(hass, button_advert(age=5))
        await hass.async_block_till_done()
        assert len(fired) == 1  # de-duplicated: Home Assistant did not call back
        await tick(hass)
        assert len(fired) == 2  # found in the advertisement history instead
        inject(hass, button_advert(age=4))
        inject(hass, button_advert(age=3))
        await tick(hass)
        assert len(fired) == 2


async def test_button_advert_filtering(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = coordinator_of(entry)
    fired = press_listener(coordinator)

    # Another Apple frame from that address is not a press.
    other = bytes.fromhex("0215") + bytes(16) + bytes.fromhex("00010002c5")
    coordinator._ingest_button_advertisement(button_advert(manufacturer_data={76: other}, age=90))
    assert fired == []

    # A scanner that strips Apple manufacturer data still reports the burst.
    coordinator._ingest_button_advertisement(button_advert(manufacturer_data={}, age=60))
    assert fired == ["double_press"]

    # The same packet replayed (as on callback registration) is ignored.
    replay = button_advert(age=30)
    coordinator._ingest_button_advertisement(replay)
    coordinator._ingest_button_advertisement(replay)
    assert fired == ["double_press", "double_press"]

    # The tag's own address never counts as the button, whatever it carries.
    inject(hass, idle_advert(manufacturer_data=button_advert().manufacturer_data))
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass)
    assert len(fired) == 2


async def test_reload_in_the_middle_of_a_burst_does_not_count_it_twice(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    inject(hass, button_advert(age=3))
    inject(hass, button_advert(age=2))
    await hass.async_block_till_done()
    assert coordinator_of(entry).state.button_press_count == 1

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = coordinator_of(entry)
    fired = press_listener(coordinator)

    # Registering the callback replays the cached packet; the burst then continues.
    inject(hass, button_advert(age=1))
    inject(hass, button_advert(age=0))
    await tick(hass)
    assert fired == []
    assert coordinator.state.button_press_count == 1


# --- Persistence ----------------------------------------------------------


async def test_unload_when_the_storage_cannot_be_written(
    hass: HomeAssistant, tag: FakeTag, caplog: pytest.LogCaptureFixture
) -> None:
    """Home Assistant 2027.1 raises a failed direct save. Earlier releases only log it."""
    entry = await setup_tag_in_range(hass, tag)
    no_space = WriteError("No space left on device")
    with patch.object(Store, "_async_write_data", side_effect=no_space):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert "No space left on device" in caplog.text


async def test_store_persists_across_reload(
    hass: HomeAssistant, tag: FakeTag, hass_storage: dict[str, Any]
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(12)
    coordinator._ingest_button_advertisement(button_advert(age=60))
    coordinator._ingest_button_advertisement(button_advert(age=30))
    pressed_at = coordinator.state.last_button_press
    event_state = hass.states.get("event.keys_button").state

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]
    assert stored["version"] == 1
    data = stored["data"]
    assert data["button_press_count"] == 2
    assert data["ring_duration"] == 12
    assert data["battery_level"] == "full"
    assert data["fw_version"] == "2.6.4"
    assert data["tx_power"] == 4
    assert data["last_button_press"] == pressed_at.isoformat()
    assert data["last_poll"] is not None
    assert TAG_ADDRESS not in json.dumps(data).upper()

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator_of(entry) is not coordinator

    assert state_of(hass, "sensor", "button_press_count") == "2"
    assert state_of(hass, "sensor", "battery") == "100"
    assert state_of(hass, "sensor", "battery_level") == "full"
    assert state_of(hass, "sensor", "tx_power") == "4"
    assert state_of(hass, "number", "ring_duration") == "12"
    restored_press = dt_util.parse_datetime(state_of(hass, "sensor", "last_button_press"))
    assert restored_press == pressed_at.replace(microsecond=0)  # states carry whole seconds
    assert hass.states.get("event.keys_button").state == event_state
    # Everything came from disk: the stored poll time means no new connection.
    assert tag.connect_calls == []


async def test_state_is_restored_from_disk_after_a_restart(
    hass: HomeAssistant, tag: FakeTag, hass_storage: dict[str, Any]
) -> None:
    """A fresh start with a Store file and a tag that is asleep or away."""
    entry = make_entry()
    key = f"{DOMAIN}.{entry.entry_id}"
    pressed = dt_util.utcnow() - timedelta(hours=3)
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {
            "battery_level": "low",
            "fw_version": "2.6.4",
            "manufacturer": "Anker Innovations Limited",
            "tx_power": 4,
            "button_press_count": 41,
            "ring_duration": 20,
            "last_button_press": pressed.isoformat(),
            "last_poll": (dt_util.utcnow() - timedelta(hours=1)).isoformat(),
            "last_seen": (dt_util.utcnow() - timedelta(minutes=2)).isoformat(),
        },
    }
    await setup_entry(hass, entry)

    assert state_of(hass, "sensor", "battery") == "25"
    assert state_of(hass, "binary_sensor", "battery_low") == "on"
    assert state_of(hass, "sensor", "button_press_count") == "41"
    assert state_of(hass, "number", "ring_duration") == "20"
    assert hass.states.get("device_tracker.keys").state == "home"  # seen 2 minutes ago
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    assert device.sw_version == "2.6.4"

    # The next press continues the stored counter.
    inject(hass, button_advert())
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "button_press_count") == "42"
    assert tag.connect_calls == []


async def test_removing_the_entry_deletes_its_store(
    hass: HomeAssistant, tag: FakeTag, hass_storage: dict[str, Any]
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    key = f"{DOMAIN}.{entry.entry_id}"
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


# --- Services and diagnostics ---------------------------------------------


async def test_ring_and_stop_services(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]

    # duration: 0 overrides the stored 5 s for this call only.
    await hass.services.async_call(
        DOMAIN, "ring", {ATTR_DEVICE_ID: device.id, "duration": 0}, blocking=True
    )
    assert tag.ring_payloads == [RING_START_PAYLOAD]
    assert coordinator._auto_stop_task is None
    assert coordinator.state.ring_duration == 5

    await hass.services.async_call(
        DOMAIN, "ring", {ATTR_DEVICE_ID: [device.id], "duration": 30}, blocking=True
    )
    assert coordinator._auto_stop_task is not None

    await hass.services.async_call(DOMAIN, "stop_ring", {ATTR_DEVICE_ID: device.id}, blocking=True)
    assert coordinator._auto_stop_task is None
    assert tag.ring_payloads == [RING_START_PAYLOAD, RING_START_PAYLOAD, RING_STOP_PAYLOAD]


async def test_service_validation(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]

    with pytest.raises(ServiceValidationError, match="not a SmartTrack Link"):
        await hass.services.async_call(DOMAIN, "ring", {ATTR_DEVICE_ID: "nope"}, blocking=True)
    with pytest.raises(Exception, match="duration"):
        await hass.services.async_call(
            DOMAIN, "ring", {ATTR_DEVICE_ID: device.id, "duration": 31}, blocking=True
        )
    with pytest.raises(Exception, match="device_id"):
        await hass.services.async_call(DOMAIN, "stop_ring", {}, blocking=True)

    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError, match="Keys is turned off"):
        await hass.services.async_call(DOMAIN, "ring", {ATTR_DEVICE_ID: device.id}, blocking=True)
    assert tag.connect_calls == []


async def test_diagnostics_redact_every_identifier(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    inject(hass, button_advert())
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diagnostics, default=str).upper()
    for private in (TAG_ADDRESS, TAG_BUTTON_ADDRESS, TAG_LOCAL_NAME, SCANNER_SOURCE):
        assert private not in text
    assert diagnostics["addresses"] == {"address": "**REDACTED**", "button_address": "**REDACTED**"}
    assert diagnostics["state"]["battery_level"] == "full"
    assert diagnostics["state"]["button_press_count"] == 1
    assert diagnostics["state"]["fw_version"] == "2.6.4"

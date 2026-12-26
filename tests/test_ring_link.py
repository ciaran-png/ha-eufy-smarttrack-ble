"""The ring's connection stays open for its stop, and tags that do not stop on command."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import re
import types
from typing import Any
from unittest.mock import AsyncMock, patch

from bleak.exc import BleakError
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import pytest

from custom_components.eufy_smarttrack_ble import coordinator as coordinator_module
from custom_components.eufy_smarttrack_ble.const import DOMAIN
from custom_components.eufy_smarttrack_ble.coordinator import SmartTrackCoordinator
from custom_components.eufy_smarttrack_ble.protocol import (
    CMD_CONNECT,
    RING_START_PAYLOAD,
    RING_STOP_PAYLOAD,
    UUID_CHAR_BATTERY,
    build_frame,
    parse_frame,
    reply_cmd,
)

from .common import (
    CONNECT_REPLY_PAYLOAD,
    TAG_ADDRESS,
    FakeClient,
    FakeTag,
    async_fire_time_changed,
    idle_advert,
    inject,
)
from .test_coordinator_and_entities import (
    FAST_READS,
    coordinator_of,
    press,
    refresh_tick,
    setup_tag_in_range,
    state_of,
)

pytestmark = pytest.mark.usefixtures("bt")

COORDINATOR = "custom_components.eufy_smarttrack_ble.coordinator"
SWITCH = "switch.keys_stops_on_command"
START, STOP = RING_START_PAYLOAD, RING_STOP_PAYLOAD


def ring_attrs(hass: HomeAssistant) -> dict[str, Any]:
    return dict(hass.states.get("button.keys_ring_tag").attributes)


async def ringing(hass: HomeAssistant, tag: FakeTag, duration: int = 30) -> SmartTrackCoordinator:
    """Ring the tag with an automatic stop ahead, and let the battery read finish."""
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    await coordinator.async_ring(duration)
    for _ in range(20):
        await asyncio.sleep(0)
    return coordinator


async def set_switch(hass: HomeAssistant, on: bool) -> None:
    await hass.services.async_call(
        "switch", "turn_on" if on else "turn_off", {ATTR_ENTITY_ID: SWITCH}, blocking=True
    )


async def pass_time(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def started(event: asyncio.Event) -> None:
    async with asyncio.timeout(5):
        await event.wait()


# --- One connection for the ring and its stop -------------------------------------


async def test_ring_and_automatic_stop_share_one_connection(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag, 1)
    assert tag.connections == 1 and tag.disconnects == 0
    await hass.async_block_till_done(wait_background_tasks=True)  # ~1 s of real time

    kinds = [op[0] for op in tag.ops]
    assert kinds == [
        "connect", "start_notify", "write", "write", "read", "read", "read",
        "write", "disconnect",
    ]  # fmt: skip
    commands = [parse_frame(raw).cmd for raw in tag.writes]
    assert commands.count(CMD_CONNECT) == 1  # CONNECT is not repeated for the stop
    assert tag.ring_payloads == [START, STOP]
    assert ring_attrs(hass)["ringing"] is False
    assert coordinator._link is None and coordinator._auto_stop_task is None


async def test_ring_returns_on_the_acknowledgement(hass: HomeAssistant, tag: FakeTag) -> None:
    """Neither the battery read nor the ring duration keeps the caller waiting."""
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    tag.read_delay = 60
    async with asyncio.timeout(1):
        await coordinator.async_ring(30)
    assert ring_attrs(hass)["ringing"] is True
    await asyncio.sleep(0.05)
    assert tag.reads == FAST_READS[:1] and tag.disconnects == 0  # the read is in progress
    async with asyncio.timeout(1):
        await coordinator.async_stop_ring()  # and does not hold up a stop
    assert tag.ring_payloads == [START, STOP]
    assert tag.connections == tag.disconnects == 1


async def test_battery_is_still_read_during_the_ring(hass: HomeAssistant, tag: FakeTag) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    tag.characteristics[UUID_CHAR_BATTERY] = b"\x02"
    await coordinator.async_ring(30)
    await asyncio.sleep(0.05)
    assert state_of(hass, "sensor", "battery_level") == "low"
    assert tag.connections == 1 and tag.disconnects == 0  # read while the link is held


async def test_slow_battery_read_does_not_delay_the_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    tag.read_delay = 60
    before = asyncio.get_running_loop().time()
    await coordinator.async_ring(1)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert asyncio.get_running_loop().time() - before < 2
    assert tag.ring_payloads == [START, STOP] and tag.connections == 1


async def test_failing_battery_read_does_not_cost_the_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    with patch.object(coordinator, "_async_read_telemetry", AsyncMock(side_effect=ValueError)):
        await coordinator.async_ring(1)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, STOP] and tag.connections == tag.disconnects == 1


async def test_stop_during_hold_uses_the_open_link(hass: HomeAssistant, tag: FakeTag) -> None:
    coordinator = await ringing(hass, tag)
    assert not coordinator._gatt_lock.locked()
    tag.connect_error = BleakError("a second connection would fail")
    await press(hass, "stop_ring")
    assert tag.ring_payloads == [START, STOP]
    assert tag.connections == tag.disconnects == 1
    assert ring_attrs(hass)["ringing"] is False
    assert coordinator._auto_stop_task is None and coordinator._link is None


async def test_stop_during_connect_goes_out_right_after_the_ring(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    tag.connect_gate = asyncio.Event()
    ring = hass.async_create_task(coordinator.async_ring(30))
    await started(tag.connect_started)
    stop = hass.async_create_task(coordinator.async_stop_ring())
    await asyncio.sleep(0)
    tag.connect_gate.set()
    async with asyncio.timeout(1):
        await asyncio.gather(ring, stop)

    assert tag.ring_payloads == [START, STOP]
    assert tag.connections == tag.disconnects == 1
    assert ring_attrs(hass)["ringing"] is False
    # The ring scheduled its automatic stop after Stop was pressed; it is gone too.
    assert coordinator._auto_stop_task is None and coordinator._link is None


async def test_ring_during_hold_restarts_the_timer_on_the_same_link(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    first = coordinator._auto_stop_task
    first_ends = ring_attrs(hass)["ring_ends"]
    await coordinator.async_ring(30)
    await asyncio.sleep(0.05)

    second = coordinator._auto_stop_task
    assert first.cancelled() and second is not first and not second.done()
    assert ring_attrs(hass)["ring_ends"] > first_ends
    assert tag.ring_payloads == [START, START]
    assert tag.connections == 1 and tag.disconnects == 0

    await coordinator.async_ring(1)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, START, START, STOP]
    assert tag.connections == tag.disconnects == 1


async def test_ring_overtaking_a_due_stop_keeps_ringing(hass: HomeAssistant, tag: FakeTag) -> None:
    """The old timer runs out while a new ring is on the link: only the new timer counts."""
    coordinator = await ringing(hass, tag, 1)
    tag.answer_ring = False
    ring = hass.async_create_task(coordinator.async_ring(30))
    await asyncio.sleep(1.2)
    assert coordinator._auto_stop_due is True  # waiting for its turn
    tag.clients[-1].acknowledge_ring()
    await ring
    await asyncio.sleep(0.05)
    assert tag.ring_payloads == [START, START]
    assert ring_attrs(hass)["ringing"] is True
    assert coordinator._link is not None and not coordinator._auto_stop_task.done()


async def test_ring_with_duration_zero_during_hold_closes_the_link(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    await coordinator.async_ring(0)
    assert tag.ring_payloads == [START, START]
    assert tag.connections == tag.disconnects == 1
    assert coordinator._auto_stop_task is None and coordinator._link is None
    assert ring_attrs(hass)["ring_ends"] is None


@pytest.mark.parametrize("how", ["automatic", "pressed"])
async def test_link_lost_during_hold_falls_back_to_a_new_connection(
    hass: HomeAssistant, tag: FakeTag, how: str
) -> None:
    coordinator = await ringing(hass, tag, 1 if how == "automatic" else 30)
    tag.clients[-1].is_connected = False
    if how == "pressed":
        await press(hass, "stop_ring")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.connections == 2
    assert tag.ring_payloads == [START, STOP]
    assert ring_attrs(hass)["ringing"] is False and ring_attrs(hass)["stop_failed"] is False
    assert coordinator._link is None


async def test_unacknowledged_stop_on_the_open_link_is_sent_again_on_a_new_one(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    tag.answer_ring = False
    tag.ring_written.clear()
    with patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.1):
        stop = hass.async_create_task(coordinator.async_stop_ring())
        await started(tag.ring_written)
        tag.answer_ring = True  # only the first stop goes unanswered
        await stop
    assert tag.ring_payloads == [START, STOP, STOP]
    assert tag.connections == tag.disconnects == 2
    assert ring_attrs(hass)["ringing"] is False


async def test_automatic_stop_keeps_its_retry(hass: HomeAssistant, tag: FakeTag) -> None:
    """Open link lost, one failed connection, then the second try gets through."""
    coordinator = await ringing(hass, tag, 1)
    assert tag.disconnects == 0  # there is an open link to lose
    tag.clients[-1].is_connected = False
    tag.connect_error = BleakError("busy")
    tag.connect_started.clear()
    await started(tag.connect_started)
    tag.connect_error = None
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, STOP]
    assert ring_attrs(hass)["stop_failed"] is False and coordinator._auto_stop_task is None


async def test_late_acknowledgement_of_the_ring_is_not_taken_for_the_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Ring and stop are acknowledged with the same bytes."""
    coordinator = await ringing(hass, tag)
    tag.clients[-1].acknowledge_ring()  # a second, late one for the ring
    await asyncio.sleep(0)
    tag.answer_ring = False
    with (
        patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="did not answer"),
    ):
        await coordinator.async_stop_ring()
    assert ring_attrs(hass)["stop_failed"] is True and ring_attrs(hass)["ringing"] is True
    assert coordinator._link is None


async def test_stop_pressed_while_the_automatic_stop_connects_joins_it(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag, 1)
    tag.clients[-1].is_connected = False
    tag.connect_started.clear()
    tag.connect_gate = asyncio.Event()
    await started(tag.connect_started)
    stop = hass.async_create_task(coordinator.async_stop_ring())
    await asyncio.sleep(0.05)
    tag.connect_gate.set()
    await stop
    assert len(tag.connect_calls) == 2  # the ring and one stop, not started over
    assert tag.ring_payloads == [START, STOP]
    assert ring_attrs(hass)["ringing"] is False


async def test_joined_automatic_stop_that_fails_is_reported(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag, 1)
    tag.clients[-1].is_connected = False
    tag.connect_error = BleakError("gone")
    tag.connect_started.clear()
    await started(tag.connect_started)
    automatic = coordinator._auto_stop_task
    with pytest.raises(HomeAssistantError, match="did not answer"):
        await coordinator.async_stop_ring()
    assert ring_attrs(hass)["stop_failed"] is True
    assert len(tag.connect_calls) == 3  # the ring and the automatic stop's two tries
    assert automatic.done() and not automatic.cancelled()  # it ran to its end


# --- The link is always released -----------------------------------------------------


@pytest.mark.parametrize("how", ["unload", "remove", "stop"])
async def test_link_is_released_when_the_tag_goes_away(
    hass: HomeAssistant, tag: FakeTag, how: str
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    await coordinator.async_ring(30)
    pending = coordinator._auto_stop_task
    if how == "unload":
        assert await hass.config_entries.async_unload(entry.entry_id)
    elif how == "remove":
        await hass.config_entries.async_remove(entry.entry_id)
    else:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert pending.cancelled()
    assert tag.connections == tag.disconnects == 1
    assert tag.ring_payloads == [START] and coordinator._link is None
    assert coordinator._unsub_ring_cycle is None


async def test_unload_while_connecting_does_not_ring(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    tag.connect_gate = asyncio.Event()
    ring = hass.async_create_task(coordinator_of(entry).async_ring(30))
    await started(tag.connect_started)
    assert await hass.config_entries.async_unload(entry.entry_id)
    tag.connect_gate.set()
    with pytest.raises(HomeAssistantError):
        await ring
    assert tag.ring_payloads == [] and tag.connections == tag.disconnects == 1


async def test_unload_during_the_handshake_does_not_ring(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Connected and CONNECT sent, but the ring frame is not out yet."""
    entry = await setup_tag_in_range(hass, tag)
    tag.answer_connect = False
    ring = hass.async_create_task(coordinator_of(entry).async_ring(30))
    async with asyncio.timeout(5):
        while not tag.writes:
            await asyncio.sleep(0)
    assert await hass.config_entries.async_unload(entry.entry_id)
    tag.clients[-1]._indicate(build_frame(reply_cmd(CMD_CONNECT), CONNECT_REPLY_PAYLOAD))
    with pytest.raises(HomeAssistantError, match="stopping the tag"):
        await ring
    assert tag.ring_payloads == [] and tag.connections == tag.disconnects == 1


async def test_unload_while_the_ring_waits_for_its_answer(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    tag.answer_ring = False
    ring = hass.async_create_task(coordinator.async_ring(30))
    await started(tag.ring_written)
    assert await hass.config_entries.async_unload(entry.entry_id)
    tag.clients[-1].acknowledge_ring()
    await ring
    assert tag.connections == tag.disconnects == 1
    assert coordinator._link is None and coordinator._auto_stop_task is None


async def test_cancelled_second_ring_releases_the_link_and_is_still_stopped(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag, 1)
    tag.answer_ring = False
    tag.ring_written.clear()
    ring = hass.async_create_task(coordinator.async_ring(30))
    await started(tag.ring_written)
    ring.cancel()
    with pytest.raises(asyncio.CancelledError):
        await ring
    assert tag.disconnects == 1 and coordinator._link is None
    tag.answer_ring = True
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, START, STOP]
    assert tag.connections == tag.disconnects == 2


async def test_cancelled_stop_leaves_no_link_behind(hass: HomeAssistant, tag: FakeTag) -> None:
    """Stop is given up on while it waits for a battery read on the open link."""
    coordinator = await ringing(hass, tag)
    tag.read_delay = 0.2
    refresh = hass.async_create_task(coordinator.async_refresh_telemetry())
    await asyncio.sleep(0.05)
    stop = hass.async_create_task(coordinator.async_stop_ring())
    await asyncio.sleep(0.05)
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    await refresh
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, STOP]
    assert tag.connections == tag.disconnects == 1 and coordinator._link is None


async def test_cancelled_stop_after_a_lost_link_still_stops_the_ring(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Stop took the place of the automatic stop and is given up on while it connects."""
    coordinator = await ringing(hass, tag)
    tag.clients[-1].is_connected = False
    tag.connect_gate = asyncio.Event()
    tag.connect_started.clear()
    stop = hass.async_create_task(coordinator.async_stop_ring())
    await started(tag.connect_started)
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    tag.connect_gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.ring_payloads == [START, STOP]
    assert ring_attrs(hass)["ringing"] is False
    assert coordinator._link is None and coordinator._auto_stop_task is None


async def test_cancelled_stop_adds_no_stop_to_a_ring_that_had_none(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    await coordinator.async_ring(0)
    tag.connect_gate = asyncio.Event()
    tag.connect_started.clear()
    stop = hass.async_create_task(coordinator.async_stop_ring())
    await started(tag.connect_started)
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert coordinator._auto_stop_task is None
    assert tag.ring_payloads == [START]


# --- Telemetry during a hold -----------------------------------------------------------


async def test_telemetry_during_hold_neither_waits_nor_connects(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    tag.characteristics[UUID_CHAR_BATTERY] = b"\x01"
    async with asyncio.timeout(1):
        await press(hass, "refresh_telemetry")
    assert state_of(hass, "sensor", "battery_level") == "medium"
    assert tag.connections == 1 and tag.disconnects == 0

    # A poll that falls due meanwhile waits for the end of the ring, and then runs.
    reads = len(tag.reads)
    coordinator.state.last_poll = None
    inject(hass, idle_advert(rssi=-61))
    coordinator._async_refresh_from_history(None)
    await asyncio.sleep(0.05)
    assert len(tag.reads) == reads and tag.connections == 1
    await press(hass, "stop_ring")
    inject(hass, idle_advert(rssi=-62))
    await refresh_tick(hass)
    assert tag.connections == tag.disconnects == 2
    assert coordinator.state.last_poll is not None


async def test_failed_refresh_leaves_the_link_for_the_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    for uuid in FAST_READS:
        del tag.characteristics[uuid]
    with pytest.raises(HomeAssistantError, match="did not answer"):
        await coordinator.async_refresh_telemetry()
    await coordinator.async_stop_ring()
    assert tag.ring_payloads == [START, STOP] and tag.connections == 1


# --- A tag that does not stop on command -------------------------------------------------


async def test_switch_is_stored(
    hass: HomeAssistant, tag: FakeTag, hass_storage: dict[str, Any]
) -> None:
    entry = await setup_tag_in_range(hass, tag)
    assert hass.states.get(SWITCH).state == "on"
    await set_switch(hass, False)
    assert hass.states.get(SWITCH).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["stops_on_command"] is False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "off"
    await set_switch(hass, True)
    assert hass.states.get(SWITCH).state == "on"


async def test_no_stop_is_ever_sent_with_the_switch_off(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    await set_switch(hass, False)
    await press(hass, "ring")  # Ring Duration is 5
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    await hass.services.async_call(
        DOMAIN, "ring", {ATTR_DEVICE_ID: device.id, "duration": 1}, blocking=True
    )
    assert coordinator._auto_stop_task is None and coordinator._link is None
    attrs = ring_attrs(hass)
    assert attrs["ringing"] is True and attrs["ring_ends"] is None
    assert attrs["stops_on_command"] is False

    with pytest.raises(ServiceValidationError, match="Keys cannot be stopped.*about a minute"):
        await press(hass, "stop_ring")
    with pytest.raises(ServiceValidationError, match="cannot be stopped"):
        await hass.services.async_call(
            DOMAIN, "stop_ring", {ATTR_DEVICE_ID: device.id}, blocking=True
        )
    assert ring_attrs(hass)["stop_failed"] is False
    assert tag.ring_payloads == [START, START]
    assert tag.connections == tag.disconnects == 2


async def test_unanswered_ring_with_the_switch_off_gets_no_stop(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    await set_switch(hass, False)
    tag.answer_ring = False
    with patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.05), pytest.raises(HomeAssistantError):
        await coordinator.async_ring(1)
    assert coordinator._auto_stop_task is None


async def test_switch_turned_off_during_hold(hass: HomeAssistant, tag: FakeTag) -> None:
    coordinator = await ringing(hass, tag, 1)
    await set_switch(hass, False)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tag.connections == tag.disconnects == 1
    attrs = ring_attrs(hass)
    assert attrs["ringing"] is True and attrs["ring_ends"] is None
    await asyncio.sleep(1.1)  # past the ring duration
    assert tag.ring_payloads == [START]
    assert coordinator._link is None and coordinator._auto_stop_task is None


@pytest.mark.parametrize("what", ["ring", "stop"])
async def test_switch_turned_off_while_connecting(
    hass: HomeAssistant, tag: FakeTag, what: str
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    tag.connect_gate = asyncio.Event()
    call = hass.async_create_task(
        coordinator.async_ring(30) if what == "ring" else coordinator.async_stop_ring()
    )
    await started(tag.connect_started)
    await set_switch(hass, False)
    tag.connect_gate.set()
    if what == "ring":
        await call
        assert tag.ring_payloads == [START] and ring_attrs(hass)["ring_ends"] is None
    else:
        with pytest.raises(ServiceValidationError, match="cannot be stopped"):
            await call
        assert tag.ring_payloads == []
    assert tag.connections == tag.disconnects == 1
    assert coordinator._link is None and coordinator._auto_stop_task is None


async def test_switch_turned_off_clears_a_failed_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    coordinator = await ringing(hass, tag)
    tag.answer_ring = False
    with patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.05), pytest.raises(HomeAssistantError):
        await coordinator.async_stop_ring()
    await pass_time(hass, 61)
    assert ring_attrs(hass)["stop_failed"] is True  # not known to have ended
    coordinator.state.ring_started -= timedelta(seconds=61)
    await set_switch(hass, False)
    assert ring_attrs(hass)["stop_failed"] is False and ring_attrs(hass)["ringing"] is False


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("pressed", [False, True], ids=["automatic", "stop pressed too"])
async def test_switch_turned_off_while_a_failed_stop_disconnects(
    hass: HomeAssistant, tag: FakeTag, attempt: int, pressed: bool
) -> None:
    """A stop that failed just before the switch went off leaves no trace of it."""
    coordinator = await ringing(hass, tag, 1)
    tag.clients[-1].is_connected = False  # the automatic stop connects again
    tag.answer_ring = False
    disconnecting, gate = asyncio.Event(), asyncio.Event()
    disconnect = FakeClient.disconnect

    async def slow(client: FakeClient) -> None:
        if client is tag.clients[-1] and tag.connections == 1 + attempt:
            disconnecting.set()
            await gate.wait()
        await disconnect(client)

    with (
        patch.object(FakeClient, "disconnect", slow),
        patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.05),
    ):
        automatic = coordinator._auto_stop_task
        await started(disconnecting)
        calls = [automatic]
        if pressed:
            calls.append(hass.async_create_task(coordinator.async_stop_ring()))
            await asyncio.sleep(0)
        await set_switch(hass, False)
        gate.set()
        results = await asyncio.gather(*calls, return_exceptions=True)

    assert isinstance(results[0], asyncio.CancelledError)
    if pressed:  # not reported as a stop that the tag accepted
        assert isinstance(results[1], ServiceValidationError)
    assert tag.connections == 1 + attempt  # not another try
    assert tag.ring_payloads == [START] + [STOP] * attempt
    assert ring_attrs(hass)["stop_failed"] is False
    await pass_time(hass, 61)
    assert ring_attrs(hass)["ringing"] is False and ring_attrs(hass)["stop_failed"] is False


async def test_switch_turned_off_clears_a_failed_stop_after_the_clock_went_back(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    coordinator = await ringing(hass, tag)
    tag.answer_ring = False
    with patch(f"{COORDINATOR}.REPLY_TIMEOUT_SECONDS", 0.05), pytest.raises(HomeAssistantError):
        await coordinator.async_stop_ring()
    await pass_time(hass, 61)
    assert ring_attrs(hass)["stop_failed"] is True
    coordinator.state.ring_started += timedelta(hours=1)  # set back by an hour since
    await set_switch(hass, False)
    assert ring_attrs(hass)["stop_failed"] is False and ring_attrs(hass)["ringing"] is False


# --- The ring record ends by itself ---------------------------------------------------------


@pytest.mark.parametrize("switch_on", [True, False])
async def test_record_without_a_stop_ends_after_the_tags_own_cycle(
    hass: HomeAssistant, tag: FakeTag, switch_on: bool
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    await set_switch(hass, switch_on)
    await coordinator.async_ring(0 if switch_on else 30)
    await pass_time(hass, 55)
    assert ring_attrs(hass)["ringing"] is True
    await pass_time(hass, 61)
    attrs = ring_attrs(hass)
    assert attrs["ringing"] is False and attrs["ring_started"] is None
    assert tag.ring_payloads == [START]


async def test_second_ring_restarts_the_record(hass: HomeAssistant, tag: FakeTag) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))
    await coordinator.async_ring(0)
    first = coordinator._unsub_ring_cycle
    await coordinator.async_ring(0)
    assert coordinator._unsub_ring_cycle is not first
    await pass_time(hass, 61)
    assert ring_attrs(hass)["ringing"] is False and coordinator._unsub_ring_cycle is None


# --- Debug log ----------------------------------------------------------------------------------


async def test_success_path_is_logged_without_addresses(
    hass: HomeAssistant, tag: FakeTag, caplog: pytest.LogCaptureFixture
) -> None:
    coordinator = coordinator_of(await setup_tag_in_range(hass, tag))


    scanner = types.SimpleNamespace(name=f"Hallway Proxy ({TAG_ADDRESS})", source=TAG_ADDRESS)
    caplog.set_level(logging.DEBUG, logger=COORDINATOR)
    caplog.clear()
    with patch.object(FakeClient, "_connected_scanner", scanner, create=True):
        await coordinator.async_ring(30)
        await coordinator.async_stop_ring()
    lines = [r.getMessage() for r in caplog.records if r.name == COORDINATOR]
    assert re.fullmatch(r"Connected to Keys through Hallway Proxy in \d+\.\d s", lines[0])
    assert lines[1:] == [
        "Sent the ring command to Keys",
        "Keys acknowledged the ring command",
        "Keeping the link to Keys open for the stop",
        "Reusing the open link to Keys",
        "Sent the stop command to Keys",
        "Keys acknowledged the stop command",
        "Disconnected from Keys",
    ]


def test_receiver_name_is_never_an_address() -> None:
    """Home Assistant names a receiver after its address when it has no other name."""

    def named(name: str | None) -> str:
        scanner = types.SimpleNamespace(name=name)
        return coordinator_module._receiver_name(types.SimpleNamespace(_connected_scanner=scanner))

    assert named("Hallway Proxy") == "Hallway Proxy"
    assert named(f"hci0 ({TAG_ADDRESS})") == "hci0"
    assert named(TAG_ADDRESS) == named(None) == "an unnamed receiver"
    assert coordinator_module._receiver_name(object()) == "an unnamed receiver"

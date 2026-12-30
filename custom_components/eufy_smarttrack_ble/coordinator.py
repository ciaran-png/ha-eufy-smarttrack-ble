"""Passive BLE tracking plus short connect-act-disconnect GATT sessions."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import datetime as dt
from datetime import timedelta
import logging
import re
import time
from typing import Any

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .const import (
    BUTTON_POLL_INTERVAL_SECONDS,
    CACHE_REFRESH_INTERVAL_SECONDS,
    CONF_LOCAL_NAME,
    CONNECT_MAX_ATTEMPTS,
    CONNECT_TIMEOUT_SECONDS,
    DEFAULT_NAME,
    DISCONNECT_TIMEOUT_SECONDS,
    DOMAIN,
    EVENT_DOUBLE_PRESS,
    GATT_SESSION_TIMEOUT_SECONDS,
    HISTORY_CLEAR_IDLE_SECONDS,
    PRESENCE_TIMEOUT_SECONDS,
    REPLY_TIMEOUT_SECONDS,
    RING_CYCLE_SECONDS,
    STORAGE_VERSION,
    TELEMETRY_FRESH_ADVERT_SECONDS,
    TELEMETRY_POLL_INTERVAL_SECONDS,
    TELEMETRY_READ_BUDGET_SECONDS,
    TELEMETRY_RETRY_BACKOFF_MAX_SECONDS,
    TELEMETRY_RETRY_BACKOFF_SECONDS,
)
from .models import SmartTrackState, clamp_ring_duration
from .protocol import (
    BURST_GAP_SECONDS,
    BURST_WINDOW_SECONDS,
    CMD_CONNECT,
    CMD_RING,
    LOCAL_NAME_PREFIX,
    RING_START_PAYLOAD,
    RING_STOP_PAYLOAD,
    UUID_CHAR_BATTERY,
    UUID_CHAR_FIRMWARE,
    UUID_CHAR_MANUFACTURER,
    UUID_CHAR_MODEL,
    UUID_CHAR_TX_POWER,
    UUID_COMMAND_PIPE,
    BurstDebouncer,
    Frame,
    FrameAssembler,
    SmartTrackProtocolError,
    build_connect_frame,
    build_frame,
    decode_ascii,
    decode_battery_state,
    decode_firmware,
    decode_tx_power,
    derive_button_address,
    is_button_burst,
    normalize_mac,
    reply_cmd,
)

_LOGGER = logging.getLogger(__name__)
_TRAILING_MAC_RE = re.compile(r"\s*\((?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\)\s*$")
_BARE_MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}")
_LINK_ERRORS = (BleakError, TimeoutError, OSError, EOFError, SmartTrackProtocolError)

type ButtonListener = Callable[[str], None]


@dataclass(slots=True)
class _RingProgress:
    """How far one ring command got on the link."""

    # The 0x00E4 frame was handed to the link, so the tag may have it.
    sent: bool = False
    # The tag acknowledged it.
    answered: bool = False


@dataclass(slots=True)
class _OpenLink:
    """A connection on which the tag has answered CONNECT."""

    client: BleakClient
    replies: asyncio.Queue[Frame]


def scanner_friendly_name(hass: HomeAssistant, source: str | None) -> str | None:
    """Return the name of the adapter or proxy that heard the tag.

    Home Assistant names scanners like ``Kitchen Proxy (AA:BB:CC:DD:EE:FF)``;
    the trailing address is dropped. Falls back to the raw source id.
    """
    if not source:
        return None
    scanner = bluetooth.async_scanner_by_source(hass, source)
    name = getattr(scanner, "name", None) if scanner is not None else None
    if name:
        cleaned = _TRAILING_MAC_RE.sub("", str(name)).strip()
        if cleaned:
            return cleaned
    return source


def _receiver_name(client: BleakClient) -> str:
    """Return the name of the adapter or proxy a link runs through, for the log.

    Home Assistant's Bluetooth wrapper picks the receiver while it connects and
    keeps it in a private attribute. The name is given without its address; a
    receiver that has no other name is not named.
    """
    scanner = getattr(client, "_connected_scanner", None)
    name = _TRAILING_MAC_RE.sub("", str(getattr(scanner, "name", None) or "")).strip()
    return "an unnamed receiver" if not name or _BARE_MAC_RE.fullmatch(name) else name


def _entry_ids(device: dr.DeviceEntry) -> list[str]:
    """Return the config entry ids of a device, on newer and older Home Assistant."""
    if hasattr(type(device), "config_entry_id") or "config_entry_id" in vars(device):
        return [device.config_entry_id] if device.config_entry_id else []
    return list(getattr(device, "config_entries", ()) or ())


def _receiver_devices(registry: dr.DeviceRegistry, source: str) -> list[dr.DeviceEntry]:
    """Return the registry devices that carry the receiver's address."""
    found: list[dr.DeviceEntry] = []
    for connection in (
        (dr.CONNECTION_BLUETOOTH, source.upper()),
        (dr.CONNECTION_NETWORK_MAC, source.lower()),
    ):
        if hasattr(registry, "async_get_devices"):  # Home Assistant 2026.12 and later.
            matches = registry.async_get_devices(connections={connection})
        else:
            matches = [d for d in [registry.async_get_device(connections={connection})] if d]
        found.extend(d for d in matches if d not in found)
    return found


def scanner_room_name(hass: HomeAssistant, source: str | None) -> str | None:
    """Return the room (area) of the adapter or proxy that heard the tag.

    The same lookup as the DEWALT and Milwaukee integrations. A proxy shows
    up as an ESPHome device and a bluetooth device, and the room can sit on
    either. Look at the devices with the receiver's address first, then the
    device they hang off (via_device_id), then the other devices of the same
    config entry. Every step is an indexed lookup, so this is cheap enough to
    run on each advert, and a proxy moved to another room shows at once.
    """
    if not source:
        return None
    registry = dr.async_get(hass)
    devices = _receiver_devices(registry, source)
    area_id = next((d.area_id for d in devices if d.area_id), None)
    if area_id is None:
        for device in devices:
            via = getattr(device, "via_device_id", None)
            parent = registry.async_get(via) if via else None
            if parent is not None and parent.area_id:
                area_id = parent.area_id
                break
    if area_id is None:
        for device in devices:
            for entry_id in _entry_ids(device):
                siblings = dr.async_entries_for_config_entry(registry, entry_id)
                area_id = next((d.area_id for d in siblings if d.area_id), None)
                if area_id:
                    break
            if area_id:
                break
    if area_id is None:
        return None
    area = ar.async_get(hass).async_get_area(area_id)
    return area.name if area else None


class SmartTrackCoordinator(DataUpdateCoordinator[SmartTrackState]):
    """Owns one tag: advertisement tracking, button bursts and GATT sessions."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        self.entry = entry
        self.address: str = normalize_mac(entry.data[CONF_ADDRESS])
        self.button_address: str = derive_button_address(self.address)
        self.state = SmartTrackState(
            name=entry.title or DEFAULT_NAME,
            local_name=entry.data.get(CONF_LOCAL_NAME),
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=None,  # Push only; nothing polls the tag on a timer.
        )
        self.data = self.state
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # Taken for each exchange with the tag, connecting included. It is free
        # while a ring only waits for its automatic stop on the open link.
        self._gatt_lock = asyncio.Lock()
        # The link of the last ring, open until the ring is stopped. Whenever it
        # is open and the lock is free, ``_auto_stop_task`` is there to close it.
        self._link: _OpenLink | None = None
        self._debouncer = BurstDebouncer(BURST_WINDOW_SECONDS, BURST_GAP_SECONDS)
        self._button_listeners: list[ButtonListener] = []
        self._auto_stop_task: asyncio.Task[None] | None = None
        # The ring duration is over and the automatic stop is being sent.
        self._auto_stop_due = False
        self._unsub_ring_cycle: CALLBACK_TYPE | None = None
        self._telemetry_task: asyncio.Task[None] | None = None
        self._telemetry_failures = 0
        self._next_telemetry_attempt_mono = 0.0
        # ``BluetoothServiceInfoBleak.time`` of the newest advert already handled.
        self._last_base_adv_time = 0.0
        self._last_button_adv_time = 0.0
        self._button_history_pending_clear = False
        self._unsubs: list[CALLBACK_TYPE] = []
        self._unsub_stop: CALLBACK_TYPE | None = None
        self._stopping = False

    async def _async_update_data(self) -> SmartTrackState:
        """Return the current state for homeassistant.update_entity."""
        return self.state

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_start(self) -> None:
        """Restore persisted state and start listening for advertisements."""
        self._stopping = False
        self.state.restore_from_store(await self._store.async_load())
        self._seed_button_debouncer()

        # Callback 1: the tag's own address. connectable=False means "from any
        # scanner", so passive-only proxies still count towards presence.
        self._unsubs.append(
            bluetooth.async_register_callback(
                self.hass,
                self._async_on_base_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    address=self.address, connectable=False
                ),
                bluetooth.BluetoothScanningMode.ACTIVE,
            )
        )
        # Callback 2: the derived address the double-tap iBeacon burst uses.
        self._unsubs.append(
            bluetooth.async_register_callback(
                self.hass,
                self._async_on_button_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    address=self.button_address, connectable=False
                ),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._async_refresh_from_history,
                timedelta(seconds=CACHE_REFRESH_INTERVAL_SECONDS),
                cancel_on_shutdown=True,
            )
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._async_poll_button_history,
                timedelta(seconds=BUTTON_POLL_INTERVAL_SECONDS),
                cancel_on_shutdown=True,
            )
        )
        for event_type in (
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            ar.EVENT_AREA_REGISTRY_UPDATED,
        ):
            self._unsubs.append(
                self.hass.bus.async_listen(event_type, self._async_on_registry_changed)
            )
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_on_hass_stop
        )

    @callback
    def _async_on_registry_changed(self, _event: Event) -> None:
        """A proxy moved to another room, or a room was renamed: show it now."""
        if self._stopping or self.state.source is None:
            return
        room = scanner_room_name(self.hass, self.state.source)
        if room != self.state.room:
            self.state.room = room
            self.async_update_listeners()

    def _seed_button_debouncer(self) -> None:
        """Make sure a burst counted before a reload is not counted again.

        Registering a Bluetooth callback replays the newest advert in the
        manager's history, so the baseline has to be in place first.
        """
        now_mono = time.monotonic()
        burst_start: float | None = None
        last_packet: float | None = None
        if self.state.last_button_press is not None:
            age = (dt_util.utcnow() - self.state.last_button_press).total_seconds()
            if 0 <= age < BURST_WINDOW_SECONDS:
                burst_start = last_packet = now_mono - age
        cached = bluetooth.async_last_service_info(
            self.hass, self.button_address, connectable=False
        )
        if cached is not None:
            self._last_button_adv_time = cached.time
            self._button_history_pending_clear = True
            if burst_start is not None:
                last_packet = now_mono - _advert_age(cached)
        self._debouncer.seed(burst_start=burst_start, last_packet=last_packet)

    @callback
    def _async_teardown(self) -> None:
        """Stop listening and cancel everything that is still pending."""
        self._stopping = True
        while self._unsubs:
            self._unsubs.pop()()
        self._cancel_auto_stop()
        self._cancel_ring_cycle()
        task = self._telemetry_task
        self._telemetry_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _async_on_hass_stop(self, _event: Event) -> None:
        self._unsub_stop = None
        self._async_teardown()
        # Store flushes delayed saves during Home Assistant's final write.
        self._store.async_delay_save(self.state.to_store, 0)
        await self._async_close_link()

    async def async_stop(self) -> None:
        """Unload: stop listening, cancel pending work and flush the Store."""
        was_stopping = self._stopping
        pending = [
            task
            for task in (self._telemetry_task, self._auto_stop_task)
            if task is not None and not task.done()
        ]
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        self._async_teardown()
        await self._async_close_link()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if not was_stopping:
            try:
                await self._store.async_save(self.state.to_store())
            except WriteError as err:
                # Raised from Home Assistant 2027.1 on. The entry must unload all the same.
                _LOGGER.error("Could not save the state of %s: %s", self.entry.title, err)

    @callback
    def _schedule_save(self, delay: float = 30.0) -> None:
        if not self._stopping:
            self._store.async_delay_save(self.state.to_store, delay)

    @callback
    def _sync_device_registry(self) -> None:
        """Push firmware and manufacturer strings read over GATT to the device."""
        if not self.state.fw_version and not self.state.manufacturer:
            return
        dev_reg = dr.async_get(self.hass)
        devices = dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id)
        for device in devices:
            dev_reg.async_update_device(
                device.id,
                sw_version=self.state.fw_version or device.sw_version,
                manufacturer=self.state.manufacturer or device.manufacturer,
            )

    # ------------------------------------------------------------------
    # Advertisements from the tag's own address
    # ------------------------------------------------------------------

    @callback
    def _async_on_base_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if self._stopping:
            return
        self._ingest_base_advertisement(service_info)
        self.async_update_listeners()

    @callback
    def _ingest_base_advertisement(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        adv_age = _advert_age(service_info)
        if service_info.time > self._last_base_adv_time:
            self._last_base_adv_time = service_info.time
            self.state.last_seen = dt_util.utcnow() - timedelta(seconds=adv_age)

        if adv_age <= PRESENCE_TIMEOUT_SECONDS:
            self.state.rssi = service_info.rssi
            self.state.source = service_info.source
            self.state.scanner_name = scanner_friendly_name(
                self.hass, service_info.source
            )
            # A receiver without a room clears the room; an away tag keeps it.
            self.state.room = scanner_room_name(self.hass, service_info.source)
        else:
            self._clear_live_signal()

        name = service_info.name
        if (
            name
            and name.startswith(LOCAL_NAME_PREFIX)
            and name != self.state.local_name
        ):
            self.state.local_name = name
            self._schedule_save()

        self._maybe_schedule_telemetry_poll(adv_age)

    @callback
    def _clear_live_signal(self) -> None:
        self.state.rssi = None
        self.state.source = None
        self.state.scanner_name = None

    @callback
    def _async_refresh_from_history(self, _now: dt.datetime) -> None:
        """Refresh RSSI, scanner and last-seen from memory; never touches the radio.

        An idle tag repeats one unchanged advertisement, which Home Assistant
        records but does not call back for.
        """
        if self._stopping:
            return
        service_info = bluetooth.async_last_service_info(
            self.hass, self.address, connectable=False
        )
        if service_info is not None:
            self._ingest_base_advertisement(service_info)
        elif not self.state.is_present(dt_util.utcnow()):
            self._clear_live_signal()
        self.async_update_listeners()

    # ------------------------------------------------------------------
    # Double-tap "find phone" burst from the derived address
    # ------------------------------------------------------------------

    @callback
    def async_add_button_listener(self, listener: ButtonListener) -> CALLBACK_TYPE:
        """Call ``listener(event_type)`` once per physical double-tap."""
        self._button_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._button_listeners:
                self._button_listeners.remove(listener)

        return _remove

    @callback
    def _async_on_button_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        self._ingest_button_advertisement(service_info)

    @callback
    def _ingest_button_advertisement(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        if self._stopping or service_info.time <= self._last_button_adv_time:
            return
        self._last_button_adv_time = service_info.time
        if not is_button_burst(service_info.manufacturer_data):
            return
        adv_age = _advert_age(service_info)
        self._button_history_pending_clear = True
        if not self._debouncer.observe(time.monotonic() - adv_age):
            return

        self.state.button_press_count += 1
        self.state.last_button_press = dt_util.utcnow() - timedelta(seconds=adv_age)
        self._schedule_save(1.0)
        for listener in list(self._button_listeners):
            listener(EVENT_DOUBLE_PRESS)
        self.async_update_listeners()

    @callback
    def _async_poll_button_history(self, _now: dt.datetime) -> None:
        """Catch burst packets Home Assistant recorded without calling back.

        Every burst repeats one identical iBeacon, so after the first packet
        the manager only updates its history. Once a burst has gone quiet the
        history is cleared, which makes the next burst call back on its very
        first packet.
        """
        if self._stopping:
            return
        service_info = bluetooth.async_last_service_info(
            self.hass, self.button_address, connectable=False
        )
        if service_info is not None:
            self._ingest_button_advertisement(service_info)
        if not self._button_history_pending_clear:
            return
        idle = self._debouncer.idle_for(time.monotonic())
        if idle is not None and idle < HISTORY_CLEAR_IDLE_SECONDS:
            return
        self._button_history_pending_clear = False
        clear_history = getattr(bluetooth, "async_clear_advertisement_history", None)
        if clear_history is not None:
            try:
                clear_history(self.hass, self.button_address)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Clearing button advertisement history failed: %s", err)

    # ------------------------------------------------------------------
    # Lazy telemetry poll
    # ------------------------------------------------------------------

    def _telemetry_poll_due(self) -> bool:
        if time.monotonic() < self._next_telemetry_attempt_mono:
            return False
        last_poll = self.state.last_poll
        if last_poll is None:
            return True
        elapsed = (dt_util.utcnow() - last_poll).total_seconds()
        return elapsed < 0 or elapsed >= TELEMETRY_POLL_INTERVAL_SECONDS

    @callback
    def _maybe_schedule_telemetry_poll(self, adv_age: float) -> None:
        """Start a background telemetry read when one is due and the tag is near."""
        if (
            self._stopping
            or adv_age > TELEMETRY_FRESH_ADVERT_SECONDS
            or self._gatt_lock.locked()
            or self._link is not None
            or (self._telemetry_task is not None and not self._telemetry_task.done())
            or not self._telemetry_poll_due()
            or bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            is None
        ):
            return
        self._telemetry_task = self.entry.async_create_background_task(
            self.hass,
            self._async_background_telemetry_poll(),
            name=f"{DOMAIN}_telemetry_{self.entry.entry_id}",
        )

    async def _async_background_telemetry_poll(self) -> None:
        try:
            await self._async_gatt_session(None)
        except Exception as err:  # noqa: BLE001
            self._telemetry_failures += 1
            backoff = min(
                TELEMETRY_RETRY_BACKOFF_SECONDS * 2 ** (self._telemetry_failures - 1),
                TELEMETRY_RETRY_BACKOFF_MAX_SECONDS,
            )
            self._next_telemetry_attempt_mono = time.monotonic() + backoff
            _LOGGER.debug(
                "Telemetry poll of %s failed (%s); next attempt in %d s",
                self.state.name,
                err,
                backoff,
            )

    # ------------------------------------------------------------------
    # GATT sessions
    # ------------------------------------------------------------------

    async def _async_gatt_session(
        self,
        ring_payload: bytes | None,
        progress: _RingProgress | None = None,
        *,
        hold: bool = False,
    ) -> None:
        """Connect, read telemetry, optionally send one ring command, disconnect.

        ``ring_payload`` is the 16-byte 0x00E4 payload, or None for a
        telemetry-only session. ``progress`` records how far the ring command
        got, for a caller that has to know after a failure. A command the tag
        acknowledged counts as done: what fails after the acknowledgement is
        logged and not raised.

        With ``hold`` the link stays open once the tag has acknowledged the
        command, and the caller has to schedule the automatic stop that closes
        it. A link that is open already is used instead of a new connection.
        """
        if progress is None:
            progress = _RingProgress()
        self._raise_if_stopping()
        async with self._gatt_lock:
            if self._link is not None and await self._async_use_open_link(
                ring_payload, progress, hold=hold
            ):
                return
            self._raise_if_stopping()
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="tag_not_reachable",
                    translation_placeholders={"name": self.state.name},
                )
            client: BleakClient | None = None
            started = time.monotonic()
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
                    client = await establish_connection(
                        BleakClient,
                        ble_device,
                        self.state.name,
                        max_attempts=CONNECT_MAX_ATTEMPTS,
                    )
                _LOGGER.debug(
                    "Connected to %s through %s in %.1f s",
                    self.state.name,
                    _receiver_name(client),
                    time.monotonic() - started,
                )
                self._raise_if_stopping()
                async with asyncio.timeout(GATT_SESSION_TIMEOUT_SECONDS):
                    if ring_payload is not None:
                        # Send CONNECT + RING immediately so slow proxies never
                        # hit the ~5 s unauthenticated idle watchdog.
                        await self._async_send_ring_command(
                            client, ring_payload, progress, hold=hold
                        )
                        if ring_payload == RING_START_PAYLOAD and self._link is None:
                            await self._async_read_telemetry(client, include_identity=False)
                    else:
                        got_telemetry = await self._async_read_telemetry(
                            client,
                            include_identity=(
                                self.state.manufacturer is None or self.state.model is None
                            ),
                        )
                        if not got_telemetry:
                            raise SmartTrackProtocolError(
                                "no telemetry characteristic could be read"
                            )
            except _LINK_ERRORS as err:
                detail = str(err) or type(err).__name__
                if not progress.answered:
                    _LOGGER.debug("GATT session with %s failed: %s", self.state.name, detail)
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="command_failed",
                        translation_placeholders={"name": self.state.name},
                    ) from err
                # The tag took the command. Only what came after its answer was
                # lost: closing the pipe, or the telemetry read.
                _LOGGER.debug(
                    "GATT session with %s ended early after the command was answered: %s",
                    self.state.name,
                    detail,
                )
            finally:
                if client is not None and self._link is None:
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(self._async_disconnect(client))
                if not self._stopping:
                    self.async_update_listeners()

    def _raise_if_stopping(self) -> None:
        if self._stopping:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unloading"
            )

    def _may_hold(self) -> bool:
        """Return True while an automatic stop can still follow on an open link."""
        return self.state.stops_on_command and not self._stopping

    async def _async_use_open_link(
        self, ring_payload: bytes | None, progress: _RingProgress, *, hold: bool
    ) -> bool:
        """Run one exchange on the link a ring left open; the lock is held.

        Returns False when the link turned out to be gone. It is closed then,
        and the caller connects again.
        """
        link = self._link
        assert link is not None
        keep = False
        try:
            if not link.client.is_connected:
                raise BleakError("the link was lost")
            async with asyncio.timeout(GATT_SESSION_TIMEOUT_SECONDS):
                if ring_payload is None:
                    got_telemetry = await self._async_read_telemetry(
                        link.client, include_identity=False
                    )
                    if not link.client.is_connected:
                        raise BleakError("the link was lost")
                    keep = self._may_hold()
                    if not got_telemetry:
                        # The ring still needs this link for its stop, so do not
                        # give it up for another try at the battery.
                        raise HomeAssistantError(
                            translation_domain=DOMAIN,
                            translation_key="command_failed",
                            translation_placeholders={"name": self.state.name},
                        )
                else:
                    _LOGGER.debug("Reusing the open link to %s", self.state.name)
                    await self._async_send_ring_frame(link, ring_payload, progress)
                    keep = hold and self._may_hold()
                    if ring_payload == RING_START_PAYLOAD and not keep:
                        await self._async_read_telemetry(link.client, include_identity=False)
        except _LINK_ERRORS as err:
            _LOGGER.debug(
                "The open link to %s is of no use any more: %s",
                self.state.name,
                str(err) or type(err).__name__,
            )
            return progress.answered
        finally:
            if not keep:
                try:
                    await self._async_close_link()
                except asyncio.CancelledError:
                    if not progress.answered:
                        raise
            if not self._stopping:
                self.async_update_listeners()
        return True

    async def _async_close_link(self) -> None:
        """Disconnect the link a ring left open, if there is one."""
        link, self._link = self._link, None
        if link is not None:
            await asyncio.shield(self._async_disconnect(link.client))

    async def _async_disconnect(self, client: BleakClient) -> None:
        """Always release the link so the tag returns to low-power advertising."""
        try:
            async with asyncio.timeout(DISCONNECT_TIMEOUT_SECONDS):
                await client.disconnect()
            _LOGGER.debug("Disconnected from %s", self.state.name)
        except (BleakError, TimeoutError, OSError, EOFError) as err:
            _LOGGER.debug("Disconnect from %s failed: %s", self.state.name, err)

    async def _async_read_telemetry(
        self,
        client: BleakClient,
        *,
        include_identity: bool,
        budget: float = TELEMETRY_READ_BUDGET_SECONDS,
    ) -> bool:
        """Read the unauthenticated characteristics; return True if any decoded."""
        uuids = [UUID_CHAR_BATTERY, UUID_CHAR_FIRMWARE, UUID_CHAR_TX_POWER]
        if include_identity:
            uuids += [UUID_CHAR_MANUFACTURER, UUID_CHAR_MODEL]
        values: dict[str, bytes] = {}
        try:
            async with asyncio.timeout(budget):
                for uuid in uuids:
                    # The command pipe must never be read; see docs/protocol-spec.md.
                    assert uuid != UUID_COMMAND_PIPE
                    try:
                        values[uuid] = bytes(await client.read_gatt_char(uuid))
                    except (BleakError, OSError, EOFError) as err:
                        _LOGGER.debug("Reading %s failed: %s", uuid, err)
        except TimeoutError:
            _LOGGER.debug("Telemetry read budget used up after %d reads", len(values))
        return self._apply_telemetry(values)

    @callback
    def _apply_telemetry(self, values: dict[str, bytes]) -> bool:
        state = self.state
        decoded_any = False
        registry_dirty = False

        if (raw := values.get(UUID_CHAR_BATTERY)) is not None:
            if (battery := decode_battery_state(raw)) is not None:
                decoded_any = True
                state.battery_level = battery.level
            else:
                _LOGGER.debug("Unknown battery state byte: %s", raw.hex())
        if (firmware := decode_firmware(values.get(UUID_CHAR_FIRMWARE))) is not None:
            decoded_any = True
            if firmware != state.fw_version:
                state.fw_version = firmware
                registry_dirty = True
        if (tx_power := decode_tx_power(values.get(UUID_CHAR_TX_POWER))) is not None:
            decoded_any = True
            state.tx_power = tx_power
        if (manufacturer := decode_ascii(values.get(UUID_CHAR_MANUFACTURER))) is not None:
            decoded_any = True
            if manufacturer != state.manufacturer:
                state.manufacturer = manufacturer
                registry_dirty = True
        if (model := decode_ascii(values.get(UUID_CHAR_MODEL))) is not None:
            decoded_any = True
            state.model = model

        if decoded_any:
            state.last_poll = dt_util.utcnow()
            self._telemetry_failures = 0
            self._next_telemetry_attempt_mono = 0.0
            self._schedule_save()
        if registry_dirty:
            self._sync_device_registry()
        return decoded_any

    async def _async_send_ring_command(
        self,
        client: BleakClient,
        ring_payload: bytes,
        progress: _RingProgress,
        *,
        hold: bool,
    ) -> None:
        """Subscribe, CONNECT, send 0x00E4 and wait for both acknowledgements.

        With ``hold`` the link and its subscription are kept in ``_link`` for
        the stop command, which then needs no second CONNECT.
        """
        assembler = FrameAssembler()
        replies: asyncio.Queue[Frame] = asyncio.Queue()

        def _on_indication(_characteristic: Any, data: bytearray) -> None:
            for frame in assembler.feed(bytes(data)):
                replies.put_nowait(frame)

        await client.start_notify(UUID_COMMAND_PIPE, _on_indication)
        try:
            await client.write_gatt_char(
                UUID_COMMAND_PIPE, build_connect_frame(int(time.time())), response=False
            )
            connect_reply = await self._async_await_reply(replies, reply_cmd(CMD_CONNECT))
            if connect_reply.payload and connect_reply.payload[0] != 0x00:
                raise SmartTrackProtocolError(
                    f"CONNECT rejected with status 0x{connect_reply.payload[0]:02X}"
                )
            link = _OpenLink(client, replies)
            await self._async_send_ring_frame(link, ring_payload, progress)
            if hold and self._may_hold():
                self._link = link
                _LOGGER.debug("Keeping the link to %s open for the stop", self.state.name)
        finally:
            if self._link is None:
                try:
                    await client.stop_notify(UUID_COMMAND_PIPE)
                except (BleakError, TimeoutError, OSError, EOFError) as err:
                    _LOGGER.debug("stop_notify failed: %s", err)

    async def _async_send_ring_frame(
        self, link: _OpenLink, ring_payload: bytes, progress: _RingProgress
    ) -> None:
        """Send one 0x00E4 frame and wait for its acknowledgement."""
        what = "ring" if ring_payload == RING_START_PAYLOAD else "stop"
        if what == "stop":
            # The last word on it: the setting may have changed while connecting.
            self._raise_if_not_stoppable()
        else:
            # Unloaded during the handshake: nothing would stop this ring.
            self._raise_if_stopping()
        # Ring and stop are answered alike. A reply that is here before the
        # command goes out belongs to an earlier one.
        while not link.replies.empty():
            link.replies.get_nowait()
        # From here on the tag may have the frame, whatever becomes of the
        # write call or of the reply.
        progress.sent = True
        await link.client.write_gatt_char(
            UUID_COMMAND_PIPE, build_frame(CMD_RING, ring_payload), response=False
        )
        _LOGGER.debug("Sent the %s command to %s", what, self.state.name)
        await self._async_await_reply(link.replies, reply_cmd(CMD_RING))
        progress.answered = True
        _LOGGER.debug("%s acknowledged the %s command", self.state.name, what)

    @staticmethod
    async def _async_await_reply(replies: asyncio.Queue[Frame], expected_cmd: int) -> Frame:
        """Wait for the indication that answers a request, skipping other frames."""
        try:
            async with asyncio.timeout(REPLY_TIMEOUT_SECONDS):
                while True:
                    frame = await replies.get()
                    if frame.cmd == expected_cmd:
                        return frame
        except TimeoutError as err:
            raise SmartTrackProtocolError(
                f"no 0x{expected_cmd:04X} reply within {REPLY_TIMEOUT_SECONDS:g} s"
            ) from err

    # ------------------------------------------------------------------
    # Public actions
    # ------------------------------------------------------------------

    async def async_ring(self, duration: int | None = None) -> None:
        """Start the buzzer; send the stop after ``duration`` seconds unless 0.

        ``duration`` overrides the stored Ring Duration for this call only. It
        does not apply to a tag that does not stop on command.
        """
        seconds = (
            self.state.ring_duration if duration is None else clamp_ring_duration(duration)
        )
        progress = _RingProgress()
        try:
            await self._async_gatt_session(RING_START_PAYLOAD, progress, hold=seconds > 0)
        except (Exception, asyncio.CancelledError):
            # No answer, or the caller stopped waiting. If the ring frame went
            # out the tag may be ringing all the same, so make sure an automatic
            # stop is pending. One left by an earlier ring is kept as it is.
            pending = self._auto_stop_task
            if progress.sent and (pending is None or pending.done()):
                self._schedule_auto_stop(seconds)
            raise
        # The tag answered the ring command, so it is ringing now.
        if not self.state.stops_on_command:
            seconds = 0
        now = dt_util.utcnow()
        self.state.ring_started = now
        self.state.ring_ends = now + timedelta(seconds=seconds) if seconds > 0 else None
        self.state.ring_stop_failed = False
        if not self._stopping:
            self._start_ring_cycle()
            self.async_update_listeners()
        self._schedule_auto_stop(seconds)

    @callback
    def _schedule_auto_stop(self, seconds: int) -> None:
        """Replace a pending automatic stop with one ``seconds`` from now (0 = none)."""
        self._cancel_auto_stop()
        if seconds > 0 and self._may_hold():
            self._auto_stop_task = self.entry.async_create_background_task(
                self.hass,
                self._async_auto_stop(seconds),
                name=f"{DOMAIN}_auto_stop_{self.entry.entry_id}",
            )

    async def async_stop_ring(self) -> None:
        """Send the stop command now and drop any pending automatic stop."""
        self._raise_if_not_stoppable()
        task = self._auto_stop_task
        if task is not None and self._auto_stop_due:
            # The automatic stop is on its way. Starting over would only lose
            # the connection it has or is making.
            await asyncio.wait([task])
            self._raise_if_not_stoppable()
            if not task.cancelled() and task.exception() is None:
                if self.state.ring_stop_failed:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="command_failed",
                        translation_placeholders={"name": self.state.name},
                    )
                return
        pending = self._auto_stop_task
        had_auto_stop = pending is not None and not pending.done()
        self._cancel_auto_stop()
        try:
            await self._async_gatt_session(RING_STOP_PAYLOAD)
        except asyncio.CancelledError:
            if (had_auto_stop or self._link is not None) and self._auto_stop_task is None:
                # Given up on before the tag answered, and the automatic stop
                # was dropped for it. Let that one stop the ring after all, and
                # close the link if the ring's is still open.
                self._schedule_auto_stop(1)
            raise
        except HomeAssistantError:
            if self.state.ring_started is not None:
                # The automatic stop is cancelled and the stop got no answer:
                # the tag may still be ringing, so say that instead of a countdown.
                self._record_failed_stop()
            raise
        # A ring that was still connecting has scheduled its own stop meanwhile.
        self._cancel_auto_stop()
        self._clear_ring()

    def _raise_if_not_stoppable(self) -> None:
        if not self.state.stops_on_command:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="cannot_stop",
                translation_placeholders={"name": self.state.name},
            )

    @callback
    def _record_failed_stop(self) -> None:
        """Say that the tag may still be ringing, unless no stop is expected of it."""
        if not self.state.stops_on_command:
            return
        self.state.ring_stop_failed = True
        if not self._stopping:
            self.async_update_listeners()

    @callback
    def _clear_ring(self) -> None:
        """End the ring record: the tag accepted the stop, or its cycle is over."""
        self._cancel_ring_cycle()
        self.state.ring_started = None
        self.state.ring_ends = None
        self.state.ring_stop_failed = False
        if not self._stopping:
            self.async_update_listeners()

    @callback
    def _start_ring_cycle(self) -> None:
        """End the ring record by itself when the tag's own cycle is over."""
        self._cancel_ring_cycle()
        self._unsub_ring_cycle = async_call_later(
            self.hass, RING_CYCLE_SECONDS, self._async_ring_cycle_over
        )

    @callback
    def _cancel_ring_cycle(self) -> None:
        if self._unsub_ring_cycle is not None:
            self._unsub_ring_cycle()
            self._unsub_ring_cycle = None

    @callback
    def _async_ring_cycle_over(self, _now: dt.datetime) -> None:
        self._unsub_ring_cycle = None
        if self._auto_stop_task is not None:
            # Still trying to stop it; how that ends decides the record.
            self._start_ring_cycle()
        elif not self.state.ring_stop_failed:
            self._clear_ring()

    async def async_refresh_telemetry(self) -> None:
        """Read battery, firmware and TX power now (one short connection)."""
        await self._async_gatt_session(None)

    @callback
    def async_set_ring_duration(self, seconds: float) -> None:
        """Store the default ring duration."""
        self.state.ring_duration = clamp_ring_duration(seconds)
        self._schedule_save(1.0)
        self.async_update_listeners()

    @callback
    def async_set_stops_on_command(self, stops: bool) -> None:
        """Store whether the stop command works on this tag; off means never send it."""
        self.state.stops_on_command = stops
        if not stops:
            self._cancel_auto_stop()
            if self._link is not None:
                self._auto_stop_task = self.entry.async_create_background_task(
                    self.hass,
                    self._async_release_link(),
                    name=f"{DOMAIN}_release_{self.entry.entry_id}",
                )
            # The tag now plays its own cycle to the end.
            self.state.ring_ends = None
            self.state.ring_stop_failed = False
            started = self.state.ring_started
            cycle = timedelta(seconds=RING_CYCLE_SECONDS)
            # No timer left means that the cycle is over, whatever the clock says.
            if self._unsub_ring_cycle is None or (
                started is not None and dt_util.utcnow() - started >= cycle
            ):
                self._clear_ring()
        self._schedule_save(1.0)
        self.async_update_listeners()

    async def _async_release_link(self) -> None:
        """Close the link of a ring that gets no automatic stop any more."""
        try:
            async with self._gatt_lock:
                await self._async_close_link()
        finally:
            if self._auto_stop_task is asyncio.current_task():
                self._auto_stop_task = None

    @callback
    def _cancel_auto_stop(self) -> None:
        task = self._auto_stop_task
        self._auto_stop_task = None
        self._auto_stop_due = False
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _async_auto_stop(self, seconds: int) -> None:
        due = time.monotonic() + seconds
        try:
            await self._async_read_held_telemetry(min(TELEMETRY_READ_BUDGET_SECONDS, seconds))
            await asyncio.sleep(max(0.0, due - time.monotonic()))
            self._auto_stop_due = True
            try:
                await self._async_gatt_session(RING_STOP_PAYLOAD)
            except HomeAssistantError:
                self._raise_if_cancelled()
                if not self._stopping:
                    await asyncio.sleep(1.0)
                    await self._async_gatt_session(RING_STOP_PAYLOAD)
            self._clear_ring()
        except HomeAssistantError as err:
            self._raise_if_cancelled()
            _LOGGER.warning(
                "Could not stop the ring on %s automatically: %s", self.state.name, err
            )
            # The stop got no answer: the tag may still be ringing. Say so
            # rather than going back to Find it as if it had stopped.
            self._record_failed_stop()
        finally:
            if self._auto_stop_task is asyncio.current_task():
                self._auto_stop_task = None
                self._auto_stop_due = False
                await self._async_close_link()

    @staticmethod
    def _raise_if_cancelled() -> None:
        """Raise the cancel that a session held back while it closed its link."""
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError

    async def _async_read_held_telemetry(self, budget: float) -> None:
        """Read the battery on a ring's open link, after the ring call has returned."""
        async with self._gatt_lock:
            if self._link is None:
                return
            try:
                await self._async_read_telemetry(
                    self._link.client, include_identity=False, budget=budget
                )
            except Exception as err:  # noqa: BLE001 - the stop matters more
                _LOGGER.debug("Battery read during a ring failed: %s", err)
        self.async_update_listeners()


def _advert_age(service_info: bluetooth.BluetoothServiceInfoBleak) -> float:
    """Return how many seconds ago an advertisement was received."""
    return max(0.0, bluetooth.MONOTONIC_TIME() - service_info.time)

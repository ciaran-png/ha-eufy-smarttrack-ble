"""Synthetic fixtures shared by the test modules: adverts and a fake tag."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
from homeassistant.components import bluetooth
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from custom_components.eufy_smarttrack_ble.const import DOMAIN
from custom_components.eufy_smarttrack_ble.protocol import (
    APPLE_COMPANY_ID,
    CMD_CONNECT,
    CMD_RING,
    FIND_PHONE_IBEACON_PREFIX,
    UUID_CHAR_BATTERY,
    UUID_CHAR_FIRMWARE,
    UUID_CHAR_MANUFACTURER,
    UUID_CHAR_MODEL,
    UUID_CHAR_TX_POWER,
    UUID_COMMAND_PIPE,
    UUID_FIND_MY,
    build_frame,
    parse_frame,
    reply_cmd,
)

try:
    # Home Assistant's own test helpers, published from 2026.11 on.
    from pytest_homeassistant.common import (
        MockConfigEntry as MockConfigEntry,
        async_fire_time_changed as async_fire_time_changed,
    )
except ModuleNotFoundError:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry as MockConfigEntry,
        async_fire_time_changed as async_fire_time_changed,
    )

# Synthetic addresses only. The button address is base + 1 on each low byte,
# and the 0xFF low byte wraps to 0x00 without carrying.
TAG_ADDRESS = "AA:BB:CC:DD:EE:FF"
TAG_BUTTON_ADDRESS = "AA:BB:CC:DE:EF:00"
TAG_LOCAL_NAME = "T87B0_ABCD"
SCANNER_SOURCE = "00:00:00:00:00:01"

IBEACON_PAYLOAD = FIND_PHONE_IBEACON_PREFIX + bytes.fromhex("01020304c4")
FIND_MY_PAIRING_DATA = bytes.fromhex("3815cc15133bedb70100") + bytes(11)

CONNECT_REPLY_PAYLOAD = bytes.fromhex("00a10100")
RING_REPLY_PAYLOAD = bytes.fromhex("589cadcde8266223e9ead5ff1f26ba42")


def make_service_info(
    address: str = TAG_ADDRESS,
    *,
    name: str | None = None,
    manufacturer_data: dict[int, bytes] | None = None,
    service_data: dict[str, bytes] | None = None,
    service_uuids: list[str] | None = None,
    rssi: int = -60,
    source: str = SCANNER_SOURCE,
    connectable: bool = True,
    age: float = 0.0,
) -> bluetooth.BluetoothServiceInfoBleak:
    """Build an advertisement as a scanner would report it ``age`` seconds ago."""
    manufacturer_data = manufacturer_data or {}
    service_data = service_data or {}
    service_uuids = service_uuids or []
    return bluetooth.BluetoothServiceInfoBleak(
        name=name or address,
        address=address,
        rssi=rssi,
        manufacturer_data=manufacturer_data,
        service_data=service_data,
        service_uuids=service_uuids,
        source=source,
        device=BLEDevice(address, name, {}),
        advertisement=AdvertisementData(
            name, manufacturer_data, service_data, service_uuids, None, rssi, ()
        ),
        connectable=connectable,
        time=bluetooth.MONOTONIC_TIME() - age,
        tx_power=None,
    )


def idle_advert(**kwargs: Any) -> bluetooth.BluetoothServiceInfoBleak:
    """A paired tag's idle advert: empty payload, name from the scan response."""
    kwargs.setdefault("name", TAG_LOCAL_NAME)
    return make_service_info(TAG_ADDRESS, **kwargs)


def pairing_advert(address: str = TAG_ADDRESS, **kwargs: Any) -> bluetooth.BluetoothServiceInfoBleak:
    """An unpaired tag's advert: Find My service data and no name yet."""
    kwargs.setdefault("service_data", {UUID_FIND_MY: FIND_MY_PAIRING_DATA})
    return make_service_info(address, **kwargs)


def button_advert(**kwargs: Any) -> bluetooth.BluetoothServiceInfoBleak:
    """One packet of the double-tap iBeacon burst."""
    kwargs.setdefault("manufacturer_data", {APPLE_COMPANY_ID: IBEACON_PAYLOAD})
    kwargs.setdefault("connectable", False)
    return make_service_info(TAG_BUTTON_ADDRESS, **kwargs)


def inject(hass: HomeAssistant, info: bluetooth.BluetoothServiceInfoBleak) -> None:
    """Hand an advertisement to Home Assistant's Bluetooth manager."""
    bluetooth.async_get_advertisement_callback(hass)(info)


def make_entry(title: str = "Keys", address: str = TAG_ADDRESS) -> MockConfigEntry:
    """A config entry for the synthetic tag."""
    return MockConfigEntry(
        domain=DOMAIN, title=title, unique_id=address, data={CONF_ADDRESS: address}
    )


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add and set up a config entry."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


class FakeTag:
    """A scripted SmartTrack Link: characteristic values plus FF09 replies.

    ``ops`` records every GATT operation across all connections, in order.
    """

    def __init__(self) -> None:
        self.characteristics: dict[str, bytes] = {
            UUID_CHAR_BATTERY: b"\x00",
            UUID_CHAR_FIRMWARE: bytes([4, 6, 2, 0]),
            UUID_CHAR_TX_POWER: b"\x04",
            UUID_CHAR_MANUFACTURER: b"Anker Innovations Limited".ljust(64, b"\x00"),
            UUID_CHAR_MODEL: b"eufy Security Smart Finder".ljust(64, b"\x00"),
        }
        self.ops: list[tuple[Any, ...]] = []
        self.connect_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.connect_error: Exception | None = None
        # Set to hold a connection attempt until the event is set.
        self.connect_gate: asyncio.Event | None = None
        self.connect_started = asyncio.Event()
        # Every client handed out, newest last.
        self.clients: list[FakeClient] = []
        # Raised by the write of a ring frame, after the frame is recorded.
        self.ring_write_error: Exception | None = None
        self.answer_connect = True
        self.answer_ring = True
        self.split_replies = False
        # Seconds each characteristic read takes, for a link that has gone slow.
        self.read_delay = 0.0
        # Set as soon as a ring frame has been written.
        self.ring_written = asyncio.Event()

    # -- helpers for assertions -------------------------------------------

    @property
    def connections(self) -> int:
        return sum(1 for op in self.ops if op[0] == "connect")

    @property
    def disconnects(self) -> int:
        return sum(1 for op in self.ops if op[0] == "disconnect")

    @property
    def reads(self) -> list[str]:
        return [op[1] for op in self.ops if op[0] == "read"]

    @property
    def writes(self) -> list[bytes]:
        return [op[2] for op in self.ops if op[0] == "write"]

    @property
    def ring_payloads(self) -> list[bytes]:
        frames = [parse_frame(raw) for raw in self.writes]
        return [frame.payload for frame in frames if frame.cmd == CMD_RING]

    def reset(self) -> None:
        self.ops.clear()
        self.connect_calls.clear()


class FakeClient:
    """Stands in for BleakClient on one connection to a FakeTag."""

    def __init__(self, tag: FakeTag) -> None:
        self._tag = tag
        self._notify: Callable[[Any, bytearray], None] | None = None
        self.is_connected = True
        tag.clients.append(self)

    async def read_gatt_char(self, uuid: str) -> bytearray:
        self._tag.ops.append(("read", str(uuid)))
        if str(uuid) == UUID_COMMAND_PIPE:
            raise AssertionError("the command pipe must never be read")
        if self._tag.read_delay:
            await asyncio.sleep(self._tag.read_delay)
        if uuid not in self._tag.characteristics:
            raise BleakError(f"characteristic {uuid} not found")
        return bytearray(self._tag.characteristics[uuid])

    async def start_notify(self, uuid: str, handler: Callable[[Any, bytearray], None]) -> None:
        self._tag.ops.append(("start_notify", str(uuid)))
        self._notify = handler

    async def stop_notify(self, uuid: str) -> None:
        self._tag.ops.append(("stop_notify", str(uuid)))
        self._notify = None

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
        self._tag.ops.append(("write", str(uuid), bytes(data), response))
        if not self.is_connected:
            raise BleakError("not connected")
        frame = parse_frame(bytes(data))
        if frame.cmd == CMD_RING:
            self._tag.ring_written.set()
        if frame.cmd == CMD_CONNECT and self._tag.answer_connect:
            self._indicate(build_frame(reply_cmd(CMD_CONNECT), CONNECT_REPLY_PAYLOAD))
        elif frame.cmd == CMD_RING and self._tag.ring_write_error is not None:
            raise self._tag.ring_write_error
        elif frame.cmd == CMD_RING and self._tag.answer_ring:
            self._indicate(build_frame(reply_cmd(CMD_RING), RING_REPLY_PAYLOAD))

    def acknowledge_ring(self) -> None:
        """Send a ring or stop acknowledgement outside of any command."""
        self._indicate(build_frame(reply_cmd(CMD_RING), RING_REPLY_PAYLOAD))

    def _indicate(self, raw: bytes) -> None:
        handler = self._notify
        if handler is None:
            return
        chunks = [raw[:5], raw[5:]] if self._tag.split_replies else [raw]
        loop = asyncio.get_running_loop()
        for chunk in chunks:
            loop.call_soon(handler, None, bytearray(chunk))

    async def disconnect(self) -> None:
        self._tag.ops.append(("disconnect",))
        self.is_connected = False


def patch_connection(tag: FakeTag) -> Any:
    """Patch ``establish_connection`` so the coordinator talks to ``tag``."""

    async def _establish(*args: Any, **kwargs: Any) -> FakeClient:
        tag.connect_calls.append((args, kwargs))
        tag.connect_started.set()
        if tag.connect_gate is not None:
            await tag.connect_gate.wait()
        if tag.connect_error is not None:
            raise tag.connect_error
        tag.ops.append(("connect",))
        return FakeClient(tag)

    return patch(
        "custom_components.eufy_smarttrack_ble.coordinator.establish_connection",
        _establish,
    )

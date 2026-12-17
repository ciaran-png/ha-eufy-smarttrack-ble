"""Shared fixtures: a real Home Assistant core with its real Bluetooth manager.

Advertisements are injected through ``bluetooth.async_get_advertisement_callback``
so the integration is exercised against Home Assistant's own de-duplication and
history, and GATT is replaced by a scripted fake tag (see ``common.py``). Every
address, name and payload in this suite is synthetic.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
import importlib.util
import json
from pathlib import Path
import sys
import types
from typing import Any
from unittest.mock import PropertyMock, patch

import pytest

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "eufy_smarttrack_ble"


def _install_optional_usb_shims() -> None:
    """Let ``homeassistant.components.bluetooth`` import in a lean dev venv.

    The ``bluetooth`` component depends on ``usb``, which imports two small
    host-USB libraries. CI installs the real ones (see
    scripts/ha_bluetooth_requirements.py); when they are absent these inert
    stand-ins are enough, because no test touches USB discovery.
    """
    if importlib.util.find_spec("aiousbwatcher") is None:
        watcher = types.ModuleType("aiousbwatcher")

        class AIOUSBWatcher:
            def async_register_callback(self, _callback: Any) -> Any:
                return lambda: None

            def async_start(self) -> Any:
                return lambda: None

        class InotifyNotAvailableError(Exception):
            pass

        watcher.AIOUSBWatcher = AIOUSBWatcher  # type: ignore[attr-defined]
        watcher.InotifyNotAvailableError = InotifyNotAvailableError  # type: ignore[attr-defined]
        sys.modules["aiousbwatcher"] = watcher

    if importlib.util.find_spec("serialx") is None:
        serialx = types.ModuleType("serialx")
        common = types.ModuleType("serialx.common")
        for name in ("BaseSerial", "BaseSerialTransport", "ModemPins", "SerialPortInfo"):
            setattr(serialx, name, type(name, (), {}))
        serialx.register_uri_handler = lambda *a, **k: (lambda *a, **k: None)  # type: ignore[attr-defined]
        serialx.list_serial_ports = lambda *a, **k: []  # type: ignore[attr-defined]
        common.ConnectKwargs = dict  # type: ignore[attr-defined]
        serialx.common = common  # type: ignore[attr-defined]
        sys.modules["serialx"] = serialx
        sys.modules["serialx.common"] = common


_install_optional_usb_shims()

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

from .common import FakeTag, patch_connection  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/eufy_smarttrack_ble."""


@pytest.fixture(autouse=True)
def no_deprecation_reports(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Fail when Home Assistant logs a deprecation aimed at this integration."""
    yield
    hits = [
        record.getMessage()
        for record in caplog.get_records("setup") + caplog.get_records("call")
        if "eufy_smarttrack_ble" in record.getMessage()
        and "deprecated" in record.getMessage().lower()
    ]
    assert hits == []


@pytest.fixture
async def bt(hass: HomeAssistant, mock_bluetooth: None) -> AsyncGenerator[None]:
    """Set up the real ``bluetooth`` component without any local adapter."""
    if importlib.util.find_spec("hass_frontend") is None:
        # The card needs the frontend; a lean test venv has no frontend build.
        # The card loading itself is covered in test_card.py.
        hass.config.components.add("frontend")
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    matchers = [{"domain": manifest["domain"], **m} for m in manifest["bluetooth"]]
    with (
        patch(
            "bluetooth_adapters.systems.linux.LinuxAdapters.history",
            new_callable=PropertyMock,
            return_value={},
        ),
        # Only this integration's manifest matchers take part in discovery, so
        # a synthetic advert cannot start a config flow for some other domain.
        patch(
            "homeassistant.components.bluetooth.async_get_bluetooth",
            return_value=matchers,
        ),
    ):
        assert await async_setup_component(hass, "bluetooth", {})
        await hass.async_block_till_done()
    yield


@pytest.fixture
def tag() -> Generator[FakeTag]:
    """A scripted SmartTrack Link behind a patched ``establish_connection``."""
    fake = FakeTag()
    with patch_connection(fake):
        yield fake

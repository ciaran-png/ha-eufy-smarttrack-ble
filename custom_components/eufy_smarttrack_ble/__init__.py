"""The eufy SmartTrack BLE integration.

Local Bluetooth support for the eufy Security SmartTrack Link (T87B0): no cloud,
no account, no key.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, STORAGE_VERSION
from .coordinator import SmartTrackCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

type SmartTrackConfigEntry = ConfigEntry[SmartTrackCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the domain services once.

    The card is registered from async_setup_entry, not here: an ignored tag
    also runs async_setup before Home Assistant 2026.12, and it must not touch
    the dashboard resources.
    """
    async_register_services(hass)
    return True


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the card. A failure here never stops the tags from working."""
    try:
        from .frontend import async_register_card  # noqa: PLC0415

        await async_register_card(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Could not load the eufy tag card", exc_info=True)


async def async_setup_entry(hass: HomeAssistant, entry: SmartTrackConfigEntry) -> bool:
    """Set up one SmartTrack Link tag from a config entry."""
    # Serves the card and adds its resource once a tag exists. Safe to repeat
    # per tag; also puts the resource back if the last tag was removed and a
    # new one added in this run.
    await _async_register_card(hass)
    coordinator = SmartTrackCoordinator(hass, entry)
    await coordinator.async_start()
    entry.runtime_data = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await coordinator.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SmartTrackConfigEntry) -> bool:
    """Unload a config entry and cancel any pending automatic ring stop."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the persisted Store file; the last tag takes the card resource along."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
    try:
        from .frontend import async_unregister_card  # noqa: PLC0415

        await async_unregister_card(hass, entry.entry_id)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not remove the card resource", exc_info=True)

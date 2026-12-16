"""Domain services: eufy_smarttrack_ble.ring and eufy_smarttrack_ble.stop_ring."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
import voluptuous as vol

from .const import (
    ATTR_DURATION,
    DOMAIN,
    MAX_RING_DURATION,
    MIN_RING_DURATION,
    SERVICE_RING,
    SERVICE_STOP_RING,
)

if TYPE_CHECKING:
    from .coordinator import SmartTrackCoordinator

_DEVICE_IDS = vol.All(cv.ensure_list, [cv.string], vol.Length(min=1))

RING_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): _DEVICE_IDS,
        vol.Optional(ATTR_DURATION): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_RING_DURATION, max=MAX_RING_DURATION)
        ),
    }
)
STOP_RING_SCHEMA = vol.Schema({vol.Required(ATTR_DEVICE_ID): _DEVICE_IDS})


@callback
def _coordinators_for_call(
    hass: HomeAssistant, call: ServiceCall
) -> list[SmartTrackCoordinator]:
    """Resolve the targeted devices to loaded SmartTrack coordinators."""
    dev_reg = dr.async_get(hass)
    coordinators: list[SmartTrackCoordinator] = []
    for device_id in call.data[ATTR_DEVICE_ID]:
        device = dev_reg.async_get(device_id)
        if device is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )
        if hasattr(type(device), "config_entry_id") or "config_entry_id" in vars(device):
            entry_ids = [device.config_entry_id] if device.config_entry_id else []
        else:
            entry_ids = list(device.config_entries)
        for entry_id in entry_ids:
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry is None or entry.domain != DOMAIN:
                continue
            if entry.state is not ConfigEntryState.LOADED:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="entry_not_loaded",
                    translation_placeholders={"name": entry.title},
                )
            coordinators.append(entry.runtime_data)
            break
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )
    return coordinators


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the ring and stop_ring services."""

    async def _async_ring(call: ServiceCall) -> None:
        duration = call.data.get(ATTR_DURATION)
        coordinators = _coordinators_for_call(hass, call)
        results = await asyncio.gather(
            *(coordinator.async_ring(duration) for coordinator in coordinators),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                raise result

    async def _async_stop_ring(call: ServiceCall) -> None:
        coordinators = _coordinators_for_call(hass, call)
        results = await asyncio.gather(
            *(coordinator.async_stop_ring() for coordinator in coordinators),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                raise result

    hass.services.async_register(DOMAIN, SERVICE_RING, _async_ring, schema=RING_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_STOP_RING, _async_stop_ring, schema=STOP_RING_SCHEMA
    )

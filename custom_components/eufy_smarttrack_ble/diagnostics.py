"""Diagnostics for eufy SmartTrack BLE, with every address redacted."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import SmartTrackConfigEntry

TO_REDACT = {
    "address",
    "button_address",
    "local_name",
    "scanner_name",
    "source",
    "title",
    "unique_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SmartTrackConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return async_redact_data(
            {
                "entry": {
                    "title": entry.title,
                    "unique_id": entry.unique_id,
                    "data": dict(entry.data),
                },
                "loaded": False,
            },
            TO_REDACT,
        )
    state = coordinator.state
    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
            },
            "addresses": {
                "address": coordinator.address,
                "button_address": coordinator.button_address,
            },
            "state": {
                **state.to_store(),
                "rssi": state.rssi,
                "source": state.source,
                "scanner_name": state.scanner_name,
                "battery_percent": state.battery_percent,
                "battery_low": state.battery_low,
            },
        },
        TO_REDACT,
    )

"""Binary sensors for the SmartTrack Link."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartTrackConfigEntry
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SmartTrack Link binary sensors."""
    async_add_entities([SmartTrackBatteryLow(entry.runtime_data)])


class SmartTrackBatteryLow(SmartTrackEntity, BinarySensorEntity):
    """On when the tag reports a low or critical CR2032."""

    _attr_translation_key = "battery_low"
    _attr_device_class = BinarySensorDeviceClass.BATTERY

    def __init__(self, coordinator: SmartTrackCoordinator) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, "battery_low")

    @property
    def is_on(self) -> bool | None:
        """Return True when the battery is low."""
        return self.coordinator.state.battery_low

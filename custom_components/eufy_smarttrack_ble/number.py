"""Ring duration setting for the SmartTrack Link."""
from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartTrackConfigEntry
from .const import MAX_RING_DURATION, MIN_RING_DURATION
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the ring duration number."""
    async_add_entities([SmartTrackRingDuration(entry.runtime_data)])


class SmartTrackRingDuration(SmartTrackEntity, NumberEntity):
    """How long Ring Tag sounds before it is stopped automatically (0 = never)."""

    _attr_translation_key = "ring_duration"
    _attr_icon = "mdi:timer-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = MIN_RING_DURATION
    _attr_native_max_value = MAX_RING_DURATION
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS

    def __init__(self, coordinator: SmartTrackCoordinator) -> None:
        """Initialize the number."""
        super().__init__(coordinator, "ring_duration")

    @property
    def native_value(self) -> float:
        """Return the stored duration in seconds."""
        return self.coordinator.state.ring_duration

    async def async_set_native_value(self, value: float) -> None:
        """Persist a new duration; it applies from the next ring."""
        self.coordinator.async_set_ring_duration(value)

"""Physical button event for the SmartTrack Link."""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartTrackConfigEntry
from .const import EVENT_DOUBLE_PRESS
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button event entity."""
    async_add_entities([SmartTrackButtonEvent(entry.runtime_data)])


class SmartTrackButtonEvent(SmartTrackEntity, EventEntity):
    """Fires once per double-tap, detected passively from the iBeacon burst."""

    _attr_translation_key = "button"
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types = [EVENT_DOUBLE_PRESS]

    def __init__(self, coordinator: SmartTrackCoordinator) -> None:
        """Initialize the event entity."""
        super().__init__(coordinator, "button")

    async def async_added_to_hass(self) -> None:
        """Subscribe to double-taps."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_button_listener(self._async_handle_press)
        )

    @callback
    def _async_handle_press(self, event_type: str) -> None:
        self._trigger_event(
            event_type, {"press_count": self.coordinator.state.button_press_count}
        )
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Ignore telemetry updates; only a press changes this entity."""

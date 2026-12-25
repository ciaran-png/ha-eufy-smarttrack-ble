"""Whether the stop command works on this SmartTrack Link."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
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
    """Set up the Stops on Command switch."""
    async_add_entities([SmartTrackStopsOnCommand(entry.runtime_data)])


class SmartTrackStopsOnCommand(SmartTrackEntity, SwitchEntity):
    """Off for a tag that rings on after the stop command; it is then never sent."""

    _attr_translation_key = "stops_on_command"
    _attr_icon = "mdi:bell-cancel-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SmartTrackCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, "stops_on_command")

    @property
    def is_on(self) -> bool:
        """Return the stored setting."""
        return self.coordinator.state.stops_on_command

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send stop commands to this tag."""
        self.coordinator.async_set_stops_on_command(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Never send a stop command to this tag, from now on."""
        self.coordinator.async_set_stops_on_command(False)

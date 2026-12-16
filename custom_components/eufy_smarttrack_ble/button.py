"""Ring, stop and refresh buttons for the SmartTrack Link."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartTrackConfigEntry
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity

# Commands are serialised per tag by the coordinator's GATT lock.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SmartTrackButtonDescription(ButtonEntityDescription):
    """Describe a SmartTrack Link action button."""

    press_fn: Callable[[SmartTrackCoordinator], Awaitable[None]]


BUTTONS: tuple[SmartTrackButtonDescription, ...] = (
    SmartTrackButtonDescription(
        key="ring",
        translation_key="ring",
        icon="mdi:bell-ring",
        press_fn=lambda c: c.async_ring(),
    ),
    SmartTrackButtonDescription(
        key="stop_ring",
        translation_key="stop_ring",
        icon="mdi:bell-off",
        press_fn=lambda c: c.async_stop_ring(),
    ),
    SmartTrackButtonDescription(
        key="refresh_telemetry",
        translation_key="refresh_telemetry",
        icon="mdi:refresh",
        entity_category=EntityCategory.DIAGNOSTIC,
        press_fn=lambda c: c.async_refresh_telemetry(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SmartTrack Link buttons."""
    coordinator = entry.runtime_data
    async_add_entities(SmartTrackButton(coordinator, desc) for desc in BUTTONS)


class SmartTrackButton(SmartTrackEntity, ButtonEntity):
    """A button that opens one short GATT session when pressed."""

    entity_description: SmartTrackButtonDescription

    def __init__(
        self, coordinator: SmartTrackCoordinator, desc: SmartTrackButtonDescription
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator, desc.key)
        self.entity_description = desc

    async def async_press(self) -> None:
        """Run the action."""
        await self.entity_description.press_fn(self.coordinator)

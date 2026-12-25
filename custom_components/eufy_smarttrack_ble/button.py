"""Ring, stop and refresh buttons for the SmartTrack Link."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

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

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """On Ring Tag: Home Assistant's record of the last ring it sent.

        The tag does not report whether it is ringing. ``ringing`` is True
        from the tag's answer to the ring command until its answer to a stop,
        or for about a minute, the tag's own cycle, when no automatic stop
        follows. ``ring_ends`` is when the automatic stop is due, None when
        the ring has none. ``stop_failed`` is True when the stop got no
        answer, so the tag may still be ringing. ``stops_on_command`` repeats
        the switch of that name.
        """
        if self.entity_description.key != "ring":
            return None
        state = self.coordinator.state
        return {
            "ringing": state.ring_started is not None,
            "ring_started": state.ring_started.isoformat() if state.ring_started else None,
            "ring_ends": state.ring_ends.isoformat() if state.ring_ends else None,
            "stop_failed": state.ring_stop_failed,
            "stops_on_command": state.stops_on_command,
        }

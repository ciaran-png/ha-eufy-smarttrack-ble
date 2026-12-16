"""Bluetooth presence tracker for the SmartTrack Link."""
from __future__ import annotations

from homeassistant.components.device_tracker import BaseScannerEntity, SourceType
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SmartTrackConfigEntry
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the presence tracker."""
    async_add_entities([SmartTrackTracker(entry.runtime_data)])


class SmartTrackTracker(SmartTrackEntity, BaseScannerEntity):
    """Home while any adapter or proxy heard the tag in the last 15 minutes.

    BaseScannerEntity is the scanner-style tracker that attaches to the tag's
    own device; ScannerEntity itself is keyed on a network MAC address and
    cannot carry device info.
    """

    _attr_name = None
    _attr_source_type = SourceType.BLUETOOTH_LE

    def __init__(self, coordinator: SmartTrackCoordinator) -> None:
        """Initialize the tracker."""
        super().__init__(coordinator, "tracker")

    @property
    def is_connected(self) -> bool:
        """Return True when the tag was heard within the presence window."""
        return self.coordinator.state.is_present(dt_util.utcnow())

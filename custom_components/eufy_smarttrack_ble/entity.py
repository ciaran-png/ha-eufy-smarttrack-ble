"""Base entity for eufy SmartTrack BLE."""
from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_MANUFACTURER, DEFAULT_MODEL, DOMAIN, MODEL_ID
from .coordinator import SmartTrackCoordinator


def build_device_info(coordinator: SmartTrackCoordinator) -> DeviceInfo:
    """Return the device registry description shared by every entity of a tag."""
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.address)},
        connections={(CONNECTION_BLUETOOTH, coordinator.address)},
        name=coordinator.state.name,
        manufacturer=coordinator.state.manufacturer or DEFAULT_MANUFACTURER,
        model=DEFAULT_MODEL,
        model_id=MODEL_ID,
        sw_version=coordinator.state.fw_version,
    )


class SmartTrackEntity(CoordinatorEntity[SmartTrackCoordinator]):
    """Common base for every SmartTrack Link entity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SmartTrackCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_device_info = build_device_info(coordinator)

    @property
    def available(self) -> bool:
        """Stay available: state is restored from the Store while the tag sleeps."""
        return True

"""Sensors for the SmartTrack Link."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import datetime as dt
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartTrackConfigEntry
from .coordinator import SmartTrackCoordinator
from .entity import SmartTrackEntity
from .models import SmartTrackState
from .protocol import BATTERY_LEVELS

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SmartTrackSensorDescription(SensorEntityDescription):
    """Describe a SmartTrack Link sensor."""

    value_fn: Callable[[SmartTrackState], int | str | dt.datetime | None]


SENSORS: tuple[SmartTrackSensorDescription, ...] = (
    SmartTrackSensorDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.battery_percent,
    ),
    SmartTrackSensorDescription(
        key="battery_level",
        translation_key="battery_level",
        device_class=SensorDeviceClass.ENUM,
        options=list(BATTERY_LEVELS),
        value_fn=lambda s: s.battery_level,
    ),
    SmartTrackSensorDescription(
        key="nearest_scanner",
        translation_key="nearest_scanner",
        icon="mdi:bluetooth-audio",
        value_fn=lambda s: s.scanner_name,
    ),
    SmartTrackSensorDescription(
        key="last_seen",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        # To the minute, so an idle tag writes at most once a minute.
        value_fn=lambda s: s.last_seen_minute,
    ),
    SmartTrackSensorDescription(
        key="last_button_press",
        translation_key="last_button_press",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: s.last_button_press,
    ),
    SmartTrackSensorDescription(
        key="button_press_count",
        translation_key="button_press_count",
        icon="mdi:gesture-double-tap",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda s: s.button_press_count,
    ),
    SmartTrackSensorDescription(
        key="rssi",
        translation_key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=True,
        value_fn=lambda s: s.rssi,
    ),
    SmartTrackSensorDescription(
        key="tx_power",
        translation_key="tx_power",
        icon="mdi:signal-variant",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=True,
        value_fn=lambda s: s.tx_power,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartTrackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SmartTrack Link sensors."""
    coordinator = entry.runtime_data
    async_add_entities(SmartTrackSensor(coordinator, desc) for desc in SENSORS)


class SmartTrackSensor(SmartTrackEntity, SensorEntity):
    """A sensor backed by the tag's passive and GATT state."""

    entity_description: SmartTrackSensorDescription

    def __init__(
        self, coordinator: SmartTrackCoordinator, desc: SmartTrackSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, desc.key)
        self.entity_description = desc

    @property
    def native_value(self) -> int | str | dt.datetime | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.state)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """The receiver sensor carries the room that receiver sits in.

        ``room`` is the Home Assistant area of the adapter or proxy that heard
        the tag last, absent when that device has no area. It stays while the
        tag is away, so it reads as the room the tag was last heard in.
        """
        if self.entity_description.key != "nearest_scanner":
            return None
        room = self.coordinator.state.room
        return {"room": room} if room else None

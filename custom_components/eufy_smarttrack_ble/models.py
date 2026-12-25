"""State model and persistence helpers for a SmartTrack Link tag."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from typing import Any, TypeGuard

from .const import (
    DEFAULT_RING_DURATION,
    MAX_RING_DURATION,
    MIN_RING_DURATION,
    PRESENCE_TIMEOUT_SECONDS,
)
from .protocol import BATTERY_LEVELS, BATTERY_LOW_LEVELS, BATTERY_PERCENT_BY_LEVEL

_DATETIME_FIELDS = ("last_seen", "last_button_press", "last_poll")


def clamp_ring_duration(value: Any) -> int:
    """Return a ring duration in whole seconds within the supported range."""
    return max(MIN_RING_DURATION, min(MAX_RING_DURATION, int(value)))


@dataclass
class SmartTrackState:
    """In-memory state for one tag; the durable part is mirrored to a Store."""

    name: str

    # Passive, from advertisements. RSSI and scanner are live-only.
    rssi: int | None = None
    source: str | None = None
    scanner_name: str | None = None
    last_seen: dt.datetime | None = None
    local_name: str | None = None

    # From unauthenticated GATT reads.
    manufacturer: str | None = None
    model: str | None = None
    fw_version: str | None = None
    battery_level: str | None = None
    tx_power: int | None = None
    last_poll: dt.datetime | None = None

    # Physical button.
    last_button_press: dt.datetime | None = None
    button_press_count: int = 0

    # User settings. ``stops_on_command`` is off for a tag that answers the stop
    # command but rings on; it is then never sent.
    ring_duration: int = DEFAULT_RING_DURATION
    stops_on_command: bool = True

    # Live only, never stored. ``room`` is the area of the receiver that heard
    # the tag last; it is kept while the tag is away so the card can say
    # where it was last heard.
    room: str | None = None
    # Home Assistant's own record of a ring: set when the tag answers the
    # ring command, cleared when it answers the stop. The tag never reports
    # whether it is ringing. ``ring_ends`` is None for a ring with no
    # automatic stop; its record is cleared after the tag's own cycle.
    ring_started: dt.datetime | None = None
    ring_ends: dt.datetime | None = None
    ring_stop_failed: bool = False

    @property
    def last_seen_minute(self) -> dt.datetime | None:
        """Return when the tag was last heard, to the minute (fewer writes)."""
        if self.last_seen is None:
            return None
        return self.last_seen.replace(second=0, microsecond=0)

    @property
    def battery_percent(self) -> int | None:
        """Return the percentage that stands for the coarse battery level."""
        if self.battery_level is None:
            return None
        return BATTERY_PERCENT_BY_LEVEL.get(self.battery_level)

    @property
    def battery_low(self) -> bool | None:
        """Return True when the tag reports a low or critical cell."""
        if self.battery_level is None:
            return None
        return self.battery_level in BATTERY_LOW_LEVELS

    def is_present(self, now: dt.datetime) -> bool:
        """Return True when the tag was heard within the presence window."""
        if self.last_seen is None:
            return False
        return (now - self.last_seen).total_seconds() <= PRESENCE_TIMEOUT_SECONDS

    def to_store(self) -> dict[str, Any]:
        """Serialize the durable fields."""
        data: dict[str, Any] = {
            "local_name": self.local_name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "fw_version": self.fw_version,
            "battery_level": self.battery_level,
            "tx_power": self.tx_power,
            "button_press_count": self.button_press_count,
            "ring_duration": self.ring_duration,
            "stops_on_command": self.stops_on_command,
        }
        for field_name in _DATETIME_FIELDS:
            value: dt.datetime | None = getattr(self, field_name)
            data[field_name] = value.isoformat() if value else None
        return data

    def restore_from_store(self, data: dict[str, Any] | None) -> None:
        """Load durable fields from disk, ignoring anything malformed."""
        if not isinstance(data, dict):
            return
        for field_name in ("local_name", "manufacturer", "model", "fw_version"):
            value = data.get(field_name)
            if isinstance(value, str) and value:
                setattr(self, field_name, value)
        if data.get("battery_level") in BATTERY_LEVELS:
            self.battery_level = data["battery_level"]
        tx_power = data.get("tx_power")
        if _is_int(tx_power) and -127 <= tx_power <= 20:
            self.tx_power = tx_power
        count = data.get("button_press_count")
        if _is_int(count) and count >= 0:
            self.button_press_count = count
        duration = data.get("ring_duration")
        if _is_int(duration) and MIN_RING_DURATION <= duration <= MAX_RING_DURATION:
            self.ring_duration = duration
        if isinstance(stops := data.get("stops_on_command"), bool):
            self.stops_on_command = stops
        for field_name in _DATETIME_FIELDS:
            raw = data.get(field_name)
            if not isinstance(raw, str) or not raw:
                continue
            try:
                parsed = dt.datetime.fromisoformat(raw)
            except ValueError:
                continue
            if parsed.tzinfo is not None:
                setattr(self, field_name, parsed)


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)

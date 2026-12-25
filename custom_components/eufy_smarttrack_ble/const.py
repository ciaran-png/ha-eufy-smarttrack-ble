"""Constants for the eufy SmartTrack BLE integration."""
from __future__ import annotations

DOMAIN = "eufy_smarttrack_ble"

DEFAULT_MANUFACTURER = "Anker Innovations"
DEFAULT_MODEL = "SmartTrack Link"
MODEL_ID = "T87B0"
DEFAULT_NAME = "SmartTrack Link"

CONF_LOCAL_NAME = "local_name"

STORAGE_VERSION = 1

# Presence: the tag advertises every ~2-6 s when idle, so 15 minutes of silence
# is a confident "not home".
PRESENCE_TIMEOUT_SECONDS = 900

# Home Assistant's Bluetooth manager only calls back when an advertisement's
# payload changes. An idle tag repeats the same (empty) payload, and every
# button burst repeats the same iBeacon, so the coordinator also reads the
# manager's advertisement history on these timers.
CACHE_REFRESH_INTERVAL_SECONDS = 30
BUTTON_POLL_INTERVAL_SECONDS = 2
HISTORY_CLEAR_IDLE_SECONDS = 4.5

# Lazy GATT telemetry poll (battery, firmware, TX power).
TELEMETRY_POLL_INTERVAL_SECONDS = 12 * 60 * 60
TELEMETRY_FRESH_ADVERT_SECONDS = 30.0
TELEMETRY_RETRY_BACKOFF_SECONDS = 15 * 60
TELEMETRY_RETRY_BACKOFF_MAX_SECONDS = 6 * 60 * 60

# GATT session limits. The tag drops a peer that stays connected for ~5 s
# without sending CONNECT, so the unauthenticated reads get a short budget.
CONNECT_MAX_ATTEMPTS = 3
# One try can take 20 s and fail even on a receiver that hears the tag well.
# Leave room for a third try, which may go through another receiver.
CONNECT_TIMEOUT_SECONDS = 60.0
GATT_SESSION_TIMEOUT_SECONDS = 15.0
TELEMETRY_READ_BUDGET_SECONDS = 3.0
REPLY_TIMEOUT_SECONDS = 3.0
DISCONNECT_TIMEOUT_SECONDS = 5.0

# Ring duration (seconds). 0 = no automatic stop; the tag plays its own cycle.
MIN_RING_DURATION = 0
MAX_RING_DURATION = 30
DEFAULT_RING_DURATION = 5
# How long the tag's built-in cycle lasts when nothing stops it (measured, about).
RING_CYCLE_SECONDS = 60

EVENT_DOUBLE_PRESS = "double_press"

SERVICE_RING = "ring"
SERVICE_STOP_RING = "stop_ring"
ATTR_DURATION = "duration"

"""The room on the receiver sensor, Home Assistant's ring record, last seen, the card."""
from __future__ import annotations

import base64
import inspect
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import subprocess
import types
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.eufy_smarttrack_ble import card_setup, frontend
from custom_components.eufy_smarttrack_ble.coordinator import scanner_room_name
from custom_components.eufy_smarttrack_ble.models import SmartTrackState
from custom_components.eufy_smarttrack_ble.protocol import RING_STOP_PAYLOAD

from .common import SCANNER_SOURCE, FakeTag, idle_advert, inject
from .test_coordinator_and_entities import coordinator_of, press, setup_tag_in_range

pytestmark = pytest.mark.usefixtures("bt")

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "eufy_smarttrack_ble"
CARD_JS = COMPONENT / "frontend" / "eufy-tag-card.js"
PROXY_WIFI = "aa:bb:cc:00:00:f8"


def _proxy(hass: HomeAssistant, *, bt_area=None, parent_area=None, sibling_area=None):
    """A proxy as Home Assistant keeps it: an ESPHome device and a bluetooth device."""
    proxy_entry = MockConfigEntry(domain="esphome")
    proxy_entry.add_to_hass(hass)
    reg = dr.async_get(hass)
    areas = ar.async_get(hass)

    def area(name):
        return areas.async_get_or_create(name).id if name else None

    parent = reg.async_get_or_create(
        config_entry_id=proxy_entry.entry_id,
        identifiers={("esphome", "hall-proxy")},
        connections={(dr.CONNECTION_NETWORK_MAC, PROXY_WIFI)},
        name="Hall proxy",
    )
    reg.async_update_device(parent.id, area_id=area(parent_area))
    bt_entry = MockConfigEntry(domain="bluetooth")
    bt_entry.add_to_hass(hass)
    # Newer Home Assistant takes the parent's id, older ones its identifier.
    if "via_device_id" in inspect.signature(reg.async_get_or_create).parameters:
        via = {"via_device_id": parent.id}
    else:
        via = {"via_device": ("esphome", "hall-proxy")}
    bt = reg.async_get_or_create(
        config_entry_id=bt_entry.entry_id,
        connections={(dr.CONNECTION_BLUETOOTH, SCANNER_SOURCE)},
        **via,
        name="Hall proxy bluetooth",
    )
    if parent_area is None and sibling_area is not None:
        other = reg.async_get_or_create(
            config_entry_id=bt_entry.entry_id, identifiers={("bluetooth", "other")}
        )
        reg.async_update_device(other.id, area_id=area(sibling_area))
    reg.async_update_device(bt.id, area_id=area(bt_area))
    return reg.async_get(bt.id)


# --- Room lookup ---------------------------------------------------------------


async def test_room_on_the_bluetooth_device(hass: HomeAssistant) -> None:
    _proxy(hass, bt_area="Bedroom", parent_area="Kitchen")
    assert scanner_room_name(hass, SCANNER_SOURCE) == "Bedroom"
    assert scanner_room_name(hass, SCANNER_SOURCE.lower()) == "Bedroom"


async def test_room_only_on_the_parent(hass: HomeAssistant) -> None:
    _proxy(hass, parent_area="Kitchen")
    assert scanner_room_name(hass, SCANNER_SOURCE) == "Kitchen"


async def test_room_from_the_same_config_entry(hass: HomeAssistant) -> None:
    _proxy(hass, sibling_area="Garage")
    assert scanner_room_name(hass, SCANNER_SOURCE) == "Garage"


async def test_no_room(hass: HomeAssistant) -> None:
    _proxy(hass)
    assert scanner_room_name(hass, SCANNER_SOURCE) is None
    assert scanner_room_name(hass, None) is None
    assert scanner_room_name(hass, "hci0") is None


async def test_room_attribute_follows_moves_and_renames(hass: HomeAssistant, tag: FakeTag) -> None:
    bt = _proxy(hass, bt_area="Bedroom")
    entry = await setup_tag_in_range(hass, tag)
    sensor = "sensor.keys_nearest_scanner"
    assert hass.states.get(sensor).attributes["room"] == "Bedroom"

    areas = ar.async_get(hass)
    areas.async_update(bt.area_id, name="Main bedroom")  # no advert needed
    await hass.async_block_till_done()
    assert hass.states.get(sensor).attributes["room"] == "Main bedroom"

    dr.async_get(hass).async_update_device(bt.id, area_id=areas.async_get_or_create("Office").id)
    await hass.async_block_till_done()
    assert hass.states.get(sensor).attributes["room"] == "Office"

    # Out of range: the receiver is gone, the last room stays.
    coordinator = coordinator_of(entry)
    coordinator._clear_live_signal()
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    state = hass.states.get(sensor)
    assert state.state == "unknown"
    assert state.attributes["room"] == "Office"

    # A receiver with no room clears it.
    dr.async_get(hass).async_update_device(bt.id, area_id=None)
    coordinator._async_refresh_from_history(None)  # heard again
    await hass.async_block_till_done()
    assert "room" not in hass.states.get(sensor).attributes


async def test_other_sensors_carry_no_room(hass: HomeAssistant, tag: FakeTag) -> None:
    _proxy(hass, bt_area="Bedroom")
    await setup_tag_in_range(hass, tag)
    assert "room" not in hass.states.get("sensor.keys_battery").attributes


# --- Ring record -----------------------------------------------------------------


def _ring_attrs(hass: HomeAssistant) -> dict:
    return dict(hass.states.get("button.keys_ring_tag").attributes)


async def test_ring_record_from_answer_to_stop(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    assert _ring_attrs(hass)["ringing"] is False
    coordinator_of(entry).async_set_ring_duration(30)
    await press(hass, "ring")
    attrs = _ring_attrs(hass)
    assert attrs["ringing"] is True and attrs["stop_failed"] is False
    ends = dt.datetime.fromisoformat(attrs["ring_ends"])
    started = dt.datetime.fromisoformat(attrs["ring_started"])
    assert ends - started == dt.timedelta(seconds=30)
    assert "ringing" not in hass.states.get("button.keys_stop_ring").attributes

    await press(hass, "stop_ring")
    attrs = _ring_attrs(hass)
    assert attrs["ringing"] is False and attrs["ring_ends"] is None


async def test_ring_with_no_automatic_stop_has_no_end(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator_of(entry).async_set_ring_duration(0)
    await press(hass, "ring")
    attrs = _ring_attrs(hass)
    assert attrs["ringing"] is True and attrs["ring_ends"] is None


async def test_unanswered_ring_is_never_shown_as_ringing(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError),
    ):
        await press(hass, "ring")
    assert _ring_attrs(hass)["ringing"] is False


async def test_automatic_stop_clears_the_record(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    await press(hass, "ring")
    with patch("custom_components.eufy_smarttrack_ble.coordinator.asyncio.sleep", AsyncMock()):
        await coordinator._async_auto_stop(1)
    await hass.async_block_till_done()
    assert tag.ring_payloads[-1] == RING_STOP_PAYLOAD
    assert _ring_attrs(hass)["ringing"] is False


async def test_unanswered_automatic_stop_says_so(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    await press(hass, "ring")
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        patch("custom_components.eufy_smarttrack_ble.coordinator.asyncio.sleep", AsyncMock()),
    ):
        await coordinator._async_auto_stop(1)
    await hass.async_block_till_done()
    attrs = _ring_attrs(hass)
    assert attrs["stop_failed"] is True and attrs["ringing"] is True

    tag.answer_ring = True  # Stop from the card works again
    await press(hass, "stop_ring")
    attrs = _ring_attrs(hass)
    assert attrs["stop_failed"] is False and attrs["ringing"] is False


async def test_unanswered_stop_after_an_unanswered_ring_says_so_too(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """The ring frame went out, and neither it nor its automatic stop was answered."""
    entry = await setup_tag_in_range(hass, tag)
    coordinator = coordinator_of(entry)
    coordinator.async_set_ring_duration(0)
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        patch("custom_components.eufy_smarttrack_ble.coordinator.asyncio.sleep", AsyncMock()),
    ):
        with pytest.raises(HomeAssistantError, match="did not answer"):
            await press(hass, "ring")
        await coordinator._async_auto_stop(1)
    await hass.async_block_till_done()
    attrs = _ring_attrs(hass)
    assert attrs["stop_failed"] is True and attrs["ringing"] is False

    tag.answer_ring = True  # Stop from the card works again
    await press(hass, "stop_ring")
    assert _ring_attrs(hass)["stop_failed"] is False


async def test_unanswered_stop_says_the_tag_may_still_ring(hass: HomeAssistant, tag: FakeTag) -> None:
    entry = await setup_tag_in_range(hass, tag)
    coordinator_of(entry).async_set_ring_duration(30)
    await press(hass, "ring")
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError, match="did not answer"),
    ):
        await press(hass, "stop_ring")
    attrs = _ring_attrs(hass)
    assert attrs["stop_failed"] is True and attrs["ringing"] is True


async def test_unanswered_stop_without_a_ring_changes_nothing(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    tag.answer_ring = False
    with (
        patch("custom_components.eufy_smarttrack_ble.coordinator.REPLY_TIMEOUT_SECONDS", 0.05),
        pytest.raises(HomeAssistantError),
    ):
        await press(hass, "stop_ring")
    assert _ring_attrs(hass)["stop_failed"] is False


# --- Last seen -------------------------------------------------------------------


def test_last_seen_is_kept_to_the_minute() -> None:
    state = SmartTrackState(name="Keys")
    assert state.last_seen_minute is None
    state.last_seen = dt.datetime(2026, 12, 17, 14, 2, 41, 500, tzinfo=dt.UTC)
    assert state.last_seen_minute == dt.datetime(2026, 12, 17, 14, 2, tzinfo=dt.UTC)


async def test_last_seen_sensor(hass: HomeAssistant, tag: FakeTag) -> None:
    await setup_tag_in_range(hass, tag)
    state = hass.states.get("sensor.keys_last_seen")
    assert state.attributes["device_class"] == "timestamp"
    assert dt.datetime.fromisoformat(state.state).second == 0


# --- Card loading ------------------------------------------------------------------


class _Resources:
    def __init__(self, items=None) -> None:
        self.items = list(items or [])

    async def async_get_info(self) -> dict:
        return {}

    def async_items(self) -> list[dict]:
        return self.items

    async def async_create_item(self, data: dict) -> None:
        self.items.append({"id": str(len(self.items)), **data})

    async def async_update_item(self, item_id: str, data: dict) -> None:
        for item in self.items:
            if item["id"] == item_id:
                item.update(data)

    async def async_delete_item(self, item_id: str) -> None:
        self.items = [i for i in self.items if i["id"] != item_id]


def _fake_hass(mode: str, resources: _Resources | None = None, entries: tuple = ()):
    async def run(func, *args):
        return func(*args)

    hass = types.SimpleNamespace(
        data={card_setup.LOVELACE: types.SimpleNamespace(resource_mode=mode, resources=resources or _Resources())},
        http=types.SimpleNamespace(async_register_static_paths=AsyncMock()),
        async_add_executor_job=run,
        config_entries=types.SimpleNamespace(
            async_entries=lambda _domain, include_ignore=True: [
                e for e in entries if include_ignore or e.source != "ignore"
            ]
        ),
    )
    return hass


async def test_card_becomes_one_resource_with_a_cache_buster() -> None:
    hass = _fake_hass("storage", _Resources([{"id": "x", "res_type": "module", "url": "/other.js"}]))
    with patch("homeassistant.components.frontend.add_extra_js_url") as extra:
        await frontend.async_register_card(hass)
        await frontend.async_register_card(hass)  # again: still one entry
    items = hass.data[card_setup.LOVELACE].resources.items
    mine = [i for i in items if i["url"].startswith(frontend.CARD_URL)]
    assert len(mine) == 1 and len(items) == 2
    assert re.fullmatch(rf"{re.escape(frontend.CARD_URL)}\?v=0\.3\.0-[0-9a-f]{{8}}", mine[0]["url"])
    extra.assert_not_called()
    path_config = hass.http.async_register_static_paths.call_args.args[0][0]
    assert path_config.url_path == frontend.CARD_URL and Path(path_config.path) == CARD_JS

    await frontend.async_unregister_card(hass, "last-entry")
    assert [i["url"] for i in hass.data[card_setup.LOVELACE].resources.items] == ["/other.js"]


async def test_an_ignored_tag_does_not_keep_the_resource() -> None:
    ignored = types.SimpleNamespace(entry_id="ignored", source="ignore")
    real = types.SimpleNamespace(entry_id="real", source="bluetooth")
    hass = _fake_hass("storage", entries=(ignored, real))
    resources = hass.data[card_setup.LOVELACE].resources
    await frontend.async_register_card(hass)
    await frontend.async_unregister_card(hass, "another-tag")
    assert len(resources.items) == 1  # one tag is still added
    await frontend.async_unregister_card(hass, "real")
    assert resources.items == []


async def test_yaml_resources_fall_back_to_the_module_hook() -> None:
    hass = _fake_hass("yaml")
    with patch("homeassistant.components.frontend.add_extra_js_url") as extra:
        await frontend.async_register_card(hass)
        await frontend.async_register_card(hass)
    extra.assert_called_once()
    assert extra.call_args.args[1].startswith(f"{frontend.CARD_URL}?v=")


async def test_card_registration_failure_never_stops_setup(hass: HomeAssistant, tag: FakeTag) -> None:
    with patch.object(frontend, "async_register_card", AsyncMock(side_effect=RuntimeError)):
        entry = await setup_tag_in_range(hass, tag)
    assert entry.state.name == "LOADED"


def test_card_setup_helpers() -> None:
    card = {"type": "custom:eufy-tag-card", "device": "abc"}
    sections = {"views": [{"type": "sections", "sections": []}]}
    new = card_setup.with_card(sections, card)
    assert new["views"][0]["sections"] == [{"type": "grid", "cards": [card]}]
    assert sections["views"][0]["sections"] == []  # the original is untouched
    assert card_setup.has_card(new, card["type"], "abc")
    assert not card_setup.has_card(new, card["type"], "other")
    assert card_setup.target_view({"strategy": {}}) is None
    assert card_setup.pick_default([("home", "Home"), ("lovelace", "Overview")]) == "lovelace"


async def test_finish_card_adds_once(hass: HomeAssistant) -> None:
    saved = {}
    dashboard = MagicMock(mode="storage", config={"title": "Home"})
    dashboard.async_load = AsyncMock(return_value={"views": [{"title": "Home", "cards": []}]})
    dashboard.async_save = AsyncMock(side_effect=lambda cfg: saved.update(cfg))
    hass.data[card_setup.LOVELACE] = types.SimpleNamespace(dashboards={"home": dashboard})
    entry = MockConfigEntry(domain="eufy_smarttrack_ble")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("eufy_smarttrack_ble", "x")})
    result = await card_setup.async_finish_card(
        hass, {"description": "ready", "result": entry}, "home", "custom:eufy-tag-card"
    )
    assert result["description"] == "ready_card"
    assert result["description_placeholders"] == {"dashboard": "Home"}
    assert saved["views"][0]["cards"] == [{"type": "custom:eufy-tag-card", "device": device.id}]


# --- The card file -----------------------------------------------------------------


def test_card_file_rules() -> None:
    js = CARD_JS.read_text(encoding="utf-8")
    assert 'customElements.get(CARD)' in js and "window.customCards.some" in js
    assert "getGridOptions() {\n    return { columns: 12" in js  # full width by default
    assert "getEntitySuggestion" in js and "getConfigForm" in js and "getStubConfig" in js
    # The accent comes from a theme token that is neither yellow nor red.
    assert "--tag-accent: var(--info-color" in js
    # Every name, room and receiver goes through esc().
    for raw in ("${name}", "${room}", "${receiver}"):
        assert raw not in js
    # Plain words only on screen: no radio jargon anywhere in the card.
    for word in ("dBm", "RSSI", "GATT", "Bluetooth LE"):
        assert word not in js, word
    # No exclamation points in any on-screen sentence.
    for sentence in re.findall(r'"([A-Z][^"<>{}]*\.)"', js):
        assert "!" not in sentence, sentence
    assert "—" not in js


def test_card_file_parses() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    subprocess.run([node, "--check", str(CARD_JS)], check=True)


_CARD_HARNESS = """
globalThis.HTMLElement = class {
  attachShadow() { this.shadowRoot = { addEventListener() {}, innerHTML: "", querySelector: () => null }; }
};
let Card;
globalThis.customElements = { get: () => undefined, define: (_n, c) => { Card = c; } };
globalThis.window = globalThis;
await import(process.argv[1]);
const input = JSON.parse(process.argv[2]);
const entities = {};
for (const [key, id] of Object.entries({ ring: "button.r", stop_ring: "button.s", last_seen: "sensor.l" }))
  entities[id] = { entity_id: id, device_id: "d", platform: "eufy_smarttrack_ble", translation_key: key };
const now = new Date().toISOString();
const card = new Card();
card.setConfig({ device: "d" });
card.hass = {
  entities, devices: {}, callService: async () => {},
  states: { "sensor.l": { state: now, attributes: {} }, "button.r": { state: now, attributes: input.attrs } },
};
if (input.press) await card._press("button.s", "stop");
console.log(card.shadowRoot.innerHTML.replace(/<style>[^]*<[/]style>/, ""));
"""


def render_card(attrs: dict, *, press_stop: bool = False) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    source = "data:text/javascript;base64," + base64.b64encode(CARD_JS.read_bytes()).decode()
    result = subprocess.run(
        [node, "--input-type=module", "-e", _CARD_HARNESS, source,
         json.dumps({"attrs": attrs, "press": press_stop})],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return result.stdout


def test_card_has_no_stop_for_a_tag_that_does_not_stop() -> None:
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=45)).isoformat()
    attrs = {"ringing": True, "ring_started": old, "ring_ends": None, "stop_failed": False}
    html = render_card({**attrs, "stops_on_command": False})
    assert "data-stop" not in html and "data-ring" in html
    assert "should end by itself after about a minute. This tag cannot be stopped from here." in html

    html = render_card({**attrs, "stops_on_command": True})  # Ring Duration 0
    assert "data-stop" in html and "Ringing for about a minute, unless you press Stop." in html


def test_card_says_the_stop_was_accepted_and_no_more() -> None:
    html = render_card({"ringing": False, "stops_on_command": True}, press_stop=True)
    assert "The tag accepted the stop." in html
    assert "note error" not in html and "data-ring" in html


def test_screen_words_follow_the_house_rules() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    assert strings == json.loads((COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))

    def texts(node):
        if isinstance(node, dict):
            for value in node.values():
                yield from texts(value)
        elif isinstance(node, str):
            yield node

    for text in texts({k: strings[k] for k in ("config", "exceptions", "selector")}):
        assert "—" not in text and "!" not in text, text
        for jargon in ("MAC", "GATT", "BLE", "dBm", "RSSI", "connectable", "0x"):
            assert jargon not in text, (jargon, text)
    steps = strings["config"]["step"]
    for step in steps.values():  # every field has a plain description
        assert set(step.get("data", {})) == set(step.get("data_description", {}))
    # Entity names did not change.
    sensor = strings["entity"]["sensor"]
    assert sensor["nearest_scanner"]["name"] == "Nearest Scanner"
    assert strings["entity"]["button"]["ring"]["name"] == "Ring Tag"

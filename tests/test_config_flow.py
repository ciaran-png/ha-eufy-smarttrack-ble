"""Config flow: the Discovered card, listening, the picker, the address, the card."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
import pytest

from custom_components.eufy_smarttrack_ble import config_flow
from custom_components.eufy_smarttrack_ble.config_flow import (
    BLUETOOTH_SETUP_URL,
    CARD_TYPE,
    MANUAL_ENTRY,
    base_address_from_button,
)
from custom_components.eufy_smarttrack_ble.const import CONF_LOCAL_NAME, DOMAIN
from custom_components.eufy_smarttrack_ble.protocol import (
    APPLE_COMPANY_ID,
    UUID_FIND_MY,
    derive_button_address,
)

from .common import (
    TAG_ADDRESS,
    TAG_BUTTON_ADDRESS,
    TAG_LOCAL_NAME,
    FakeTag,
    button_advert,
    idle_advert,
    inject,
    make_entry,
    make_service_info,
    pairing_advert,
    setup_entry,
)

pytestmark = pytest.mark.usefixtures("bt")

SECOND_TAG = "AA:BB:CC:00:00:02"
AIRTAG = "AA:BB:CC:00:00:99"


async def _discover(hass: HomeAssistant, info) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )


async def _user(hass: HomeAssistant) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


def _domain_flows(hass: HomeAssistant) -> list[dict]:
    return [f for f in hass.config_entries.flow.async_progress() if f["handler"] == DOMAIN]


@contextmanager
def scanners(listening: int = 1, connecting: int = 1):
    """Pretend Home Assistant has this many adapters or proxies."""

    def _count(_hass: Any, connectable: bool = True) -> int:
        return connecting if connectable else listening

    with patch.object(config_flow.bluetooth, "async_scanner_count", side_effect=_count):
        yield


@contextmanager
def heard(*infos):
    """What listening hears: each call returns the next advert, None = nothing."""
    mock = AsyncMock(side_effect=[i for i in infos])

    async def _process(*args: Any, **kwargs: Any):
        result = await mock(*args, **kwargs)
        if result is None:
            raise TimeoutError
        return result

    with patch.object(config_flow.bluetooth, "async_process_advertisements", side_effect=_process) as p:
        yield p


async def _finish_progress(hass: HomeAssistant, result: dict) -> dict:
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "searching"
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


# --- Discovered card --------------------------------------------------------


async def test_discovered_tag_is_one_click(hass: HomeAssistant, tag: FakeTag) -> None:
    result = await _discover(hass, idle_advert())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["data_schema"] is None or not result["data_schema"].schema  # no fields
    assert result["description_placeholders"] == {"name": "SmartTrack Link ABCD"}

    with scanners():
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartTrack Link ABCD"
    assert result["description"] == "ready"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS, CONF_LOCAL_NAME: TAG_LOCAL_NAME}
    assert result["result"].unique_id == TAG_ADDRESS
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("button.smarttrack_link_abcd_ring_tag") is not None


async def test_dashboards_are_untouched_until_a_tag_is_added(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """A Discovered card or an open dialog adds no dashboard resource.

    Only adding a tag does, so an ignored or cancelled setup leaves nothing behind.
    """
    from custom_components.eufy_smarttrack_ble import frontend  # noqa: PLC0415

    with patch.object(frontend, "async_register_card", AsyncMock()) as register:
        discovered = await _discover(hass, idle_advert())
        assert discovered["step_id"] == "bluetooth_confirm"
        with scanners(), heard(None):
            dialog = await _user(hass)
            assert dialog["type"] is FlowResultType.SHOW_PROGRESS  # listening
            await hass.async_block_till_done()
            hass.config_entries.flow.async_abort(dialog["flow_id"])
            register.assert_not_awaited()

            result = await hass.config_entries.flow.async_configure(discovered["flow_id"], {})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done(wait_background_tasks=True)
    register.assert_awaited()


async def test_ignoring_a_tag_adds_no_dashboard_resource(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Ignore on the Discovered card adds no resource, loaded or not.

    Before 2026.12 Home Assistant runs async_setup for an ignored entry. Since
    then it does so only once something else loads the integration, as here.
    It never calls async_remove_entry for one, so the card must wait for a
    real tag.
    """
    from custom_components.eufy_smarttrack_ble import frontend  # noqa: PLC0415

    with patch.object(frontend, "async_register_card", AsyncMock()) as register:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IGNORE},
            data={"unique_id": TAG_ADDRESS, "title": "Keys"},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        register.assert_not_awaited()
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        assert DOMAIN in hass.config.components
        register.assert_not_awaited()


async def test_discovery_by_find_my_service_data_without_a_name(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """An unpaired tag heard by a passive scanner: 0xFD44 data starting 38 15."""
    result = await _discover(hass, pairing_advert())
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "SmartTrack Link"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["title"] == "SmartTrack Link"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS}
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_new_tag_whose_name_comes_a_moment_later_shows_its_short_id(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """Seen on a real new tag, 12/17/2026: first advert without a name, then the scan response."""
    answers = [None, pairing_advert(), idle_advert()]
    with patch(
        "custom_components.eufy_smarttrack_ble.config_flow.bluetooth.async_last_service_info",
        side_effect=lambda *_a, **_k: answers.pop(0) if len(answers) > 1 else answers[0],
    ):
        result = await _discover(hass, pairing_advert())
        assert result["description_placeholders"] == {"name": "SmartTrack Link ABCD"}
        flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]
        assert flow["context"]["title_placeholders"] == {"name": "SmartTrack Link ABCD"}
        with scanners():
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["title"] == "SmartTrack Link ABCD"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS, CONF_LOCAL_NAME: TAG_LOCAL_NAME}
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    "info_kwargs",
    [
        # An AirTag in its pairing window: same service data UUID, other product bytes.
        {"service_data": {UUID_FIND_MY: bytes.fromhex("0719") + bytes(19)}},
        # Find My service data that only shares the first byte.
        {"service_data": {UUID_FIND_MY: bytes.fromhex("3816") + bytes(19)}},
        # The UUID advertised as a service with no matching data at all.
        {"service_uuids": [UUID_FIND_MY]},
        # A separated AirTag: Apple manufacturer data only.
        {"manufacturer_data": {APPLE_COMPANY_ID: bytes.fromhex("1219") + bytes(25)}},
        {"name": "AirTag"},
        {"name": "t87b0_abcd"},
    ],
)
async def test_airtags_and_other_find_my_devices_are_rejected(
    hass: HomeAssistant, info_kwargs: dict
) -> None:
    result = await _discover(hass, make_service_info(AIRTAG, **info_kwargs))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_home_assistant_discovers_real_adverts_but_not_airtags(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """End to end through the manifest matchers and the Bluetooth manager."""
    inject(hass, make_service_info(AIRTAG, service_data={UUID_FIND_MY: bytes.fromhex("0719") + bytes(19)}))
    inject(hass, button_advert())  # the button address alone is never offered
    # Discovery flows start as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _domain_flows(hass) == []

    inject(hass, pairing_advert())  # matched by service data
    inject(hass, make_service_info(SECOND_TAG, name="T87B0_0000"))  # matched by name
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = _domain_flows(hass)
    assert sorted(f["context"]["unique_id"] for f in flows) == sorted([TAG_ADDRESS, SECOND_TAG])
    assert all(f["context"]["source"] == config_entries.SOURCE_BLUETOOTH for f in flows)


async def test_discovery_of_a_configured_tag_aborts(hass: HomeAssistant, tag: FakeTag) -> None:
    make_entry().add_to_hass(hass)
    result = await _discover(hass, idle_advert())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_second_window_for_the_same_tag_aborts(hass: HomeAssistant, tag: FakeTag) -> None:
    await _discover(hass, idle_advert())
    result = await _discover(hass, idle_advert())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_in_progress"


# --- Add integration --------------------------------------------------------


async def test_no_bluetooth_at_all(hass: HomeAssistant) -> None:
    with scanners(listening=0, connecting=0):
        result = await _user(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_bluetooth"
    assert result["description_placeholders"] == {"url": BLUETOOTH_SETUP_URL}


async def test_one_tag_heard_goes_straight_to_confirm(hass: HomeAssistant, tag: FakeTag) -> None:
    inject(hass, idle_advert())
    await hass.async_block_till_done()
    with scanners():
        result = await _user(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS, CONF_LOCAL_NAME: TAG_LOCAL_NAME}
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_picker_lists_new_tags_closest_first(hass: HomeAssistant, tag: FakeTag) -> None:
    make_entry(address="AA:BB:CC:00:00:03").add_to_hass(hass)  # configured: not listed
    inject(hass, make_service_info("AA:BB:CC:00:00:03", name="T87B0_0003"))
    inject(hass, idle_advert(rssi=-80))
    inject(hass, make_service_info(SECOND_TAG, name="T87B0_0002", rssi=-50))
    inject(hass, make_service_info(AIRTAG, name="AirTag"))
    await hass.async_block_till_done()
    with scanners():
        result = await _user(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    options = result["data_schema"].schema[CONF_ADDRESS].config["options"]
    assert [o["value"] for o in options] == [SECOND_TAG, TAG_ADDRESS, MANUAL_ENTRY]
    assert options[0]["label"] == "SmartTrack Link 0002, heard just now"
    assert options[2]["label"] == "Enter the tag's address myself"
    for option in options:  # no address or signal numbers on screen
        assert "dBm" not in option["label"] and ":" not in option["label"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS}
    )
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartTrack Link ABCD"
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_picker_manual_choice_leads_to_the_address(hass: HomeAssistant, tag: FakeTag) -> None:
    inject(hass, idle_advert())
    inject(hass, make_service_info(SECOND_TAG, name="T87B0_0002"))
    await hass.async_block_till_done()
    with scanners():
        result = await _user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: MANUAL_ENTRY}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "manual"
    assert list(result["data_schema"].schema) == [CONF_ADDRESS]  # no name field
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: "aa-bb-cc-00-00-09"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: "AA:BB:CC:00:00:09"}
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_listening_finds_a_named_tag(hass: HomeAssistant, tag: FakeTag) -> None:
    with scanners(), heard(idle_advert()) as process:
        result = await _user(hass)
        assert result["progress_action"] == "searching"
        assert result["description_placeholders"] == {"seconds": "60"}
        result = await _finish_progress(hass, result)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "SmartTrack Link ABCD"}
    # A paired tag only says its name to an active scan.
    assert process.call_args.args[3] is config_flow.BluetoothScanningMode.ACTIVE
    matches = process.call_args.args[1]
    assert matches(idle_advert())
    assert not matches(make_service_info(AIRTAG, name="AirTag"))
    assert matches(button_advert())  # the double-press burst
    # A separated AirTag: Apple data, but not the burst.
    assert not matches(
        make_service_info(AIRTAG, manufacturer_data={APPLE_COMPANY_ID: bytes.fromhex("1219") + bytes(25)})
    )


async def test_listening_finds_a_tag_by_its_double_press(hass: HomeAssistant, tag: FakeTag) -> None:
    """A listen-only proxy hears the burst from the derived address."""
    with scanners(connecting=0), heard(button_advert()):
        result = await _user(hass)
        assert result["type"] is FlowResultType.MENU and result["step_id"] == "listen_only"
        assert result["menu_options"] == ["search", MANUAL_ENTRY]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "search"}
        )
        result = await _finish_progress(hass, result)
    assert result["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS}
    assert result["title"] == "SmartTrack Link"
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_listen_only_can_go_to_the_address(hass: HomeAssistant, tag: FakeTag) -> None:
    with scanners(connecting=0):
        result = await _user(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": MANUAL_ENTRY}
        )
        assert result["step_id"] == "manual"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS}
        )
    # Only listening adapters and proxies: the done screen must not promise Find it.
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["description"] == "ready_listen"
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_nothing_heard_then_listen_again(hass: HomeAssistant, tag: FakeTag) -> None:
    with scanners(), heard(None, idle_advert()):
        result = await _user(hass)
        result = await _finish_progress(hass, result)
        assert result["type"] is FlowResultType.MENU and result["step_id"] == "nothing_heard"
        assert result["menu_options"] == ["search", MANUAL_ENTRY]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "search"}
        )
        result = await _finish_progress(hass, result)
    assert result["step_id"] == "bluetooth_confirm"


async def test_nothing_heard_then_type_the_address(hass: HomeAssistant, tag: FakeTag) -> None:
    with scanners(), heard(None):
        result = await _user(hass)
        result = await _finish_progress(hass, result)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": MANUAL_ENTRY}
        )
    assert result["step_id"] == "manual"


def test_base_address_from_button_inverts_the_derivation() -> None:
    assert base_address_from_button(TAG_BUTTON_ADDRESS) == TAG_ADDRESS
    for base in ("AA:BB:CC:00:00:00", "AA:BB:CC:FF:FF:FF", "AA:BB:CC:12:FF:00"):
        assert base_address_from_button(derive_button_address(base)) == base


# --- Typing the address ------------------------------------------------------


async def _manual(hass: HomeAssistant) -> dict:
    with scanners(connecting=0):
        result = await _user(hass)
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": MANUAL_ENTRY}
        )


@pytest.mark.parametrize(
    "typed",
    ["aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabbccddeeff", " AABB.CCDD.EEFF "],
)
async def test_manual_address_for_a_sleeping_tag_needs_no_connection(
    hass: HomeAssistant, tag: FakeTag, typed: str
) -> None:
    result = await _manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: typed}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartTrack Link"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS}
    assert result["result"].unique_id == TAG_ADDRESS
    await hass.async_block_till_done(wait_background_tasks=True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("device_tracker.smarttrack_link").state == "not_home"
    assert tag.connect_calls == []


@pytest.mark.parametrize(
    "typed", ["", "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:00", "zz:bb:cc:dd:ee:ff", "T87B0_ABCD"]
)
async def test_manual_address_validation_then_recovery(
    hass: HomeAssistant, tag: FakeTag, typed: str
) -> None:
    result = await _manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: typed}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "manual"
    assert result["errors"] == {CONF_ADDRESS: "invalid_mac"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_manual_address_already_added(hass: HomeAssistant, tag: FakeTag) -> None:
    make_entry().add_to_hass(hass)
    result = await _manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: "aabbccddeeff"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# --- Add the card to a dashboard? --------------------------------------------


async def test_add_card_step_then_card_added(hass: HomeAssistant, tag: FakeTag) -> None:
    finish = AsyncMock(side_effect=lambda hass, result, key, card: {**result, "description": "ready_card"})
    with (
        patch.object(config_flow, "async_dashboard_choices", AsyncMock(return_value=[("lovelace", "Overview"), ("home", "Home")])),
        patch.object(config_flow, "async_finish_card", finish),
    ):
        result = await _discover(hass, idle_advert())
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM and result["step_id"] == "add_card"
        selector = result["data_schema"].schema["dashboard"]
        assert [o["value"] for o in selector.config["options"]] == ["lovelace", "home", "not_now"]
        assert result["last_step"] is True
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"dashboard": "home"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["description"] == "ready_card"
    assert finish.call_args.args[2:] == ("home", CARD_TYPE)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_add_card_not_now(hass: HomeAssistant, tag: FakeTag) -> None:
    with scanners(), patch.object(config_flow, "async_dashboard_choices", AsyncMock(return_value=[("home", "Home")])):
        result = await _discover(hass, idle_advert())
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"dashboard": "not_now"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["description"] == "ready"
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_dashboard_listing_failure_never_stops_setup(hass: HomeAssistant, tag: FakeTag) -> None:
    with patch.object(config_flow, "async_dashboard_choices", AsyncMock(side_effect=RuntimeError)):
        result = await _discover(hass, idle_advert())
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_card_failure_after_setup_keeps_the_entry(hass: HomeAssistant, tag: FakeTag) -> None:
    with (
        patch.object(config_flow, "async_dashboard_choices", AsyncMock(return_value=[("home", "Home")])),
        patch.object(config_flow, "async_finish_card", AsyncMock(side_effect=RuntimeError)),
    ):
        result = await _discover(hass, idle_advert())
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"dashboard": "home"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    await hass.async_block_till_done(wait_background_tasks=True)


# --- Settings -------------------------------------------------------------------


async def test_ring_length_is_the_entity_not_a_reconfigure_dialog(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """The entry holds only the address; Ring Duration is a config entity."""
    entry = make_entry()
    await setup_entry(hass, entry)
    assert not entry.supports_reconfigure
    assert not entry.supports_options
    await hass.services.async_call(
        "number", "set_value",
        {"entity_id": "number.keys_ring_duration", "value": 12},
        blocking=True,
    )
    assert entry.runtime_data.state.ring_duration == 12
    assert entry.data == {CONF_ADDRESS: TAG_ADDRESS}


@pytest.mark.parametrize("base", ["ready", "ready_listen"])
def test_every_done_screen_has_its_card_variants(base: str) -> None:
    """card_setup turns a done screen into <base>_card or <base>_card_failed."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    folder = Path(config_flow.__file__).parent
    for name in ("strings.json", "translations/en.json"):
        texts = json.loads((folder / name).read_text(encoding="utf-8"))["config"]["create_entry"]
        assert {base, f"{base}_card", f"{base}_card_failed"} <= texts.keys()
        assert "{dashboard}" in texts[f"{base}_card"] and "{dashboard}" in texts[f"{base}_card_failed"]
        if base == "ready_listen":
            assert all("Find it is ready" not in texts[k] for k in (base, f"{base}_card", f"{base}_card_failed"))

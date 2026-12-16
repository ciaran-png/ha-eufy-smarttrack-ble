"""Config flow: Bluetooth discovery, the tag picker, manual MAC entry, rejections."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.eufy_smarttrack_ble.config_flow import MANUAL_ENTRY
from custom_components.eufy_smarttrack_ble.const import CONF_LOCAL_NAME, DOMAIN
from custom_components.eufy_smarttrack_ble.protocol import APPLE_COMPANY_ID, UUID_FIND_MY

from .common import (
    TAG_ADDRESS,
    TAG_LOCAL_NAME,
    FakeTag,
    button_advert,
    idle_advert,
    inject,
    make_entry,
    make_service_info,
    pairing_advert,
)

pytestmark = pytest.mark.usefixtures("bt")

SECOND_TAG = "AA:BB:CC:00:00:02"
AIRTAG = "AA:BB:CC:00:00:99"


async def _discover(hass: HomeAssistant, info) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=info
    )


def _domain_flows(hass: HomeAssistant) -> list[dict]:
    return [f for f in hass.config_entries.flow.async_progress() if f["handler"] == DOMAIN]


# --- Bluetooth discovery --------------------------------------------------


async def test_discovery_by_local_name_and_setup(hass: HomeAssistant, tag: FakeTag) -> None:
    result = await _discover(hass, idle_advert())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "SmartTrack Link ABCD"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Keys"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Keys"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS, CONF_LOCAL_NAME: TAG_LOCAL_NAME}
    assert result["result"].unique_id == TAG_ADDRESS

    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("button.keys_ring_tag") is not None


async def test_discovery_keeps_the_default_name(hass: HomeAssistant, tag: FakeTag) -> None:
    result = await _discover(hass, idle_advert())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartTrack Link ABCD"
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_discovery_by_find_my_service_data_without_a_name(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    """An unpaired tag heard by a passive scanner: 0xFD44 data starting 38 15."""
    result = await _discover(hass, pairing_advert())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": "SmartTrack Link"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_NAME: " "})
    assert result["title"] == "SmartTrack Link"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS}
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


# --- User step ------------------------------------------------------------


async def test_user_step_lists_discovered_tags_and_the_manual_option(
    hass: HomeAssistant, tag: FakeTag
) -> None:
    make_entry(address=SECOND_TAG).add_to_hass(hass)  # configured: must not be listed
    inject(hass, idle_advert(rssi=-58))
    inject(hass, make_service_info(SECOND_TAG, name="T87B0_0000"))
    inject(hass, make_service_info(AIRTAG, name="AirTag"))
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    options = result["data_schema"].schema[CONF_ADDRESS].container
    assert options == {
        TAG_ADDRESS: f"SmartTrack Link ABCD ({TAG_ADDRESS}, -58 dBm)",
        MANUAL_ENTRY: "Enter MAC address manually",
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS, CONF_NAME: "Backpack"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Backpack"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS, CONF_LOCAL_NAME: TAG_LOCAL_NAME}
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_user_step_manual_option_leads_to_mac_entry(hass: HomeAssistant, tag: FakeTag) -> None:
    inject(hass, idle_advert())
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: MANUAL_ENTRY, CONF_NAME: "Wallet"}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: "aa-bb-cc-00-00-02", CONF_NAME: "Wallet"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Wallet"
    assert result["data"] == {CONF_ADDRESS: SECOND_TAG}
    await hass.async_block_till_done(wait_background_tasks=True)


# --- Manual MAC entry -----------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    ["aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabbccddeeff", " AABB.CCDD.EEFF "],
)
async def test_manual_mac_for_a_sleeping_tag_needs_no_connection(
    hass: HomeAssistant, tag: FakeTag, typed: str
) -> None:
    """Nothing is in range: the flow goes straight to manual entry and sets up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "manual"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: typed, CONF_NAME: "Keys"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Keys"
    assert result["data"] == {CONF_ADDRESS: TAG_ADDRESS}
    assert result["result"].unique_id == TAG_ADDRESS

    await hass.async_block_till_done(wait_background_tasks=True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("button.keys_ring_tag") is not None
    assert hass.states.get("device_tracker.keys").state == "not_home"
    assert tag.connect_calls == []


async def test_manual_mac_default_title(hass: HomeAssistant, tag: FakeTag) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "SmartTrack Link"
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    "typed", ["", "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:00", "zz:bb:cc:dd:ee:ff", "T87B0_ABCD"]
)
async def test_manual_mac_validation_then_recovery(
    hass: HomeAssistant, tag: FakeTag, typed: str
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: typed, CONF_NAME: "Keys"}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "manual"
    assert result["errors"] == {CONF_ADDRESS: "invalid_mac"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: TAG_ADDRESS, CONF_NAME: "Keys"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_manual_mac_already_configured(hass: HomeAssistant, tag: FakeTag) -> None:
    make_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: "aabbccddeeff"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

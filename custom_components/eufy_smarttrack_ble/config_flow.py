"""Config flow for eufy SmartTrack BLE.

The short path is one click: the Discovered card, then Add. A tag Home
Assistant has not heard yet is found by listening for up to a minute while
the user presses its button. Typing the address is only offered when the user
asks for it, or when listening could not find the tag.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntryState, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
import voluptuous as vol

from .card_setup import NOT_NOW, async_dashboard_choices, async_finish_card, pick_default
from .const import (
    CONF_LOCAL_NAME,
    DEFAULT_NAME,
    DOMAIN,
    MAX_RING_DURATION,
    MIN_RING_DURATION,
)
from .protocol import (
    APPLE_COMPANY_ID,
    LOCAL_NAME_PREFIX,
    is_find_phone_advertisement,
    is_smarttrack_advertisement,
    normalize_mac,
    short_id_from_local_name,
)

_LOGGER = logging.getLogger(__name__)

MANUAL_ENTRY = "manual"
CONF_DASHBOARD = "dashboard"
CONF_RING_DURATION = "ring_duration"
CARD_TYPE = "custom:eufy-tag-card"
SEARCH_TIMEOUT_SECONDS = 60
# A new tag names itself a moment after its first advert.
NAME_WAIT_SECONDS = 3.0
BLUETOOTH_SETUP_URL = (
    "https://my.home-assistant.io/redirect/config_flow_start/?domain=bluetooth"
)


def _local_name(info: BluetoothServiceInfoBleak) -> str | None:
    """Return the advertised ``T87B0_XXXX`` name, if this advert carried one."""
    name = info.name
    return name if name and name.startswith(LOCAL_NAME_PREFIX) else None


def _is_smarttrack(info: BluetoothServiceInfoBleak) -> bool:
    """Accept SmartTrack Link tags; reject AirTags and other Find My accessories."""
    return is_smarttrack_advertisement(_local_name(info), info.service_data)


def base_address_from_button(button_address: str) -> str:
    """Return the tag's own address from the address its double-press burst uses.

    The inverse of ``protocol.derive_button_address``: each of the three low
    bytes goes down by one, modulo 256, with no carry.
    """
    raw = bytes.fromhex(normalize_mac(button_address).replace(":", ""))
    low = bytes((b - 1) & 0xFF for b in raw[3:])
    return ":".join(f"{b:02X}" for b in raw[:3] + low)


def _tag_address(info: BluetoothServiceInfoBleak) -> str | None:
    """Return the tag address an advert stands for, or None if it is not a tag.

    A tag's own advert names it. A double-press burst comes from a derived
    address, which leads back to the tag, so even a listen-only proxy can find
    a paired tag that way.
    """
    if _is_smarttrack(info):
        return normalize_mac(info.address)
    # Only a real burst payload counts here. (The coordinator also accepts an
    # empty payload, but only from an address it already knows is the button.)
    if (
        APPLE_COMPANY_ID in (info.manufacturer_data or {})
        and is_find_phone_advertisement(info.manufacturer_data)
    ):
        return base_address_from_button(info.address)
    return None


def _default_title(local_name: str | None) -> str:
    short_id = short_id_from_local_name(local_name)
    return f"{DEFAULT_NAME} {short_id}" if short_id else DEFAULT_NAME


def _heard_ago(info: BluetoothServiceInfoBleak) -> str:
    """Plain words for how long ago a tag was heard."""
    age = max(0, int(bluetooth.MONOTONIC_TIME() - info.time))
    if age < 10:
        return "heard just now"
    if age < 60:
        return f"heard {age} seconds ago"
    minutes = age // 60
    return f"heard {minutes} minute{'s' if minutes != 1 else ''} ago"


async def _async_load_card(hass: Any) -> None:
    """Make sure dashboards load the card. Never stops the setup dialog."""
    try:
        from .frontend import async_register_card  # noqa: PLC0415

        await async_register_card(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not load the card", exc_info=True)


class SmartTrackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a tag from the Discovered card, by listening, or by its address."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._address: str | None = None
        self._local_name: str | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._search_task: asyncio.Task[BluetoothServiceInfoBleak | None] | None = None
        # Dashboards offered for the card (asked once, first setup only) and
        # the one picked.
        self._card_choices: list[tuple[str, str]] | None = None
        self._card_dashboard: str | None = None

    @property
    def _title(self) -> str:
        return _default_title(self._local_name)

    # --- Discovered card --------------------------------------------------

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a tag found by Home Assistant's Bluetooth discovery."""
        if not _is_smarttrack(discovery_info):
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(normalize_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._address = normalize_mac(discovery_info.address)
        self._local_name = _local_name(discovery_info)
        await self._async_learn_name(NAME_WAIT_SECONDS)
        self.context["title_placeholders"] = {"name": self._title}
        await _async_load_card(self.hass)
        return await self.async_step_bluetooth_confirm()

    async def _async_learn_name(self, wait: float) -> None:
        """Pick up the tag's own name, so two tags can be told apart.

        The first advert of a new tag carries no name; the scan response that
        does follows within milliseconds. Look again for up to ``wait`` seconds.
        """
        if self._address is None:
            return
        deadline = self.hass.loop.time() + wait
        while self._local_name is None:
            info = bluetooth.async_last_service_info(
                self.hass, self._address, connectable=False
            )
            if info is not None:
                self._local_name = _local_name(info)
            if self._local_name is not None or self.hass.loop.time() >= deadline:
                return
            await asyncio.sleep(0.25)

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One confirm, no fields. The name can be changed later like any device."""
        assert self._address is not None
        if user_input is not None:
            await self._async_learn_name(0)
            return await self._async_ask_card_or_create()
        await self._async_learn_name(0)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": self._title},
        )

    # --- Add integration ----------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Find a tag from the Add integration dialog."""
        if user_input is not None:
            choice = user_input[CONF_ADDRESS]
            if choice == MANUAL_ENTRY:
                return await self.async_step_manual()
            return await self._async_use(choice, self._discovered.get(choice))

        if bluetooth.async_scanner_count(self.hass, connectable=False) == 0:
            return self.async_abort(
                reason="no_bluetooth",
                description_placeholders={"url": BLUETOOTH_SETUP_URL},
            )
        await _async_load_card(self.hass)
        if bluetooth.async_scanner_count(self.hass, connectable=True) == 0:
            return await self.async_step_listen_only()
        return await self._async_pick_or_search()

    async def async_step_listen_only(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Every adapter and proxy only listens: say what that means first."""
        return self.async_show_menu(
            step_id="listen_only", menu_options=["search", MANUAL_ENTRY]
        )

    async def async_step_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Menu choice: look for the tag (again)."""
        return await self._async_pick_or_search()

    @staticmethod
    def _sort_key(item: tuple[str, BluetoothServiceInfoBleak]) -> int:
        return -item[1].rssi

    def _collect_heard_tags(self) -> None:
        configured = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=False):
            address = _tag_address(info)
            if address is None or address in configured or address in self._discovered:
                continue
            self._discovered[address] = info

    async def _async_pick_or_search(self) -> ConfigFlowResult:
        self._collect_heard_tags()
        if not self._discovered:
            return await self.async_step_searching()
        if len(self._discovered) == 1:
            address, info = next(iter(self._discovered.items()))
            return await self._async_use(address, info)
        options = [
            SelectOptionDict(
                value=address,
                label=f"{_default_title(_local_name(info))}, {_heard_ago(info)}",
            )
            for address, info in sorted(self._discovered.items(), key=self._sort_key)
        ]
        options.append(
            SelectOptionDict(value=MANUAL_ENTRY, label="Enter the tag's address myself")
        )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def _async_use(
        self, address: str, info: BluetoothServiceInfoBleak | None
    ) -> ConfigFlowResult:
        address = normalize_mac(address)
        await self.async_set_unique_id(address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        self._address = address
        self._local_name = _local_name(info) if info is not None and _is_smarttrack(info) else None
        self.context["title_placeholders"] = {"name": self._title}
        return await self.async_step_bluetooth_confirm()

    async def _async_wait_for_tag(self) -> BluetoothServiceInfoBleak | None:
        configured = self._async_current_ids(include_ignore=False)

        def _matches(info: BluetoothServiceInfoBleak) -> bool:
            address = _tag_address(info)
            return address is not None and address not in configured

        try:
            return await bluetooth.async_process_advertisements(
                self.hass,
                _matches,
                BluetoothCallbackMatcher(connectable=False),
                # A paired tag only says its name when asked by an active scan.
                BluetoothScanningMode.ACTIVE,
                SEARCH_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return None

    async def async_step_searching(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Listen for up to a minute while the user presses the tag's button."""
        if self._search_task is None:
            self._search_task = self.hass.async_create_task(
                self._async_wait_for_tag(), eager_start=False
            )
        if not self._search_task.done():
            return self.async_show_progress(
                step_id="searching",
                progress_action="searching",
                progress_task=self._search_task,
                description_placeholders={"seconds": str(SEARCH_TIMEOUT_SECONDS)},
            )
        info = self._search_task.result()
        self._search_task = None
        if info is None:
            return self.async_show_progress_done(next_step_id="nothing_heard")
        address = _tag_address(info)
        assert address is not None
        self._discovered[address] = info
        return self.async_show_progress_done(next_step_id="found")

    async def async_step_found(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Listening heard a tag: go to the same confirm as the Discovered card."""
        return await self._async_pick_or_search()

    async def async_step_nothing_heard(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Nothing heard: listen again, or type the address."""
        return self.async_show_menu(
            step_id="nothing_heard", menu_options=["search", MANUAL_ENTRY]
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a tag by its address without connecting to it.

        Nothing is checked over the air here: a sleeping tag must still be
        addable, and the first ring or battery read confirms the address.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                address = normalize_mac(user_input[CONF_ADDRESS])
            except ValueError:
                errors[CONF_ADDRESS] = "invalid_mac"
            else:
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._address = address
                self._local_name = None
                self.context["title_placeholders"] = {"name": self._title}
                return await self._async_ask_card_or_create()

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_ADDRESS): TextSelector()}),
                user_input or {},
            ),
            errors=errors,
        )

    # --- The card -------------------------------------------------------------

    async def _async_ask_card_or_create(self) -> ConfigFlowResult:
        """Ask once whether to add the card to a dashboard, then add the tag."""
        if self._card_choices is None:
            try:
                self._card_choices = await async_dashboard_choices(self.hass)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Could not list dashboards for the card", exc_info=True)
                self._card_choices = []
            if self._card_choices:
                return await self.async_step_add_card()
        return self._create_entry()

    async def async_step_add_card(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optional: put the tag's card on a dashboard once it is added."""
        assert self._card_choices
        if user_input is not None:
            self._card_dashboard = user_input[CONF_DASHBOARD]
            return self._create_entry()
        options = [SelectOptionDict(value=key, label=title) for key, title in self._card_choices]
        options.append(SelectOptionDict(value=NOT_NOW, label="Not now"))
        return self.async_show_form(
            step_id="add_card",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DASHBOARD, default=pick_default(self._card_choices)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.LIST,
                            translation_key="add_card",
                        )
                    )
                }
            ),
            last_step=True,
            description_placeholders={"name": self._title},
        )

    def _create_entry(self) -> ConfigFlowResult:
        assert self._address is not None
        data: dict[str, Any] = {CONF_ADDRESS: self._address}
        if self._local_name:
            data[CONF_LOCAL_NAME] = self._local_name
        # With only listen-only adapters and proxies, Find it cannot work yet.
        can_connect = bluetooth.async_scanner_count(self.hass, connectable=True) > 0
        return self.async_create_entry(
            title=self._title,
            data=data,
            description="ready" if can_connect else "ready_listen",
            description_placeholders={"name": self._title},
        )

    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """The entry is set up and its device exists: add the card if asked."""
        try:
            return await async_finish_card(self.hass, result, self._card_dashboard, CARD_TYPE)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not add the card", exc_info=True)
            return result

    # --- Reconfigure ----------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change how long Find it rings. The address never changes here."""
        entry = self._get_reconfigure_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(
                reason="not_loaded", description_placeholders={"name": entry.title}
            )
        coordinator = entry.runtime_data
        if user_input is not None:
            coordinator.async_set_ring_duration(user_input[CONF_RING_DURATION])
            return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RING_DURATION, default=coordinator.state.ring_duration
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_RING_DURATION,
                            max=MAX_RING_DURATION,
                            step=1,
                            unit_of_measurement="seconds",
                            mode=NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
            description_placeholders={"name": entry.title},
        )

"""Config flow for eufy SmartTrack BLE."""
from __future__ import annotations

from typing import Any

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS, CONF_NAME
import voluptuous as vol

from .const import CONF_LOCAL_NAME, DEFAULT_NAME, DOMAIN
from .protocol import (
    LOCAL_NAME_PREFIX,
    is_smarttrack_advertisement,
    normalize_mac,
    short_id_from_local_name,
)

MANUAL_ENTRY = "manual"
MANUAL_ENTRY_LABEL = "Enter MAC address manually"


def _local_name(info: BluetoothServiceInfoBleak) -> str | None:
    """Return the advertised ``T87B0_XXXX`` name, if this advert carried one."""
    name = info.name
    return name if name and name.startswith(LOCAL_NAME_PREFIX) else None


def _is_smarttrack(info: BluetoothServiceInfoBleak) -> bool:
    """Accept SmartTrack Link tags; reject AirTags and other Find My accessories."""
    return is_smarttrack_advertisement(_local_name(info), info.service_data)


def _default_title(local_name: str | None) -> str:
    short_id = short_id_from_local_name(local_name)
    return f"{DEFAULT_NAME} {short_id}" if short_id else DEFAULT_NAME


class SmartTrackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a tag by Bluetooth discovery, from a list, or by MAC address."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._suggested_name = ""

    def _create_tag_entry(
        self, address: str, name: str | None, local_name: str | None
    ) -> ConfigFlowResult:
        data: dict[str, Any] = {CONF_ADDRESS: address}
        if local_name:
            data[CONF_LOCAL_NAME] = local_name
        title = (name or "").strip() or _default_title(local_name)
        return self.async_create_entry(title=title, data=data)

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a tag found by Home Assistant's Bluetooth discovery."""
        if not _is_smarttrack(discovery_info):
            return self.async_abort(reason="not_supported")

        await self.async_set_unique_id(normalize_mac(discovery_info.address))
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {
            "name": _default_title(_local_name(discovery_info))
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered tag and let the user name it."""
        assert self._discovery_info is not None
        local_name = _local_name(self._discovery_info)
        default_name = _default_title(local_name)

        if user_input is not None:
            return self._create_tag_entry(
                normalize_mac(self._discovery_info.address),
                user_input.get(CONF_NAME),
                local_name,
            )

        return self.async_show_form(
            step_id="bluetooth_confirm",
            data_schema=vol.Schema({vol.Optional(CONF_NAME, default=default_name): str}),
            description_placeholders={"name": default_name},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a discovered tag, or choose to type a MAC address."""
        if user_input is not None:
            choice = user_input[CONF_ADDRESS]
            self._suggested_name = str(user_input.get(CONF_NAME, "")).strip()
            if choice == MANUAL_ENTRY:
                return await self.async_step_manual()
            address = normalize_mac(choice)
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create_tag_entry(
                address, self._suggested_name, _local_name(self._discovered[address])
            )

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=False):
            address = normalize_mac(info.address)
            if address in configured or address in self._discovered:
                continue
            if _is_smarttrack(info):
                self._discovered[address] = info

        if not self._discovered:
            # A paired, idle tag advertises an empty payload and cannot be
            # recognised from the air, so go straight to manual entry.
            return await self.async_step_manual()

        choices = {
            address: f"{_default_title(_local_name(info))} ({address}, {info.rssi} dBm)"
            for address, info in self._discovered.items()
        }
        choices[MANUAL_ENTRY] = MANUAL_ENTRY_LABEL
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(choices),
                    vol.Optional(CONF_NAME, default=""): str,
                }
            ),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a tag by MAC address without connecting to it.

        Nothing is verified over the air here: a sleeping tag must still be
        addable, and the first ring or telemetry read confirms the address.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            self._suggested_name = str(user_input.get(CONF_NAME, "")).strip()
            try:
                address = normalize_mac(user_input[CONF_ADDRESS])
            except ValueError:
                errors[CONF_ADDRESS] = "invalid_mac"
            else:
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                return self._create_tag_entry(address, self._suggested_name, None)

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_ADDRESS): str,
                        vol.Optional(CONF_NAME, default=self._suggested_name): str,
                    }
                ),
                user_input or {},
            ),
            errors=errors,
        )

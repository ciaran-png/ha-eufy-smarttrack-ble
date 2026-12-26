"""Serve the eufy tag card from the integration folder.

The card is one plain JavaScript file, served as a static file. In storage
resource mode it is a dashboard resource, which the frontend reads when a
page first opens a dashboard, so a page that was open during setup still gets
it. In YAML resource mode it falls back to the extra module hook (see
card_setup.py). The URL carries the version and a short file hash so browsers
drop old copies after an update.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .card_setup import async_remove_resource, async_use_resource
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILE = "eufy-tag-card.js"
CARD_URL = f"/{DOMAIN}/frontend/{CARD_FILE}"
_REGISTERED = f"{DOMAIN}_card_registered"
_LOCK = f"{DOMAIN}_card_lock"
_URL = f"{DOMAIN}_card_url"
CARD_TYPE = "custom:eufy-tag-card"


def _card_version(folder: Path) -> str:
    """Return 'version-hash8' for the cache-busting query string."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((folder / "frontend" / CARD_FILE).read_bytes()).hexdigest()
    return f"{manifest.get('version', '0')}-{digest[:8]}"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and make sure dashboards load it.

    Safe to call often: from each entry's setup, so nothing is written to the
    dashboard resources until a tag has been added. Storage resource mode gets
    one resource entry; YAML resource mode, or any failure, falls back to the
    extra module hook.
    """
    lock: asyncio.Lock = hass.data.setdefault(_LOCK, asyncio.Lock())
    async with lock:
        how = hass.data.get(_REGISTERED)
        if how == "extra":
            return
        if how is None:
            folder = Path(__file__).parent
            path = folder / "frontend" / CARD_FILE
            try:
                await hass.http.async_register_static_paths(
                    [StaticPathConfig(CARD_URL, str(path), True)]
                )
            except RuntimeError:
                # Already served, for example after the integration was reloaded.
                _LOGGER.debug("Card path %s is already registered", CARD_URL)
            version = await hass.async_add_executor_job(_card_version, folder)
            hass.data[_URL] = f"{CARD_URL}?v={version}"
        url: str = hass.data[_URL]
        try:
            as_resource = await async_use_resource(hass, url)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not add the card as a dashboard resource", exc_info=True)
            as_resource = False
        if as_resource:
            hass.data[_REGISTERED] = "resource"
            return
        if how == "resource":
            # Already loading as a resource this run; the hook too would load it twice.
            return
        # Imported here so tests without the frontend package can load this.
        from homeassistant.components import frontend  # noqa: PLC0415

        frontend.add_extra_js_url(hass, url)
        hass.data[_REGISTERED] = "extra"


async def async_unregister_card(hass: HomeAssistant, removed_entry_id: str) -> None:
    """Remove the card resource when the last tag is removed.

    Ignored tags do not count: they never added the resource.
    """
    others = [
        e
        for e in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if e.entry_id != removed_entry_id
    ]
    if not others and hass.data.get(_REGISTERED) != "extra":
        await async_remove_resource(hass, CARD_URL)

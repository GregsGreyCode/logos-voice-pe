"""Logos: the household's agents as a Home Assistant conversation agent, and the speaker's button.

The button (3 Dec): the Voice PE's ``Button press`` event entity (official: double_press, triple_press, long_press) and
the Logos firmware's ``Stop`` event entity (press, stop_word) are passed to Logos (``POST /api/v2/voice/button``), which
says what to do with the press; Logos's Settings › Speaker sets it for the household. This only carries it out:

- ``listen``: the speaker says ``say`` ("Yes?" in the agent's voice) and listens without a wake word
  (``assist_satellite.start_conversation``); Logos gives the words to the agent chosen.
- ``say``: the speaker says it (``assist_satellite.announce``), as after a double press that stopped the timers.
- ``none``: nothing (Logos has done what was needed, a ringing timer stopped, or the press is set to nothing).

Only event entities of an ESPHome device that is also a voice satellite count, and only a press made just now (not a
state restored when Home Assistant or the speaker restarts).
"""
from __future__ import annotations

import logging

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import BUTTON_EVENTS, BUTTON_PATH, BUTTON_TIMEOUT_S, CONF_TOKEN, CONF_URL

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CONVERSATION]
FRESH_S = 10        # a press older than this is a restored state, not a press


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, _button_listener(hass, entry)))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _satellite(hass: HomeAssistant, device_id: str) -> str | None:
    """The voice satellite entity of this device (its assist_satellite), or None."""
    for ent in er.async_entries_for_device(er.async_get(hass), device_id):
        if ent.domain == "assist_satellite":
            return ent.entity_id
    return None


def _button_listener(hass: HomeAssistant, entry: ConfigEntry):
    @callback
    def changed(event: Event) -> None:
        entity_id = str(event.data.get("entity_id") or "")
        if not entity_id.startswith("event."):
            return
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or old is None or old.state == "unavailable" or new.state == old.state:
            return
        kind = new.attributes.get("event_type")
        if kind not in BUTTON_EVENTS:
            return
        when = dt_util.parse_datetime(new.state)
        if when is None or abs((dt_util.utcnow() - when).total_seconds()) > FRESH_S:
            return
        ent = er.async_get(hass).async_get(entity_id)
        if ent is None or ent.platform != "esphome" or not ent.device_id or _satellite(hass, ent.device_id) is None:
            return
        hass.async_create_task(_send(hass, entry, ent.device_id, kind))
    return changed


async def _send(hass: HomeAssistant, entry: ConfigEntry, device_id: str, kind: str) -> None:
    url = entry.data[CONF_URL]
    try:
        session = async_get_clientsession(hass)
        async with session.post(f"{url}{BUTTON_PATH}", json={"event": kind, "device_id": device_id},
                                headers={"Authorization": f"Bearer {entry.data[CONF_TOKEN]}"},
                                timeout=aiohttp.ClientTimeout(total=BUTTON_TIMEOUT_S)) as resp:
            if resp.status != 200:
                _LOGGER.warning("Logos answered %s to a button press", resp.status)
                return
            out = await resp.json()
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        _LOGGER.warning("Logos unreachable for a button press: %s", err)
        return
    action = out.get("action") if isinstance(out, dict) else None
    if action not in ("listen", "say"):
        return
    satellite = _satellite(hass, device_id)
    if satellite is None:
        return
    words = str(out.get("say") or "")
    if action == "listen":
        await hass.services.async_call("assist_satellite", "start_conversation",
                                       {"entity_id": satellite, "start_message": words, "preannounce": False})
    elif words:
        await hass.services.async_call("assist_satellite", "announce",
                                       {"entity_id": satellite, "message": words, "preannounce": False})

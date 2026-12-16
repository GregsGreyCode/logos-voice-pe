"""Logos: the household's agents as a Home Assistant conversation agent, the speaker's button, and Logos's timers.

The button (3 Dec): the Voice PE's ``Button press`` event entity (official: double_press, triple_press, long_press) and
the Logos firmware's ``Stop`` event entity (press, stop_word, ring_ended) are passed to Logos (``POST
/api/v2/voice/button``), which says what to do with the press; Logos's Settings › Speaker sets it for the household.
This only carries it out:

- ``listen``: the speaker says ``say`` ("Yes?" in the agent's voice) and listens without a wake word
  (``assist_satellite.start_conversation``); Logos gives the words to the agent chosen.
- ``say``: the speaker says it (``assist_satellite.announce``), as after a double press that stopped the timers.
- ``none``: nothing (Logos has done what was needed, a ringing timer stopped, or the press is set to nothing).

Only event entities of an ESPHome device that is also a voice satellite count, and only a press made just now (not a
state restored when Home Assistant or the speaker restarts). ``ring_ended`` (0.3.0): a ring Logos started on the speaker
ended there (the press, "Stop", "Okay Nabu", the 15-minute cap), so Logos stops that timer everywhere.

Logos timers on the speakers (0.3.0). Logos calls the service ``logos.speaker_timers``::

    entity_id: [assist_satellite.x, ...]     the speakers
    seconds: 600                             its soonest running timer's length (0: none running)
    left: 412                                seconds left on it
    name: pasta                              its name ("" for none)
    ringing: false                           ring on the speaker (the firmware's own timer ring), or stop that ring

and each speaker's firmware action ``logos_timers`` (ESPHome service ``esphome.<node name>_logos_timers``) is called
with it: the LED ring shows the timer as it shows a Home Assistant timer, and rings it the same way. Asked for a
response, the service answers ``{"speakers": {entity_id: "ok" | "no_firmware" | "unavailable" | "not_a_speaker"}}``,
so Logos falls back to announcements on a speaker without the firmware. When Home Assistant has started, and each time
a speaker comes back (a restart, a lost connection), Logos is told (``POST /api/v2/voice/speakers``) and sends its
timers again.

Speech to text (0.5.0, stt.py): Logos's own speech to text as an entity of this integration, which lets Logos end
the listening as soon as it has heard a whole request it does itself. Off until switched on in Configure.
Versions (0.6.0): the service ``logos.speaker_versions`` tells Logos each speaker's firmware (project, version), whether it is
the Logos firmware, the integration's own version and whether a firmware update is on offer (see ``versions.py``).
"""
from __future__ import annotations

import logging

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from . import ring, versions
from .const import (BUTTON_EVENTS, BUTTON_PATH, BUTTON_TIMEOUT_S, CONF_TOKEN, CONF_URL, DEVICE_ACTION, DOMAIN,
                    SERVICE_RING, SERVICE_TIMERS, SERVICE_VERSIONS, SYNC_DELAY_S, SYNC_PATH, SYNC_TIMEOUT_S)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CONVERSATION, Platform.STT]     # stt.py adds its entity only when switched on (Configure)
FRESH_S = 10        # a press older than this is a restored state, not a press

TIMERS_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_ids,
    vol.Optional("seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
    vol.Optional("left", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
    vol.Optional("name", default=""): vol.All(cv.string, vol.Length(max=40)),
    vol.Optional("ringing", default=False): cv.boolean,
})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_options_changed))
    entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, _button_listener(hass, entry)))
    if not hass.services.has_service(DOMAIN, SERVICE_TIMERS):
        async def timers(call: ServiceCall) -> ServiceResponse:
            return await speaker_timers(hass, call.data)
        hass.services.async_register(DOMAIN, SERVICE_TIMERS, timers, schema=TIMERS_SCHEMA,
                                     supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_RING):
        async def speaker_ring(call: ServiceCall) -> ServiceResponse:
            return await ring.speaker_ring(hass, call.data)
        hass.services.async_register(DOMAIN, SERVICE_RING, speaker_ring, schema=ring.RING_SCHEMA,
                                     supports_response=SupportsResponse.OPTIONAL)
    if not hass.services.has_service(DOMAIN, SERVICE_VERSIONS):
        async def speaker_versions(call: ServiceCall) -> ServiceResponse:
            return await versions.speaker_versions(hass, call.data)
        hass.services.async_register(DOMAIN, SERVICE_VERSIONS, speaker_versions, schema=versions.VERSIONS_SCHEMA,
                                     supports_response=SupportsResponse.OPTIONAL)
    entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, _speaker_listener(hass, entry)))
    entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, _ring_listener(hass)))
    entry.async_on_unload(async_at_started(hass, lambda _hass: _schedule_sync(hass, entry, 0)))
    return True


async def _options_changed(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Configure was saved (the speech to text entity, ending the listening): set up again with the new choices."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok and not [e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id]:
        hass.services.async_remove(DOMAIN, SERVICE_TIMERS)
        hass.services.async_remove(DOMAIN, SERVICE_RING)
        hass.services.async_remove(DOMAIN, SERVICE_VERSIONS)
    cancel = hass.data.pop(f"{DOMAIN}_sync_{entry.entry_id}", None)
    if cancel is not None:
        cancel()
    return ok


_satellite = ring.satellite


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


# ── Logos timers on the speakers (0.3.0) ─────────────────────────────────────────────────────

def _device_action(hass: HomeAssistant, device_id: str) -> str | None:
    """This speaker's ``logos_timers`` action as an ESPHome service, or None (see ``ring.device_action``)."""
    return ring.device_action(hass, device_id, DEVICE_ACTION)


async def speaker_timers(hass: HomeAssistant, data) -> dict:
    """``logos.speaker_timers``: each speaker's firmware told; what happened, speaker by speaker."""
    out: dict[str, str] = {}
    registry = er.async_get(hass)
    seconds = int(data.get("seconds") or 0)
    args = {"total_seconds": seconds, "seconds_left": int(data.get("left") or 0) if seconds else 0,
            "timer_name": str(data.get("name") or ""), "ringing": bool(data.get("ringing"))}
    for entity_id in data["entity_id"]:
        ent = registry.async_get(entity_id)
        if ent is None or ent.domain != "assist_satellite" or not ent.device_id:
            out[entity_id] = "not_a_speaker"
            continue
        service = _device_action(hass, ent.device_id)
        if service is None:
            state = hass.states.get(entity_id)
            out[entity_id] = "unavailable" if state is None or state.state == STATE_UNAVAILABLE else "no_firmware"
            continue
        try:
            await hass.services.async_call("esphome", service, args, blocking=True)
            out[entity_id] = "ok"
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("Logos timers: %s did not take them: %s", entity_id, err)
            out[entity_id] = "unavailable"
    return {"speakers": out}


def _speaker_listener(hass: HomeAssistant, entry: ConfigEntry):
    """A voice satellite that comes back (Home Assistant started, the speaker restarted or reconnected): Logos is told
    a moment later, and sends its timers again (a restarted speaker has forgotten them)."""
    @callback
    def changed(event: Event) -> None:
        entity_id = str(event.data.get("entity_id") or "")
        if not entity_id.startswith("assist_satellite."):
            return
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or new.state == STATE_UNAVAILABLE:
            return
        if old is not None and old.state != STATE_UNAVAILABLE:
            return
        _schedule_sync(hass, entry, SYNC_DELAY_S)
    return changed


def _ring_listener(hass: HomeAssistant):
    """The ring (0.5.0): a speaker that starts listening takes the colour of the wake word just heard (when Logos has
    pushed one for it); one that is idle again gets the agent's colour back after a guest's reply; one that came back
    is forgotten (its colour is set again when it is next needed)."""
    @callback
    def changed(event: Event) -> None:
        entity_id = str(event.data.get("entity_id") or "")
        if not entity_id.startswith("assist_satellite."):
            return
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None or new.state == STATE_UNAVAILABLE:
            return
        if old is None or old.state == STATE_UNAVAILABLE:
            ring.forget_speaker(hass, entity_id)
            return
        if new.state == old.state:
            return
        if new.state == "listening":
            hass.async_create_task(ring.wake(hass, entity_id))
        elif new.state == "idle":
            hass.async_create_task(ring.idle(hass, entity_id))
    return changed


def _schedule_sync(hass: HomeAssistant, entry: ConfigEntry, delay: float) -> None:
    """One sync for a burst of speakers coming back (debounced)."""
    key = f"{DOMAIN}_sync_{entry.entry_id}"
    cancel = hass.data.pop(key, None)
    if cancel is not None:
        cancel()

    @callback
    def fire(_now) -> None:
        hass.data.pop(key, None)
        hass.async_create_task(_sync(hass, entry))
    hass.data[key] = async_call_later(hass, max(delay, 0.1), fire)


async def _sync(hass: HomeAssistant, entry: ConfigEntry) -> None:
    url = entry.data[CONF_URL]
    try:
        session = async_get_clientsession(hass)
        async with session.post(f"{url}{SYNC_PATH}", json={"event": "connected"},
                                headers={"Authorization": f"Bearer {entry.data[CONF_TOKEN]}"},
                                timeout=aiohttp.ClientTimeout(total=SYNC_TIMEOUT_S)) as resp:
            if resp.status == 404:
                _LOGGER.debug("Logos has no speaker timers (an older Logos)")
            elif resp.status != 200:
                _LOGGER.warning("Logos answered %s to a speaker sync", resp.status)
    except (aiohttp.ClientError, TimeoutError) as err:
        _LOGGER.info("Logos unreachable for a speaker sync: %s", err)

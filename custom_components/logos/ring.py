"""The LED ring on the speakers (0.5.0): the agent's colour, "the model is off", and the "cannot do it" flash.

Logos calls the service ``logos.speaker_ring`` (see ``speaker_ring``); the integration also sets the ring's colour
itself, at the wake word and from the converse response (``colour``, ``guest``), and flashes it for ``"ring": "cannot"``.
Each is one of the firmware's API actions (``firmware/logos-voice-pe.yaml``); a speaker whose firmware has none of them
answers ``no_firmware``. Everything kept here is in memory: Logos sends it again when Home Assistant has started and
each time a speaker comes back (``POST /api/v2/voice/speakers``).
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

import voluptuous as vol

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import ACTION_CANNOT, ACTION_COLOUR, ACTION_MODEL, DOMAIN

_LOGGER = logging.getLogger(__name__)

KEY = f"{DOMAIN}_ring"
WHITE = (255, 255, 255)         # a voice Logos did not know: the reply is shown in white
LAST_WAKE_UP = "assist_pipeline.last_wake_up"   # assist_pipeline.const.DATA_LAST_WAKE_UP: wake word -> time.monotonic()
WAKE_FRESH_S = 3                # a wake word older than this was not the one that just started this run

_byte = vol.All(vol.Coerce(int), vol.Range(min=0, max=255))
COLOUR = vol.All(vol.ExactSequence([_byte, _byte, _byte]), vol.Coerce(tuple))

RING_SCHEMA = vol.Schema({
    vol.Optional("entity_id", default=[]): vol.All(vol.Any(str, list), lambda v: [v] if isinstance(v, str) else v),
    vol.Optional("colour"): COLOUR,
    vol.Optional("model"): vol.Coerce(bool),
    vol.Optional("cannot", default=False): vol.Coerce(bool),
    vol.Optional("colours"): vol.Schema({str: COLOUR}),
})


def _memory(hass: HomeAssistant) -> dict:
    return hass.data.setdefault(KEY, {"map": {}, "last": {}, "restore": {}})


def forget_speaker(hass: HomeAssistant, entity_id: str) -> None:
    """A speaker that came back has forgotten its colour (a restart may keep the last, but it cannot be relied on)."""
    mem = _memory(hass)
    mem["last"].pop(entity_id, None)
    mem["restore"].pop(entity_id, None)


def parse_colour(value: Any) -> tuple[int, int, int] | None:
    """[r, g, b] (0 to 255 each, not all 0) from what Logos sent, or None."""
    try:
        r, g, b = COLOUR(value)
    except (vol.Invalid, TypeError, ValueError):
        return None
    return (r, g, b) if (r, g, b) != (0, 0, 0) else None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name).lower()).strip()


def lookup(hass: HomeAssistant, phrase: str) -> tuple[int, int, int] | None:
    """The colour for a wake word as Home Assistant names it ("hey_finn", "Finn"), from the map Logos pushed: tried as
    given, then without a leading "hey", "ok" or "okay"."""
    table = {_norm(k): v for k, v in _memory(hass)["map"].items()}
    name = _norm(phrase)
    for candidate in (name, re.sub(r"^(hey|ok|okay) ", "", name)):
        if candidate in table:
            return table[candidate]
    return None


def recent_wake_phrase(hass: HomeAssistant) -> str | None:
    """The wake word Home Assistant's pipeline heard last, if within WAKE_FRESH_S. Home Assistant records it (it is how
    it stops a double wake) in ``hass.data``; there is no public event for a wake word, so this reads that."""
    try:
        seen = hass.data.get(LAST_WAKE_UP) or {}
        phrase, when = max(seen.items(), key=lambda kv: kv[1])
    except (ImportError, ValueError, TypeError):
        return None
    return phrase if time.monotonic() - when <= WAKE_FRESH_S else None


def satellite(hass: HomeAssistant, device_id: str) -> str | None:
    """The voice satellite entity of this device (its assist_satellite), or None."""
    for ent in er.async_entries_for_device(er.async_get(hass), device_id):
        if ent.domain == "assist_satellite":
            return ent.entity_id
    return None


def device_action(hass: HomeAssistant, device_id: str, action: str) -> str | None:
    """This speaker's firmware action as an ESPHome service (``<node name>_<action>``), or None when its firmware has
    none (the official firmware, an older Logos one) or it is not connected (ESPHome registers a device's actions
    while it is connected)."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != "esphome":
            continue
        info = getattr(getattr(entry, "runtime_data", None), "device_info", None)
        node = getattr(info, "name", None) or entry.data.get("device_name")
        if node:
            service = f"{str(node).replace('-', '_')}_{action}"
            if hass.services.has_service("esphome", service):
                return service
    return None


async def _tell(hass: HomeAssistant, entity_id: str, calls: list[tuple[str, dict]]) -> str:
    """Call each firmware action on one speaker. ``ok``; ``no_firmware`` when any is missing (the others are still
    called); ``unavailable`` when the speaker is not connected or a call failed; ``not_a_speaker``."""
    ent = er.async_get(hass).async_get(entity_id)
    if ent is None or ent.domain != "assist_satellite" or not ent.device_id:
        return "not_a_speaker"
    word = "ok"
    for action, args in calls:
        service = device_action(hass, ent.device_id, action)
        if service is None:
            state = hass.states.get(entity_id)
            if state is None or state.state == STATE_UNAVAILABLE:
                return "unavailable"
            word = "no_firmware"
            continue
        try:
            await hass.services.async_call("esphome", service, args, blocking=True)
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("Logos ring: %s did not take %s: %s", entity_id, action, err)
            return "unavailable"
    return word


def _colour_call(colour: tuple[int, int, int]) -> tuple[str, dict]:
    return ACTION_COLOUR, {"red": colour[0], "green": colour[1], "blue": colour[2]}


async def set_colour(hass: HomeAssistant, entity_id: str, colour: tuple[int, int, int], force: bool = False) -> str:
    """Set a speaker's ring colour; not again when it already has it (the firmware keeps it in flash)."""
    mem = _memory(hass)
    if not force and mem["last"].get(entity_id) == colour:
        return "ok"
    word = await _tell(hass, entity_id, [_colour_call(colour)])
    if word == "ok":
        mem["last"][entity_id] = colour
    return word


async def flash_cannot(hass: HomeAssistant, entity_id: str) -> str:
    return await _tell(hass, entity_id, [(ACTION_CANNOT, {})])


async def speaker_ring(hass: HomeAssistant, data) -> dict:
    """``logos.speaker_ring``: the colour map kept, each speaker's firmware told; what happened, speaker by speaker."""
    mem = _memory(hass)
    if "colours" in data:
        mem["map"] = dict(data["colours"])
    out: dict[str, str] = {}
    for entity_id in data["entity_id"]:
        calls: list[tuple[str, dict]] = []
        if "colour" in data:
            calls.append(_colour_call(data["colour"]))
        if "model" in data:
            calls.append((ACTION_MODEL, {"available": bool(data["model"])}))
        if data.get("cannot"):
            calls.append((ACTION_CANNOT, {}))
        out[entity_id] = await _tell(hass, entity_id, calls)
        if "colour" in data and out[entity_id] == "ok":
            mem["last"][entity_id] = data["colour"]
            mem["restore"].pop(entity_id, None)
    return {"speakers": out}


async def wake(hass: HomeAssistant, entity_id: str) -> None:
    """A speaker started listening: if the wake word just heard is in Logos's map, the ring takes that agent's colour."""
    phrase = recent_wake_phrase(hass)
    colour = lookup(hass, phrase) if phrase else None
    if colour is not None:
        await set_colour(hass, entity_id, colour)


async def idle(hass: HomeAssistant, entity_id: str) -> None:
    """A speaker is idle again: after a guest's reply the agent's colour comes back."""
    colour = _memory(hass)["restore"].pop(entity_id, None)
    if colour is not None:
        await set_colour(hass, entity_id, colour)


async def apply_response(hass: HomeAssistant, entity_id: str, look: dict, data: dict) -> None:
    """What Logos's converse response says about the ring (``colour``, ``guest``), applied as soon as it is seen
    (a streamed answer may say it on any line; say it before the first words to colour the reply). ``look`` is this
    request's memory. A guest's reply is white; the agent's colour is restored when the speaker is idle again."""
    if "colour" in data:
        look["colour"] = parse_colour(data["colour"])
    if "guest" in data:
        look["guest"] = data["guest"] is True
    mem = _memory(hass)
    if look.get("guest"):
        if "base" not in look:
            look["base"] = look.get("colour") or mem["last"].get(entity_id)
        if look["base"] is not None:
            mem["restore"][entity_id] = look["base"]
        else:
            mem["restore"].pop(entity_id, None)
        await set_colour(hass, entity_id, WHITE)
    elif look.get("colour") is not None:
        mem["restore"].pop(entity_id, None)
        await set_colour(hass, entity_id, look["colour"])

"""What each speaker runs (0.6.0): its firmware, the integration's own version, and whether an update is on offer.

Logos calls ``logos.speaker_versions`` (asked for a response)::

    entity_id: [assist_satellite.x, ...]     the speakers

and gets::

    {"integration": "0.6.0",
     "speakers": {"assist_satellite.x": {
         "status": "ok",                      ok | unavailable (not connected: what Home Assistant last knew) | not_a_speaker
         "logos_firmware": true,              the Logos firmware (any version), false for the official one
         "project": "Logos.Voice PE",         the ESPHome project name the firmware reports, or null (firmware older than 0.6.0)
         "version": "0.6.0",                  the project version, or null (a Logos firmware of 0.5.0 or older reports none)
         "esphome": "2026.11.0",              the ESPHome version it was built with, or null
         "update": {"entity_id": "update.x", "state": "on", "available": true, "installing": false,
                    "installed": "0.5.9", "latest": "0.6.0", "release_url": "https://..."} | null}}}

``update`` is the speaker's own firmware ``update`` entity (the one the Logos firmware reads Logos's manifest with), or null
when the speaker has none (the official firmware, a Logos firmware before 0.6.0). A Logos firmware with no project is
one of 0.5.0 or older: it has the ``logos_timers`` action, so ``logos_firmware`` is true and ``version`` is null.
"""
from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration

from . import ring
from .const import DEVICE_ACTION, DOMAIN, FIRMWARE_PROJECT

VERSIONS_SCHEMA = vol.Schema({vol.Required("entity_id"): cv.entity_ids})
_SW_VERSION = re.compile(r"^(?P<version>\S+) \(ESPHome (?P<esphome>[^)\s]+)\)")


def _device_info(hass: HomeAssistant, device) -> Any:
    """The connected ESPHome entry's device info (project name and versions as the device reported them), or None."""
    for entry_id in device.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.domain == "esphome":
            info = getattr(getattr(entry, "runtime_data", None), "device_info", None)
            if info is not None:
                return info
    return None


def _firmware(hass: HomeAssistant, device) -> tuple[str | None, str | None, str | None]:
    """(project, version, esphome version): from the device as it reported itself, else from what Home Assistant
    registered (manufacturer "Logos", model "Voice PE", sw_version "0.6.0 (ESPHome 2026.11.0)")."""
    info = _device_info(hass, device)
    project = getattr(info, "project_name", None) or None
    if info is not None:
        return project, (getattr(info, "project_version", None) or None) if project else None, \
            getattr(info, "esphome_version", None) or None
    match = _SW_VERSION.match(device.sw_version or "")
    if match and device.manufacturer and device.model:
        return f"{device.manufacturer}.{device.model}", match["version"], match["esphome"]
    return None, None, device.sw_version or None


def _update(hass: HomeAssistant, device_id: str, version: str | None) -> dict | None:
    """The speaker's firmware update entity. The ESPHome dashboard's (off by default, installed version = ESPHome's) is
    not it: the device's own reports the project version as installed, so that one is preferred."""
    found: list[tuple[er.RegistryEntry, State]] = []
    for ent in er.async_entries_for_device(er.async_get(hass), device_id):
        if ent.domain != "update" or ent.platform != "esphome" or ent.disabled:
            continue
        state = hass.states.get(ent.entity_id)
        if state is not None:
            found.append((ent, state))
    if not found:
        return None
    ent, state = next(((e, s) for e, s in found if version and s.attributes.get("installed_version") == version),
                      found[0])
    return {
        "entity_id": ent.entity_id,
        "state": state.state,
        "available": state.state == "on",
        "installing": bool(state.attributes.get("in_progress")),
        "installed": state.attributes.get("installed_version"),
        "latest": state.attributes.get("latest_version"),
        "release_url": state.attributes.get("release_url"),
    }


def _speaker(hass: HomeAssistant, entity_id: str) -> dict:
    ent = er.async_get(hass).async_get(entity_id)
    if ent is None or ent.domain != "assist_satellite" or not ent.device_id:
        return {"status": "not_a_speaker"}
    device = dr.async_get(hass).async_get(ent.device_id)
    if device is None:
        return {"status": "not_a_speaker"}
    project, version, esphome = _firmware(hass, device)
    state = hass.states.get(entity_id)
    # The Logos firmware: its project, or (0.5.0 and older, which report none) its timers action while connected.
    logos = project == FIRMWARE_PROJECT or (project is None and ring.device_action(hass, device.id, DEVICE_ACTION) is not None)
    return {
        "status": "unavailable" if state is None or state.state == STATE_UNAVAILABLE else "ok",
        "logos_firmware": logos,
        "project": project,
        "version": version,
        "esphome": esphome,
        "update": _update(hass, device.id, version),
    }


async def speaker_versions(hass: HomeAssistant, data) -> dict:
    """``logos.speaker_versions``: the integration's version, and each speaker's firmware and update."""
    integration = await async_get_integration(hass, DOMAIN)
    return {"integration": str(integration.version),
            "speakers": {entity_id: _speaker(hass, entity_id) for entity_id in data["entity_id"]}}

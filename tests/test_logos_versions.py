"""What each speaker runs (0.6.0): the service logos.speaker_versions. A real Home Assistant; the speakers are stubs."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.logos.const import DOMAIN, FIRMWARE_PROJECT, SYNC_PATH

LOGOS = "http://logos.test:8091"
MANIFEST = Path(__file__).parent.parent / "custom_components" / "logos" / "manifest.json"


def _speaker(hass: HomeAssistant, node: str, uid: str, *, project=None, version=None, update=None, offline=False,
             registry_only=None):
    """An ESPHome voice satellite. ``project``/``version``: what the connected device reports; ``registry_only``:
    (manufacturer, model, sw_version) when the device is not connected; ``update``: (state, attributes) of its update
    entity."""
    info = SimpleNamespace(name=node, project_name=project or "", project_version=version or "", esphome_version="2026.11.0")
    esp = MockConfigEntry(domain="esphome", data={"device_name": node}, unique_id=uid)
    esp.add_to_hass(hass)
    esp.runtime_data = None if registry_only else SimpleNamespace(device_info=info)
    kwargs = {}
    if registry_only:
        kwargs = {"manufacturer": registry_only[0], "model": registry_only[1], "sw_version": registry_only[2]}
    device = dr.async_get(hass).async_get_or_create(config_entry_id=esp.entry_id, identifiers={("esphome", uid)}, **kwargs)
    reg = er.async_get(hass)
    sat = reg.async_get_or_create("assist_satellite", "esphome", f"{uid}-sat", device_id=device.id, config_entry=esp)
    hass.states.async_set(sat.entity_id, "unavailable" if offline else "idle")
    upd = None
    if update:
        upd = reg.async_get_or_create("update", "esphome", f"{uid}-update", device_id=device.id, config_entry=esp)
        hass.states.async_set(upd.entity_id, update[0], update[1])
    return sat.entity_id, (upd.entity_id if upd else None), device.id


async def _setup(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"url": LOGOS, "token": "t0ken"})
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock(return_value=True)):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _ask(hass: HomeAssistant, *entities: str) -> dict:
    return await hass.services.async_call(DOMAIN, "speaker_versions", {"entity_id": list(entities)}, blocking=True,
                                          return_response=True)


async def test_a_logos_speaker_with_an_update_on_offer(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    sat, upd, _ = _speaker(hass, "home-assistant-voice-0a1b2c", "aa", project=FIRMWARE_PROJECT, version="0.6.0",
                           update=("on", {"installed_version": "0.6.0", "latest_version": "0.7.0",
                                          "release_url": "https://example.test/r", "in_progress": False}))
    await _setup(hass)
    out = await _ask(hass, sat)
    assert out["integration"] == json.loads(MANIFEST.read_text())["version"]
    assert out["speakers"][sat] == {
        "status": "ok", "logos_firmware": True, "project": FIRMWARE_PROJECT, "version": "0.6.0", "esphome": "2026.11.0",
        "update": {"entity_id": upd, "state": "on", "available": True, "installing": False, "installed": "0.6.0",
                   "latest": "0.7.0", "release_url": "https://example.test/r"}}
    assert hass.services.supports_response(DOMAIN, "speaker_versions") == SupportsResponse.OPTIONAL


async def test_up_to_date_and_installing(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    sat, _, _ = _speaker(hass, "home-assistant-voice-0a1b2c", "aa", project=FIRMWARE_PROJECT, version="0.6.0",
                         update=("off", {"installed_version": "0.6.0", "latest_version": "0.6.0"}))
    other, _, _ = _speaker(hass, "home-assistant-voice-ddeeff", "bb", project=FIRMWARE_PROJECT, version="0.6.0",
                           update=("on", {"installed_version": "0.6.0", "latest_version": "0.7.0", "in_progress": True}))
    await _setup(hass)
    out = (await _ask(hass, sat, other))["speakers"]
    assert out[sat]["update"]["available"] is False and out[sat]["update"]["installing"] is False
    assert out[other]["update"]["installing"] is True


async def test_the_official_firmware_is_not_the_logos_firmware(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    sat, upd, _ = _speaker(hass, "home-assistant-voice-ddeeff", "bb", project="Nabu Casa.Home Assistant Voice PE",
                           version="26.11.0", update=("off", {"installed_version": "26.11.0", "latest_version": "26.11.0"}))
    await _setup(hass)
    got = (await _ask(hass, sat))["speakers"][sat]
    assert got["logos_firmware"] is False and got["project"] == "Nabu Casa.Home Assistant Voice PE"
    assert got["version"] == "26.11.0" and got["update"]["entity_id"] == upd


async def test_a_logos_firmware_before_0_6_0_has_no_version(hass: HomeAssistant, aioclient_mock) -> None:
    """0.5.0 and older report no project and have no update entity, but they have the logos_timers action."""
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    node = "home-assistant-voice-0a1b2c"
    sat, _, _ = _speaker(hass, node, "aa")
    plain, _, _ = _speaker(hass, "home-assistant-voice-ddeeff", "bb")      # no project, no action: not Logos's
    called: list[ServiceCall] = []

    async def action(call: ServiceCall) -> None:
        called.append(call)
    hass.services.async_register("esphome", f"{node.replace('-', '_')}_logos_timers", action)
    await _setup(hass)
    out = (await _ask(hass, sat, plain))["speakers"]
    assert out[sat] == {"status": "ok", "logos_firmware": True, "project": None, "version": None,
                        "esphome": "2026.11.0", "update": None}
    assert out[plain]["logos_firmware"] is False and not called          # asking never calls the firmware


async def test_an_offline_speaker_is_answered_from_the_device_registry(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    sat, _, _ = _speaker(hass, "home-assistant-voice-0a1b2c", "aa", offline=True,
                         registry_only=("Logos", "Voice PE", "0.6.0 (ESPHome 2026.11.0)"))
    await _setup(hass)
    got = (await _ask(hass, sat))["speakers"][sat]
    assert got["status"] == "unavailable" and got["logos_firmware"] is True and got["version"] == "0.6.0"
    assert got["project"] == FIRMWARE_PROJECT and got["esphome"] == "2026.11.0"


async def test_the_dashboard_update_entity_is_not_taken_for_the_speakers(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    sat, upd, device_id = _speaker(hass, "home-assistant-voice-0a1b2c", "aa", project=FIRMWARE_PROJECT, version="0.6.0",
                                   update=("on", {"installed_version": "0.6.0", "latest_version": "0.7.0"}))
    reg = er.async_get(hass)
    esp = hass.config_entries.async_entries("esphome")[0]
    dash = reg.async_get_or_create("update", "esphome", "aabbcc", device_id=device_id, config_entry=esp,
                                   suggested_object_id="dashboard")
    hass.states.async_set(dash.entity_id, "on", {"installed_version": "2026.11.0", "latest_version": "2026.12.0"})
    await _setup(hass)
    assert (await _ask(hass, sat))["speakers"][sat]["update"]["entity_id"] == upd


async def test_not_a_speaker_and_unknown(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    hass.states.async_set("light.lamp", "on")
    await _setup(hass)
    out = (await _ask(hass, "light.lamp", "assist_satellite.nowhere"))["speakers"]
    assert out == {"light.lamp": {"status": "not_a_speaker"}, "assist_satellite.nowhere": {"status": "not_a_speaker"}}


async def test_the_service_is_described_and_removed_on_unload(hass: HomeAssistant, aioclient_mock, caplog) -> None:
    from homeassistant.helpers.service import async_get_all_descriptions

    from custom_components.logos.versions import VERSIONS_SCHEMA
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    await _setup(hass)
    described = (await async_get_all_descriptions(hass))[DOMAIN]["speaker_versions"]
    assert "Failed to load services.yaml" not in caplog.text
    assert set(described["fields"]) == {str(key) for key in VERSIONS_SCHEMA.schema}
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "speaker_versions")


def test_the_firmware_project_name_matches_the_yaml() -> None:
    yaml = (Path(__file__).parent.parent / "firmware" / "logos-voice-pe.yaml").read_text()
    assert f"name: {FIRMWARE_PROJECT}\n" in yaml and "version: ${logos_version}" in yaml


@pytest.fixture(autouse=True)
def _no_conversation_dependency():
    with patch("homeassistant.loader.Integration.dependencies", new_callable=lambda: property(lambda self: [])):
        yield

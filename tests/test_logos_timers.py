"""Logos timers on the speakers (0.3.0): the service logos.speaker_timers, the Stop event's ring_ended, and the sync
when a speaker comes back. A real Home Assistant; the speakers' firmware actions and Logos are stubs."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.logos.const import BUTTON_PATH, DOMAIN, SYNC_PATH

LOGOS = "http://logos.test:8091"
NODE = "home-assistant-voice-0a1b2c"


def _speaker(hass: HomeAssistant, node: str, uid: str):
    """An ESPHome voice satellite (its config entry, device and assist_satellite entity) and its Stop event entity."""
    esp = MockConfigEntry(domain="esphome", data={"device_name": node}, unique_id=uid)
    esp.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=esp.entry_id, identifiers={("esphome", uid)})
    reg = er.async_get(hass)
    sat = reg.async_get_or_create("assist_satellite", "esphome", f"{uid}-sat", device_id=device.id, config_entry=esp)
    ev = reg.async_get_or_create("event", "esphome", f"{uid}-stop", device_id=device.id, config_entry=esp)
    hass.states.async_set(sat.entity_id, "idle")
    return sat.entity_id, ev.entity_id


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"url": LOGOS, "token": "t0ken"})
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock(return_value=True)):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_speaker_timers_reaches_each_speakers_firmware(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    hall, _ = _speaker(hass, "home-assistant-voice-ddeeff", "bb")       # the official firmware: no action
    gone, _ = _speaker(hass, "home-assistant-voice-112233", "cc")
    hass.states.async_set(gone, "unavailable")
    hass.states.async_set("light.lamp", "on")
    calls: list[dict] = []

    async def action(call: ServiceCall) -> None:
        calls.append(dict(call.data))
    hass.services.async_register("esphome", f"{NODE.replace('-', '_')}_logos_timers", action)
    await _setup(hass)

    out = await hass.services.async_call(DOMAIN, "speaker_timers", {
        "entity_id": [kitchen, hall, gone, "light.lamp"], "seconds": 600, "left": 412, "name": "pasta",
        "ringing": False}, blocking=True, return_response=True)
    assert out == {"speakers": {kitchen: "ok", hall: "no_firmware", gone: "unavailable", "light.lamp": "not_a_speaker"}}
    assert calls == [{"total_seconds": 600, "seconds_left": 412, "timer_name": "pasta", "ringing": False}]

    # None running, ringing: left is 0; no response asked for is fine too.
    await hass.services.async_call(DOMAIN, "speaker_timers", {"entity_id": kitchen, "ringing": True}, blocking=True)
    assert calls[-1] == {"total_seconds": 0, "seconds_left": 0, "timer_name": "", "ringing": True}
    assert hass.services.supports_response(DOMAIN, "speaker_timers") == SupportsResponse.OPTIONAL


async def test_a_ring_ended_on_the_speaker_is_told_to_logos(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    aioclient_mock.post(f"{LOGOS}{BUTTON_PATH}", json={"action": "none"})
    _, stop = _speaker(hass, NODE, "aa")
    hass.states.async_set(stop, "unknown", {"event_type": None})
    await _setup(hass)
    hass.states.async_set(stop, dt_util.utcnow().isoformat(), {"event_type": "ring_ended"})
    await hass.async_block_till_done()
    sent = [c for c in aioclient_mock.mock_calls if str(c[1]).endswith(BUTTON_PATH)]
    assert len(sent) == 1 and sent[0][2]["event"] == "ring_ended" and sent[0][2]["device_id"]
    assert sent[0][3]["Authorization"] == "Bearer t0ken"


async def test_logos_is_told_when_a_speaker_comes_back(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    hall, _ = _speaker(hass, "home-assistant-voice-ddeeff", "bb")
    await _setup(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))   # Home Assistant is running: one sync
    await hass.async_block_till_done()
    syncs = lambda: [c for c in aioclient_mock.mock_calls if str(c[1]).endswith(SYNC_PATH)]  # noqa: E731
    assert len(syncs()) == 1 and syncs()[0][2] == {"event": "connected"}

    for ent in (kitchen, hall):                                   # both restart: one sync, a moment later
        hass.states.async_set(ent, "unavailable")
    for ent in (kitchen, hall):
        hass.states.async_set(ent, "idle")
    await hass.async_block_till_done()
    assert len(syncs()) == 1
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert len(syncs()) == 2
    hass.states.async_set(kitchen, "listening")                   # an ordinary change: nothing
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    assert len(syncs()) == 2


async def test_an_older_logos_without_sync_is_fine(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", status=404)
    await _setup(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "speaker_timers")


async def test_unloading_removes_the_service(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    entry = await _setup(hass)
    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "speaker_timers")


async def test_the_service_is_described_for_home_assistant(hass: HomeAssistant, aioclient_mock, caplog) -> None:
    """services.yaml: without it Home Assistant logs "Failed to load services.yaml for integration: logos" (4 Dec)."""
    from homeassistant.helpers.service import async_get_all_descriptions

    from custom_components.logos import TIMERS_SCHEMA
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    await _setup(hass)
    described = (await async_get_all_descriptions(hass))[DOMAIN]["speaker_timers"]
    assert "Failed to load services.yaml" not in caplog.text
    assert set(described["fields"]) == {str(key) for key in TIMERS_SCHEMA.schema}       # every field, and no other
    assert described["fields"]["entity_id"]["required"] is True
    assert described["response"] == {"optional": True}


@pytest.fixture(autouse=True)
def _no_conversation_dependency():
    """The integration depends on conversation; its own platform is not under test here."""
    with patch("homeassistant.loader.Integration.dependencies", new_callable=lambda: property(lambda self: [])):
        yield

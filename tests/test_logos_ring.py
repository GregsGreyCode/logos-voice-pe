"""The LED ring (0.5.0): the service logos.speaker_ring, the colour at the wake word, the converse response's `colour`,
`guest` and `ring` fields. A real Home Assistant; the speakers' firmware actions and Logos are stubs."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall

from custom_components.logos.const import DOMAIN, PATH, SYNC_PATH
from custom_components.logos.ring import LAST_WAKE_UP as DATA_LAST_WAKE_UP
from custom_components.logos.conversation import LogosAgent

from .test_logos_timers import LOGOS, NODE, _no_conversation_dependency, _setup, _speaker  # noqa: F401

NODE_B = "home-assistant-voice-ddeeff"


def _stub_actions(hass: HomeAssistant, node: str, names: tuple[str, ...] = ("logos_ring_colour", "logos_model",
                                                                            "logos_ring_cannot")) -> list:
    calls: list = []
    for name in names:
        async def action(call: ServiceCall, name=name) -> None:
            calls.append((name, dict(call.data)))
        hass.services.async_register("esphome", f"{node.replace('-', '_')}_{name}", action)
    return calls


async def test_speaker_ring_service_tells_each_speaker(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    hall, _ = _speaker(hass, NODE_B, "bb")                       # the official firmware: no actions
    old, _ = _speaker(hass, "home-assistant-voice-445566", "dd")  # a colour action only (an older Logos build)
    gone, _ = _speaker(hass, "home-assistant-voice-112233", "cc")
    hass.states.async_set(gone, "unavailable")
    hass.states.async_set("light.lamp", "on")
    calls = _stub_actions(hass, NODE)
    old_calls = _stub_actions(hass, "home-assistant-voice-445566", ("logos_ring_colour",))
    await _setup(hass)

    out = await hass.services.async_call(DOMAIN, "speaker_ring", {
        "entity_id": [kitchen, hall, old, gone, "light.lamp"], "colour": [255, 128, 0], "model": False, "cannot": True},
        blocking=True, return_response=True)
    assert out == {"speakers": {kitchen: "ok", hall: "no_firmware", old: "no_firmware", gone: "unavailable",
                                "light.lamp": "not_a_speaker"}}
    assert calls == [("logos_ring_colour", {"red": 255, "green": 128, "blue": 0}),
                     ("logos_model", {"available": False}), ("logos_ring_cannot", {})]
    assert old_calls == [("logos_ring_colour", {"red": 255, "green": 128, "blue": 0})]   # what it has is still done

    calls.clear()
    await hass.services.async_call(DOMAIN, "speaker_ring", {"entity_id": kitchen, "model": True}, blocking=True)
    assert calls == [("logos_model", {"available": True})]


async def test_speaker_ring_rejects_a_bad_colour(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    await _setup(hass)
    for bad in ([1, 2], [256, 0, 0], "red"):
        with pytest.raises(Exception):
            await hass.services.async_call(DOMAIN, "speaker_ring", {"entity_id": kitchen, "colour": bad}, blocking=True)


async def test_the_wake_word_sets_the_colour_from_the_map(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    calls = _stub_actions(hass, NODE)
    await _setup(hass)
    # Logos pushes the map only (no speakers named): kept in memory.
    await hass.services.async_call(DOMAIN, "speaker_ring", {"colours": {"Finn": [10, 20, 30], "home": [0, 200, 0]}},
                                   blocking=True)

    hass.data[DATA_LAST_WAKE_UP] = {"hey_finn": time.monotonic()}
    hass.states.async_set(kitchen, "listening")
    await hass.async_block_till_done()
    assert calls == [("logos_ring_colour", {"red": 10, "green": 20, "blue": 30})]   # "hey_finn" is Finn's

    hass.states.async_set(kitchen, "idle")
    hass.states.async_set(kitchen, "listening")                  # the same agent again: the firmware is not written to
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.data[DATA_LAST_WAKE_UP] = {"hey_home": time.monotonic()}
    hass.states.async_set(kitchen, "idle")
    hass.states.async_set(kitchen, "listening")
    await hass.async_block_till_done()
    assert calls[-1] == ("logos_ring_colour", {"red": 0, "green": 200, "blue": 0})

    calls.clear()
    for phrase, when in (("hey_nobody", time.monotonic()), ("hey_finn", time.monotonic() - 60)):   # unknown; stale
        hass.data[DATA_LAST_WAKE_UP] = {phrase: when}
        hass.states.async_set(kitchen, "idle")
        hass.states.async_set(kitchen, "listening")
        await hass.async_block_till_done()
    assert calls == []

    # A new map replaces the old one.
    await hass.services.async_call(DOMAIN, "speaker_ring", {"colours": {"juno": [1, 2, 3]}}, blocking=True)
    hass.data[DATA_LAST_WAKE_UP] = {"hey_home": time.monotonic()}
    hass.states.async_set(kitchen, "idle")
    hass.states.async_set(kitchen, "listening")
    await hass.async_block_till_done()
    assert calls == []


def _agent(hass: HomeAssistant, entry, satellite: str):
    agent = LogosAgent(entry)
    agent.hass = hass
    user_input = SimpleNamespace(text="hello", language="en", device_id="", satellite_id=satellite, agent_id="logos")

    async def stream(_agent_id, deltas):
        async for delta in deltas:
            yield delta
    chat_log = MagicMock(conversation_id="c1")
    chat_log.async_add_delta_content_stream = stream
    return agent, user_input, chat_log


async def test_the_response_sets_the_colour_and_a_guest_is_white_until_idle(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    calls = _stub_actions(hass, NODE)
    entry = await _setup(hass)
    agent, user_input, chat_log = _agent(hass, entry, kitchen)

    aioclient_mock.post(f"{LOGOS}{PATH}", json={"speech": "Hi.", "colour": [9, 8, 7]})
    result = await agent._async_handle_message(user_input, chat_log)
    assert result.response.speech["plain"]["speech"] == "Hi."
    assert calls == [("logos_ring_colour", {"red": 9, "green": 8, "blue": 7})]

    calls.clear()                                                 # a guest: the reply is white, the colour is kept
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{LOGOS}{PATH}", json={"speech": "Hi.", "colour": [9, 8, 7], "guest": True})
    await agent._async_handle_message(user_input, chat_log)
    assert calls == [("logos_ring_colour", {"red": 255, "green": 255, "blue": 255})]
    hass.states.async_set(kitchen, "responding")
    hass.states.async_set(kitchen, "idle")                        # ...and comes back when the speaker is idle
    await hass.async_block_till_done()
    assert calls[-1] == ("logos_ring_colour", {"red": 9, "green": 8, "blue": 7})
    assert len(calls) == 2


async def test_a_streamed_response_is_coloured_from_its_first_line(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    calls = _stub_actions(hass, NODE)
    entry = await _setup(hass)
    agent, user_input, chat_log = _agent(hass, entry, kitchen)
    lines = [{"type": "speech", "speech": "One moment.", "colour": [1, 2, 3], "guest": True},
             {"type": "end", "speech": "Done.", "conversation_id": "c1", "continue": False}]
    aioclient_mock.post(f"{LOGOS}{PATH}", text="\n".join(json.dumps(x) for x in lines) + "\n",
                        headers={"Content-Type": "application/x-ndjson"})
    result = await agent._async_handle_message(user_input, chat_log)
    assert result.response.speech["plain"]["speech"] == "Done."
    assert calls == [("logos_ring_colour", {"red": 255, "green": 255, "blue": 255})]


async def test_cannot_flashes_and_says_nothing(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    calls = _stub_actions(hass, NODE)
    entry = await _setup(hass)
    agent, user_input, chat_log = _agent(hass, entry, kitchen)
    aioclient_mock.post(f"{LOGOS}{PATH}", json={"speech": "I cannot.", "continue": True, "ring": "cannot"})
    result = await agent._async_handle_message(user_input, chat_log)
    assert calls == [("logos_ring_cannot", {})]
    assert result.response.speech["plain"]["speech"] == ""       # an empty answer: the pipeline skips the speech
    assert result.continue_conversation is False                  # and the microphone is not reopened
    assert chat_log.async_add_assistant_content_without_tools.call_args[0][0].content == ""


async def test_no_ring_fields_no_ring_calls(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    kitchen, _ = _speaker(hass, NODE, "aa")
    calls = _stub_actions(hass, NODE)
    entry = await _setup(hass)
    agent, user_input, chat_log = _agent(hass, entry, kitchen)
    aioclient_mock.post(f"{LOGOS}{PATH}", json={"speech": "Hi.", "colour": "red"})     # not a colour: ignored
    await agent._async_handle_message(user_input, chat_log)
    assert calls == []


async def test_the_ring_service_is_described_for_home_assistant(hass: HomeAssistant, aioclient_mock, caplog) -> None:
    from homeassistant.helpers.service import async_get_all_descriptions

    from custom_components.logos.ring import RING_SCHEMA
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    await _setup(hass)
    described = (await async_get_all_descriptions(hass))[DOMAIN]["speaker_ring"]
    assert "Failed to load services.yaml" not in caplog.text
    assert set(described["fields"]) == {str(key) for key in RING_SCHEMA.schema}
    assert described["response"] == {"optional": True}

"""Logos as a conversation agent: the words go to Logos, its answer is spoken.

Streaming (0.4.0): the agent says it streams (``_attr_supports_streaming``) and asks Logos for the answer as it comes
(``"stream": true``). When Logos streams (``LOGOS_VOICE_STREAM=1`` there) it answers with one line of JSON per piece
(application/x-ndjson): ``{"type": "speech", "speech", "filler"?}`` pieces, then ``{"type": "end", "speech",
"conversation_id", "continue"}``. Each piece goes into the chat log as a delta, so Home Assistant streams it to the
text to speech (it must support streaming: Logos's voices with ``TTS_STREAMING=1``) and the speaker starts talking
("One moment.", or the first sentence) while the rest is still being written. An older Logos, or one with streaming
off, answers with one JSON object as before, and that is handled the same as ever.

Home Assistant starts streaming to the text to speech only once more than 60 characters have come
(assist_pipeline STREAM_RESPONSE_CHARS): the first piece is padded with spaces past that, so a short "One moment."
is heard at once. The spaces are not heard.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Literal

import aiohttp

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import ring
from .const import CONF_TOKEN, CONF_URL, DOMAIN, PATH, TIMEOUT_S

_LOGGER = logging.getLogger(__name__)

UNREACHABLE = "I can't reach Logos right now. Try again in a minute."
STREAM_START_CHARS = 61     # one more than assist_pipeline.pipeline.STREAM_RESPONSE_CHARS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([LogosAgent(entry)])


class LogosAgent(conversation.ConversationEntity, conversation.AbstractConversationAgent):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Logos",
                                            manufacturer="Logos", entry_type=DeviceEntryType.SERVICE)

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    async def async_will_remove_from_hass(self) -> None:
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    async def _async_handle_message(self, user_input: conversation.ConversationInput,
                                    chat_log: conversation.ChatLog) -> conversation.ConversationResult:
        url = self.entry.data[CONF_URL]
        body = {"text": user_input.text, "language": user_input.language,
                "device_id": user_input.device_id or "", "satellite_id": user_input.satellite_id or "",
                "conversation_id": chat_log.conversation_id, "stream": True}
        speech, keep_listening, streamed = UNREACHABLE, False, False
        look: dict[str, Any] = {}       # what Logos says about the ring for this request (colour, guest, cannot)
        speaker = user_input.satellite_id or (ring.satellite(self.hass, user_input.device_id)
                                              if user_input.device_id else None)
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(f"{url}{PATH}", json=body,
                                    headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"},
                                    timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as resp:
                if resp.status != 200:
                    _LOGGER.warning("Logos answered %s", resp.status)
                elif resp.content_type == "application/x-ndjson":
                    end: dict[str, Any] = {}
                    first_said = {"none": True}      # nothing spoken from the stream yet

                    async def deltas() -> AsyncGenerator[dict]:
                        yield {"role": "assistant"}
                        first = True
                        async for raw in resp.content:
                            try:
                                line = json.loads(raw)
                            except ValueError:
                                continue
                            if isinstance(line, dict):
                                await self._look(speaker, look, line)
                            if line.get("type") == "speech" and line.get("speech"):
                                words = str(line["speech"]) + " "
                                if first:
                                    words = words.ljust(STREAM_START_CHARS)
                                    first = False
                                first_said["none"] = False
                                yield {"content": words}
                            elif line.get("type") == "end":
                                end.update(line)

                    async for _content in chat_log.async_add_delta_content_stream(user_input.agent_id, deltas()):
                        pass
                    streamed = True
                    # A stream that ended properly is an answer too, even an empty one; one cut off before its end
                    # line with nothing said is a failure.
                    if end or not first_said["none"]:
                        speech = str(end.get("speech") or "")
                    keep_listening = bool(end.get("continue"))
                else:
                    out = await resp.json()
                    await self._look(speaker, look, out if isinstance(out, dict) else {})
                    # Logos answered: its words, or none on purpose ("never mind", music paused, words that were not
                    # for it). Silence is an answer, not a failure: only no answer at all says "can't reach Logos".
                    speech = str(out.get("speech") or "")
                    keep_listening = bool(out.get("continue"))
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Logos unreachable: %s", err)

        if look.get("cannot"):
            # "I cannot do it": a red flash on the speaker and nothing said. An empty answer is not an error for the
            # pipeline (it skips the speech and ends the run), so the speaker stays quiet and the microphone shut.
            speech, keep_listening = "", False
            if speaker:
                await ring.flash_cannot(self.hass, speaker)
        if not streamed:
            chat_log.async_add_assistant_content_without_tools(
                conversation.AssistantContent(agent_id=user_input.agent_id, content=speech))
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(speech)
        return conversation.ConversationResult(response=response, conversation_id=chat_log.conversation_id,
                                               continue_conversation=keep_listening)

    async def _look(self, speaker: str | None, look: dict[str, Any], data: dict[str, Any]) -> None:
        """The ring fields of a converse response (or one line of a streamed one): ``ring`` "cannot", ``colour``
        [r, g, b], ``guest`` true. Set as soon as seen, so the reply is already in the right colour."""
        if data.get("ring") == "cannot":
            look["cannot"] = True
        if speaker and ("colour" in data or "guest" in data):
            await ring.apply_response(self.hass, speaker, look, data)

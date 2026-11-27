"""Logos as a conversation agent: the words go to Logos, its answer is spoken."""
from __future__ import annotations

import logging
from typing import Literal

import aiohttp

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_TOKEN, CONF_URL, DOMAIN, PATH, TIMEOUT_S

_LOGGER = logging.getLogger(__name__)

UNREACHABLE = "I can't reach Logos right now. Try again in a minute."


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([LogosAgent(entry)])


class LogosAgent(conversation.ConversationEntity, conversation.AbstractConversationAgent):
    _attr_has_entity_name = True
    _attr_name = None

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
                "conversation_id": chat_log.conversation_id}
        speech, keep_listening = UNREACHABLE, False
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(f"{url}{PATH}", json=body,
                                    headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"},
                                    timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as resp:
                if resp.status == 200:
                    out = await resp.json()
                    speech = out.get("speech") or speech
                    keep_listening = bool(out.get("continue"))
                else:
                    _LOGGER.warning("Logos answered %s", resp.status)
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Logos unreachable: %s", err)

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=speech))
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(speech)
        return conversation.ConversationResult(response=response, conversation_id=chat_log.conversation_id,
                                               continue_conversation=keep_listening)

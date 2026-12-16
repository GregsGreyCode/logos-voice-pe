"""Logos's speech to text as an entity of this integration, so that Logos can end the listening itself (0.5.0).

Home Assistant decides when the person has finished speaking (silence; a second of speech starts the count again;
15 s at most), and a TV in the room keeps it listening. Its own Wyoming speech to text reads nothing from the
server until all the audio has been sent, so the server cannot say "that was the whole request". This entity talks
to the same server (``logos-stt``, Wyoming) and, with "Let Logos end the listening" switched on, reads while it
sends:

1. It tells the server it does (the event ``logos-stream``, sent before the audio).
2. At a pause the server sends the words so far (``logos-heard``: ``{"text", "samples"}``).
3. The entity asks Logos whether they are a whole request Logos does itself (``POST /api/v2/voice/complete``, the
   speaker's token; the answer is ``{"complete": true|false}``, and asking does nothing).
4. Yes: it stops taking audio, tells the server which words it means (``logos-end``: ``{"why": "complete",
   "samples"}``), ends the audio and returns the words. The pipeline goes on to the conversation agent, and its
   "speech to text ended" event stops the speaker's microphone.
5. ``logos-stop`` from the server (Logos's own listening limit, ``STT_LISTEN_MAX_S`` there) ends it the same way.
6. (0.6.0, the speaker test ``tv_end`` in Logos, off by default.) With a TV on, the server may also say that since a
   pause everything stayed clearly quieter than the request for 2 s (``logos-tail``: ``{"samples", "quiet"}``). The
   entity then asks the same route again with the words it was sent for that pause, how long it stayed quiet and which
   speaker is listening (``{"text", "tail", "device"}``); Logos reads the TV (it never changes it) and says yes or no.
   Yes ends the turn as in 4 (``logos-end`` with ``"why": "tv_quiet"``). The entity only ever asks: a server or a Logos
   without this never sends the event, and one that does not know the route's new fields answers as before (no).

Anything else, and everything when the switch is off, is Home Assistant's own Wyoming client over again: all the
audio is sent until Home Assistant's silence detection ends it, then the words are read. A server that does not
know ``logos-stream`` ignores it and sends nothing early; a Logos without the route answers 404, which is a no.

The Wyoming wire format is written out here (a line of JSON, then the event's data and payload), so this needs
no package and does not depend on the version of ``wyoming`` Home Assistant ships.

Never logged: the words.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterable
from typing import Any
from urllib.parse import urlparse

import aiohttp

from homeassistant.components import stt
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (COMPLETE_PATH, COMPLETE_TIMEOUT_S, CONF_END, CONF_STT, CONF_STT_HOST, CONF_STT_PORT, CONF_TOKEN,
                    CONF_URL, DOMAIN, STT_CONNECT_TIMEOUT_S, STT_PORT, STT_TRANSCRIPT_TIMEOUT_S)

_LOGGER = logging.getLogger(__name__)

RATE, WIDTH, CHANNELS = 16000, 2, 1
FORMAT = {"rate": RATE, "width": WIDTH, "channels": CHANNELS}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    if entry.options.get(CONF_STT):
        async_add_entities([LogosSpeechToText(entry)])


# ── Wyoming, as it goes over the wire ────────────────────────────────────────────────────────

async def write_event(writer: asyncio.StreamWriter, kind: str, data: dict[str, Any] | None = None,
                      payload: bytes | None = None) -> None:
    head: dict[str, Any] = {"type": kind, "version": "1.5.4"}
    body = json.dumps(data, ensure_ascii=False).encode() if data else b""
    if body:
        head["data_length"] = len(body)
    if payload:
        head["payload_length"] = len(payload)
    writer.write(json.dumps(head).encode() + b"\n" + body + (payload or b""))
    await writer.drain()


async def read_event(reader: asyncio.StreamReader) -> tuple[str, dict[str, Any]] | None:
    """The next event as (type, data); None when the server has gone or sent something that is not Wyoming."""
    try:
        line = await reader.readline()
        if not line:
            return None
        head = json.loads(line)
        data = dict(head.get("data") or {})
        if head.get("data_length"):
            data.update(json.loads(await reader.readexactly(int(head["data_length"]))))
        if head.get("payload_length"):
            await reader.readexactly(int(head["payload_length"]))
        return str(head["type"]), data
    except (asyncio.IncompleteReadError, ValueError, TypeError, KeyError, OSError):
        return None


class LogosSpeechToText(stt.SpeechToTextEntity):
    _attr_has_entity_name = True
    _attr_name = "Speech to text"

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self._attr_unique_id = f"{entry.entry_id}-stt"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Logos",
                                            manufacturer="Logos", entry_type=DeviceEntryType.SERVICE)

    @property
    def supported_languages(self) -> list[str]:
        return ["en", "fr"]             # the model hears which of the two is spoken, whatever the pipeline says

    @property
    def supported_formats(self) -> list[stt.AudioFormats]:
        return [stt.AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        return [stt.AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        return [stt.AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        return [stt.AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[stt.AudioChannels]:
        return [stt.AudioChannels.CHANNEL_MONO]

    def _address(self) -> tuple[str, int]:
        host = str(self.entry.options.get(CONF_STT_HOST) or "").strip() or (urlparse(self.entry.data[CONF_URL]).hostname or "")
        return host, int(self.entry.options.get(CONF_STT_PORT) or STT_PORT)

    def _device(self) -> str:
        """The speaker that is listening now: the one Assist satellite in the state ``listening`` (Home Assistant's
        speech to text is given no device, only its audio). Empty when none or several are: Logos then uses the only
        speaker the house has, or says no."""
        listening = [s.entity_id for s in self.hass.states.async_all("assist_satellite") if s.state == "listening"]
        if len(listening) != 1:
            return ""
        found = er.async_get(self.hass).async_get(listening[0])
        return (found.device_id or "") if found else ""

    async def _whole(self, text: str, tail: float | None = None) -> bool:
        """Logos's yes or no: are these words a whole request it does itself? Anything but a clear yes is a no.
        ``tail`` (0.6.0): the server's figure for how long what followed the request stayed clearly quieter; then the
        question is whether the TV's talk may end the listening (the speaker test ``tv_end`` in Logos)."""
        body: dict[str, Any] = {"text": text}
        if tail is not None:
            body.update(tail=tail, device=self._device())
        try:
            session = async_get_clientsession(self.hass)
            async with session.post(f"{self.entry.data[CONF_URL]}{COMPLETE_PATH}", json=body,
                                    headers={"Authorization": f"Bearer {self.entry.data[CONF_TOKEN]}"},
                                    timeout=aiohttp.ClientTimeout(total=COMPLETE_TIMEOUT_S)) as resp:
                if resp.status != 200:
                    return False
                out = await resp.json()
                return isinstance(out, dict) and out.get("complete") is True
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return False

    async def _read(self, reader: asyncio.StreamReader, turn: dict[str, Any] | None) -> str | None:
        """Read until the words come; None when the server went away first. With ``turn`` (reading while the audio
        is still being sent): the words so far are asked about, and ``turn["end"]`` is set when the turn should
        end: ``("complete", samples)``, ``("tv_quiet", samples)`` or ``("limit", 0)``."""
        said: dict[int, str] = {}                           # the words each pause was asked about, for logos-tail
        while True:
            event = await read_event(reader)
            if event is None:
                return None
            kind, data = event
            if kind == "transcript":
                return str(data.get("text") or "")
            if turn is None or turn["end"] is not None or turn["sent"]:
                continue                                    # nothing more to decide: only the words are waited for
            if kind == "logos-stop":
                turn["end"] = ("limit", 0)
            elif kind == "logos-heard" and data.get("text") and isinstance(data.get("samples"), int):
                said[data["samples"]] = str(data["text"])
                if await self._whole(str(data["text"])) and not turn["sent"]:
                    turn["end"] = ("complete", data["samples"])
            elif (kind == "logos-tail" and data.get("samples") in said
                  and isinstance(data.get("quiet"), (int, float)) and not isinstance(data.get("quiet"), bool)):
                if await self._whole(said[data["samples"]], float(data["quiet"])) and not turn["sent"]:
                    turn["end"] = ("tv_quiet", data["samples"])

    async def async_process_audio_stream(self, metadata: stt.SpeechMetadata,
                                         stream: AsyncIterable[bytes]) -> stt.SpeechResult:
        host, port = self._address()
        early = bool(self.entry.options.get(CONF_END))
        failed = stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        writer = reading = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), STT_CONNECT_TIMEOUT_S)
            await write_event(writer, "transcribe", {"language": metadata.language})
            # ``sent``: all the audio has gone (Home Assistant ended it, or the turn was ended here).
            turn: dict[str, Any] | None = {"end": None, "sent": False} if early else None
            if turn is not None:
                await write_event(writer, "logos-stream", {"version": 1, "tail": True})
                reading = asyncio.ensure_future(self._read(reader, turn))
            await write_event(writer, "audio-start", FORMAT)
            async for chunk in stream:
                await write_event(writer, "audio-chunk", FORMAT, chunk)
                if turn is not None and turn["end"] is not None:
                    break                                   # Logos ended the turn: no more audio is taken
            if turn is not None:
                turn["sent"] = True
                if turn["end"] is not None:
                    why, samples = turn["end"]
                    _LOGGER.debug("Logos ended the listening (%s)", why)
                    if why in ("complete", "tv_quiet"):
                        await write_event(writer, "logos-end", {"why": why, "samples": samples})
            await write_event(writer, "audio-stop")
            if reading is None:
                reading = asyncio.ensure_future(self._read(reader, None))
            text = await asyncio.wait_for(reading, STT_TRANSCRIPT_TIMEOUT_S)
        except (OSError, TimeoutError) as err:
            _LOGGER.warning("Logos speech to text unreachable: %s", type(err).__name__)
            return failed
        finally:
            if reading is not None and not reading.done():
                reading.cancel()
            if writer is not None:
                writer.close()
        if text is None:
            _LOGGER.warning("Logos speech to text closed the connection before the words came")
            return failed
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)

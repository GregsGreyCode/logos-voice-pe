"""Logos's speech to text as an entity, and Logos ending the listening itself (0.5.0, custom_components/logos/stt.py).

A real Home Assistant. The speech to text server is a stand-in written with the ``wyoming`` package (so the wire
format the entity writes out by hand is checked against the real one), and Logos's yes or no is stubbed. The last
test runs Logos's own server code (gateway/stt.py) when a checkout of Logos is named in ``LOGOS_REPO``."""
from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import patch

import pytest
from homeassistant.components import stt
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.logos.const import COMPLETE_PATH, DOMAIN, SYNC_PATH
from custom_components.logos.stt import LogosSpeechToText

wyoming = pytest.importorskip("wyoming")
from wyoming.asr import Transcribe, Transcript  # noqa: E402
from wyoming.audio import AudioChunk, AudioStart, AudioStop  # noqa: E402
from wyoming.event import Event  # noqa: E402
from wyoming.server import AsyncEventHandler, AsyncTcpServer  # noqa: E402

LOGOS = "http://127.0.0.1:8091"
LIGHTS = "Turn off the kitchen lights."
CHUNK = b"\x01\x00" * 480            # 30 ms, as the speaker sends it
META = stt.SpeechMetadata(language="en", format=stt.AudioFormats.WAV, codec=stt.AudioCodecs.PCM,
                          bit_rate=stt.AudioBitRates.BITRATE_16, sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
                          channel=stt.AudioChannels.CHANNEL_MONO)


class Server:
    """A speech to text server that knows ``logos-stream``: after ``heard_after`` chunks it sends ``heard`` (the
    words so far), after ``stop_after`` chunks ``logos-stop``; ``old``: one that knows none of it."""

    def __init__(self, heard=(), heard_after=10, stop_after=0, old=False, final="all of it", tail_after=0):
        self.heard, self.heard_after, self.stop_after, self.old, self.final = list(heard), heard_after, stop_after, old, final
        self.tail_after, self.last = tail_after, 0         # tail_after (0.6.0): chunks after which logos-tail is sent
        self.events: list[tuple[str, dict]] = []      # what the client sent, without the audio
        self.chunks = self.samples = 0
        self.port = 0
        self._server: AsyncTcpServer | None = None

    async def __aenter__(self):
        outer = self

        class Handler(AsyncEventHandler):
            reads = False

            async def handle_event(self, event: Event) -> bool:
                if AudioChunk.is_type(event.type):
                    audio = AudioChunk.from_event(event).audio
                    assert audio and len(audio) % 2 == 0          # (a pipeline cuts the audio into 10 ms pieces)
                    outer.chunks += 1
                    outer.samples += len(audio) // 2
                    if self.reads and not outer.old:
                        if outer.heard and outer.chunks % outer.heard_after == 0:
                            text = outer.heard.pop(0)
                            outer.last = outer.samples
                            await self.write_event(Event("logos-heard", {"text": text, "samples": outer.samples}))
                        if outer.tail_after and outer.chunks == outer.tail_after and outer.last:
                            await self.write_event(Event("logos-tail", {"samples": outer.last, "quiet": 2.0}))
                        if outer.stop_after and outer.chunks == outer.stop_after:
                            await self.write_event(Event("logos-stop", {"why": "limit"}))
                    return True
                outer.events.append((event.type, dict(event.data or {})))
                if event.type == "logos-stream":
                    self.reads = True
                if AudioStart.is_type(event.type):
                    assert AudioStart.from_event(event).rate == 16000
                if Transcribe.is_type(event.type):
                    assert Transcribe.from_event(event).language == "en"
                if AudioStop.is_type(event.type):
                    ended = [d for t, d in outer.events if t == "logos-end"]
                    text = LIGHTS if ended and ended[0].get("why") in ("complete", "tv_quiet") else outer.final
                    await self.write_event(Transcript(text=text).event())
                    return False
                return True

        self._server = AsyncTcpServer("127.0.0.1", 0)
        await self._server.start(Handler)
        self.port = self._server._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        await self._server.stop()

    @property
    def kinds(self) -> list[str]:
        return [t for t, _ in self.events]


class Mic:
    """What the pipeline hands the entity: audio for as long as it is asked for (15 s at most, as Home Assistant)."""

    def __init__(self, chunks=500):
        self.left, self.given = chunks, 0

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        if self.left <= 0:
            raise StopAsyncIteration
        self.left -= 1
        self.given += 1
        await asyncio.sleep(0.001)
        return CHUNK


def entity_for(hass: HomeAssistant, port: int, end: bool, url: str = LOGOS) -> LogosSpeechToText:
    entry = MockConfigEntry(domain=DOMAIN, data={"url": url, "token": "t0ken"},
                            options={"stt": True, "stt_host": "", "stt_port": port, "end_turn": end})
    entity = LogosSpeechToText(entry)
    entity.hass = hass
    return entity


def asked(aioclient_mock) -> list:
    return [c for c in aioclient_mock.mock_calls if str(c[1]).endswith(COMPLETE_PATH)]


async def test_a_whole_request_ends_the_listening(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    mic = Mic()
    async with Server(heard=[LIGHTS]) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.result == stt.SpeechResultState.SUCCESS and result.text == LIGHTS
    assert mic.given < 40 and mic.left > 450                       # 15 s were on offer; about 0.3 s were taken
    assert server.kinds == ["transcribe", "logos-stream", "audio-start", "logos-end", "audio-stop"]
    assert dict(server.events)["logos-end"] == {"why": "complete", "samples": 4800}
    sent = asked(aioclient_mock)
    assert len(sent) == 1 and sent[0][2] == {"text": LIGHTS} and sent[0][3]["Authorization"] == "Bearer t0ken"


async def test_a_tv_that_keeps_it_open_is_ended_when_logos_says_so(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    """0.6.0, the speaker test ``tv_end``: the words were not a whole fixed request, then the audio stayed quiet."""
    async def reply(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"complete": isinstance(data, dict) and "tail" in data})
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", side_effect=reply)
    mic = Mic()
    async with Server(heard=["What does this word mean"], tail_after=60) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.result == stt.SpeechResultState.SUCCESS and result.text == LIGHTS          # the server's words
    assert mic.given < 90 and mic.left > 400                                                # the rest was never taken
    assert dict(server.events)["logos-stream"] == {"version": 1, "tail": True}
    ended = dict(server.events)["logos-end"]
    assert ended == {"why": "tv_quiet", "samples": 4800}
    bodies = [c[2] for c in asked(aioclient_mock)]
    assert bodies == [{"text": "What does this word mean"},
                      {"text": "What does this word mean", "tail": 2.0, "device": ""}]       # no satellite is listening


async def test_when_logos_says_no_to_the_tail_it_listens_on(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": False})
    mic = Mic(chunks=120)
    async with Server(heard=["Tell me a joke"], tail_after=60) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.text == "all of it" and mic.left == 0 and "logos-end" not in server.kinds
    assert len(asked(aioclient_mock)) == 2


async def test_a_tail_for_words_never_sent_is_not_asked_about(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    mic = Mic(chunks=120)
    async with Server(heard=[], tail_after=60) as server:
        server.last = 4800                                       # a pause the server never sent words for
        await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert asked(aioclient_mock) == [] and "logos-end" not in server.kinds


async def test_the_speaker_that_is_listening_is_named_to_logos(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    from homeassistant.helpers import device_registry as dr
    entry = MockConfigEntry(domain="test", data={})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("test", "1")})
    er.async_get(hass).async_get_or_create("assist_satellite", "test", "1", device_id=device.id, suggested_object_id="sat")
    other = er.async_get(hass).async_get_or_create("assist_satellite", "test", "2", suggested_object_id="other")
    entity = entity_for(hass, 1, end=True)
    assert entity._device() == ""                                # none listening
    hass.states.async_set("assist_satellite.sat", "listening")
    assert entity._device() == device.id
    hass.states.async_set(other.entity_id, "listening")
    assert entity._device() == ""                                # two: not guessed


async def test_an_unfinished_request_is_heard_to_the_end(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": False})
    mic = Mic(chunks=100)
    async with Server(heard=["Set a timer", "Set a timer for"]) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.text == "all of it" and mic.given == 100 and server.chunks == 100
    assert "logos-end" not in server.kinds and len(asked(aioclient_mock)) == 2


async def test_only_the_second_pause_is_a_whole_request(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    answers = iter([{"complete": False}, {"complete": True}])

    async def answer(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse
        return AiohttpClientMockResponse(method, url, json=next(answers))
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", side_effect=answer)
    mic = Mic()
    async with Server(heard=["Set a timer", "Set a timer for ten minutes."], heard_after=20) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.text == LIGHTS                                   # (the stand-in's words for an ended turn)
    assert 40 <= mic.given < 80 and dict(server.events)["logos-end"]["samples"] == 40 * 480


async def test_switched_off_it_is_home_assistants_own_client(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    mic = Mic(chunks=100)
    async with Server(heard=[LIGHTS]) as server:
        result = await entity_for(hass, server.port, end=False).async_process_audio_stream(META, mic)
    assert result.text == "all of it" and mic.given == 100
    assert server.kinds == ["transcribe", "audio-start", "audio-stop"]       # exactly what the Wyoming client sends
    assert asked(aioclient_mock) == []                                       # and Logos is never asked


async def test_a_server_that_does_not_know_the_event(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    mic = Mic(chunks=100)
    async with Server(heard=[LIGHTS], old=True) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.text == "all of it" and mic.given == 100 and asked(aioclient_mock) == []


@pytest.mark.parametrize("logos", ["old", "down", "odd", "refuses"])
async def test_a_logos_that_cannot_say_yes(hass: HomeAssistant, aioclient_mock, socket_enabled, logos) -> None:
    if logos == "old":
        aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", status=404)           # a Logos without the route
    elif logos == "down":
        aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", exc=TimeoutError())
    elif logos == "odd":
        aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": "yes"})     # only true is a yes
    else:
        aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", status=401)
    mic = Mic(chunks=100)
    async with Server(heard=[LIGHTS]) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.result == stt.SpeechResultState.SUCCESS and result.text == "all of it" and mic.given == 100
    assert "logos-end" not in server.kinds


async def test_logos_own_listening_limit(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    mic = Mic()
    async with Server(stop_after=50) as server:
        result = await entity_for(hass, server.port, end=True).async_process_audio_stream(META, mic)
    assert result.text == "all of it" and 50 <= mic.given < 90
    assert server.kinds == ["transcribe", "logos-stream", "audio-start", "audio-stop"]   # the server knows why


async def test_no_server_is_an_error_not_a_hang(hass: HomeAssistant, socket_enabled) -> None:
    async with Server() as server:
        port = server.port
    result = await entity_for(hass, port, end=True).async_process_audio_stream(META, Mic(chunks=5))
    assert result.result == stt.SpeechResultState.ERROR and result.text is None


async def test_the_address_is_the_logos_machine_unless_another_is_given(hass: HomeAssistant) -> None:
    assert entity_for(hass, 10300, False, url="http://logos.test:8091")._address() == ("logos.test", 10300)
    entry = MockConfigEntry(domain=DOMAIN, data={"url": LOGOS, "token": "t"},
                            options={"stt": True, "stt_host": " stt.test ", "stt_port": 10301})
    assert LogosSpeechToText(entry)._address() == ("stt.test", 10301)


# ── in Home Assistant: the options, the entity, and a pipeline run ───────────────────────────

async def _setup(hass: HomeAssistant, aioclient_mock, options=None) -> MockConfigEntry:
    aioclient_mock.post(f"{LOGOS}{SYNC_PATH}", json={"ok": True})
    from homeassistant.setup import async_setup_component
    assert await async_setup_component(hass, "homeassistant", {})          # conversation needs it set up first
    entry = MockConfigEntry(domain=DOMAIN, data={"url": LOGOS, "token": "t0ken"}, options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _stt_entities(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    return [e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id) if e.domain == "stt"]


async def test_no_entity_until_it_is_switched_on_in_configure(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    assert _stt_entities(hass, entry) == []                                  # an upgrade adds nothing by itself
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM and flow["step_id"] == "init"
    shown = {str(k): k.default() for k in flow["data_schema"].schema}
    assert shown == {"stt": False, "stt_host": "", "stt_port": 10300, "end_turn": False}     # everything off
    done = await hass.config_entries.options.async_configure(flow["flow_id"], {"stt": True, "stt_port": 10300,
                                                                               "end_turn": False})
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()                                       # saved: the entry is set up again
    assert entry.options == {"stt": True, "stt_host": "", "stt_port": 10300, "end_turn": False}
    ids = _stt_entities(hass, entry)
    assert ids == ["stt.logos_speech_to_text"] and hass.states.get(ids[0]) is not None
    assert stt.async_get_speech_to_text_entity(hass, ids[0]).supported_languages == ["en", "fr"]
    assert stt.async_get_speech_to_text_entity(hass, ids[0]).check_metadata(META)


async def test_in_a_pipeline_the_run_goes_on_as_soon_as_logos_ends_the_listening(
        hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    """Home Assistant's own pipeline, its silence detection on, fed 15 s of audio in which it finds no finished
    command: the speech to text stage ends with the words as soon as Logos says the request is whole, without the
    audio running out. That event ("stt-end") is what stops the speaker's microphone."""
    import dataclasses

    from homeassistant.components import assist_pipeline
    from homeassistant.components.assist_pipeline.pipeline import AudioSettings, PipelineEventType, PipelineStage
    from homeassistant.core import Context
    from homeassistant.setup import async_setup_component
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    async with Server(heard=[LIGHTS]) as server:
        entry = await _setup(hass, aioclient_mock, {"stt": True, "stt_host": "", "stt_port": server.port,
                                                    "end_turn": True})
        entity_id = _stt_entities(hass, entry)[0]
        assert await async_setup_component(hass, "assist_pipeline", {})
        await hass.async_block_till_done()
        ours = dataclasses.replace(assist_pipeline.async_get_pipeline(hass), stt_engine=entity_id, stt_language="en")
        events: list = []
        mic = Mic()
        with patch("homeassistant.components.assist_pipeline.async_get_pipeline", return_value=ours):
            await assist_pipeline.async_pipeline_from_audio_stream(
                hass, context=Context(), event_callback=events.append, stt_metadata=META, stt_stream=mic,
                start_stage=PipelineStage.STT, end_stage=PipelineStage.STT,
                audio_settings=AudioSettings(is_vad_enabled=True))
    kinds = [e.type for e in events]
    assert PipelineEventType.STT_END in kinds and PipelineEventType.ERROR not in kinds
    end = next(e for e in events if e.type == PipelineEventType.STT_END)
    assert end.data == {"stt_output": {"text": LIGHTS}}
    assert mic.left > 400                                                    # most of the 15 s was never taken


# ── with Logos's own server code, when a checkout is at hand ─────────────────────────────────

async def test_with_logos_own_speech_to_text_server(hass: HomeAssistant, aioclient_mock, socket_enabled) -> None:
    repo = os.environ.get("LOGOS_REPO", "")
    if not repo or not os.path.exists(os.path.join(repo, "gateway", "stt.py")):
        pytest.skip("LOGOS_REPO does not name a checkout of Logos")
    np = pytest.importorskip("numpy")
    sys.path.insert(0, repo)
    try:
        from gateway import stt as logos_stt
    finally:
        sys.path.remove(repo)
    if not hasattr(logos_stt, "Turn"):
        pytest.skip("that Logos cannot end the listening")

    class Ears(logos_stt.Ears):                                              # the models left out
        def transcribe(self, audio):
            return LIGHTS if len(audio) <= 2.5 * 16000 else "the lights and then the television"

        def embed(self, audio):
            return [1.0]

    def sound(seconds, db, seed):
        n = int(seconds * 16000)
        t = np.arange(n) / 16000
        wave = np.random.default_rng(seed).standard_normal(n) * (0.55 + 0.45 * np.sin(2 * np.pi * 4 * t))
        return wave * 10 ** (db / 20)
    quiet = np.random.default_rng(9).standard_normal(int(0.8 * 16000)) * 10 ** (-55 / 20)
    audio = np.concatenate([sound(2.0, -12, 0), quiet, sound(9.0, -32, 1)])   # the request, a pause, a TV
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()

    class Speaker(Mic):
        def __init__(self):
            super().__init__(chunks=len(pcm) // 960)

        async def __anext__(self) -> bytes:
            await super().__anext__()
            await asyncio.sleep(0.004)
            return pcm[(self.given - 1) * 960:self.given * 960]

    async def turn(end_on_logos: bool, end_in_ha: bool, tv_end: bool = False):
        heard = logos_stt.Heard()
        server = AsyncTcpServer("127.0.0.1", 0)
        ears = Ears("", "", "", end=end_on_logos)
        ears.set_tests({"tv_end": tv_end})
        await server.start(logos_stt.make_handler(ears, heard))
        port = server._server.sockets[0].getsockname()[1]
        mic = Speaker()
        try:
            result = await entity_for(hass, port, end=end_in_ha).async_process_audio_stream(META, mic)
        finally:
            await server.stop()
        return result.text, round(mic.given * 0.03, 1), heard.find()[0]

    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", json={"complete": True})
    text, sent, row = await turn(True, True)
    assert text == LIGHTS and sent < 4.0 and row["stopped"] == "complete"     # 11.8 s were coming
    for on_logos, in_ha in ((False, True), (True, False), (False, False)):   # either switch off: as today
        text, sent, row = await turn(on_logos, in_ha)
        assert text == LIGHTS and sent == 11.8 and row["stopped"] == "pause" and row["why"] == "quieter"


    # 0.6.0, the speaker test ``tv_end`` in Logos: the words are not a whole fixed request, so the first question says
    # no; the audio then stays quiet for 2 s and Logos is asked again, with the TV's figure, and says yes.
    if not hasattr(logos_stt, "TAIL_EVENT"):
        return

    async def reply(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"complete": isinstance(data, dict) and "tail" in data})
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{LOGOS}{COMPLETE_PATH}", side_effect=reply)
    text, sent, row = await turn(False, True, tv_end=True)
    assert text == LIGHTS and 4.0 <= sent < 5.0 and row["stopped"] == "tv_quiet"          # 11.8 s were coming
    assert row["listened"] == sent and row["trimmed"] > 1.5
    text, sent, row = await turn(False, True, tv_end=False)                              # the switch off: as today
    assert sent == 11.8 and row["stopped"] == "pause"

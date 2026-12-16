# logos-voice-pe

Firmware and wake words for the Home Assistant Voice Preview Edition in the Logos household.
Each Logos agent wakes to its own name ("Finn" and "Hey Finn", "Home" and "Hey Home"), and
Logos sends the request to that agent. The plan and its stories (VW.1 to VW.3) are in the Logos
spec doc's Voice tab.

## What lives here

| Path | What |
| --- | --- |
| `firmware/` | ESPHome config built on the official Voice PE config (pinned), changed only so the wake word is heard in Home Assistant |
| `scripts/build-firmware` | Builds it with the official ESPHome Docker image (pinned); never touches the device |
| `scripts/wake-bench.py` | Measures Logos's wake word service over Wyoming (detections, false wakes, latency, CPU) |
| `custom_components/logos` | The Home Assistant integration: Logos as a conversation agent, the button, Logos's timers and ring on the speakers |
| `tests/` | The integration's tests, in a real Home Assistant with the speakers and Logos stubbed (see "Testing the integration") |
| `wake-words/`, `training/` | Unused: the trained-model plan (microWakeWord on the device) was dropped for "Logos streaming" |

## Why custom firmware ("Logos streaming", 27 Nov)

The names are dynamic (rename an agent in Logos and the wake word follows), so they cannot be
models trained into the device. The speaker streams what it hears and Logos's `logos-wake` (a
Wyoming wake word service, in the Logos repo) listens for the names.

The official firmware cannot do that. Checked against the 26.11.0 release
(`home-assistant-voice.yaml`): it always detects on the device with `micro_wake_word` (Okay Nabu,
Hey Jarvis, Hey Mycroft, plus the internal stop word) and sets `voice_assistant: use_wake_word:
false`; nothing in it ever streams to Home Assistant's wake word stage, and there is no setting
to switch it. Its newer "wake word audio" (esphome#21885, HA core#189485) only sends Home
Assistant the 1.5 s before an on-device detection so Home Assistant can confirm it: the device
still has to hear "Okay Nabu" first.

`firmware/logos-voice-pe.yaml` takes the official config as a package (tag 26.11.0) and changes
only: `use_wake_word: true`; a small script that starts listening again after every run (not
while muted; once a minute when the pipeline has no wake word engine); no ducking while it only
waits for a name; ducking, LEDs and the wake sound on Home Assistant's "wake word detected"; mute
stops the streaming. The LED ring, buttons, media player, timers and the stop word are the
official ones. Two things behave differently: the center button no longer starts a question
by a single press (one press stops what is running, as before; say a name, or hold the button), and
"Okay Nabu" stops the current run instead of starting one.

Two additions (3 Dec). First, an event entity **Stop** (event types `press`, `stop_word` and `ring_ended`). A Logos timer rings
as a Home Assistant announcement; the device's own "Stop" word (on from a second into every
announcement) and a press of the center button cut that announcement short on the device, but nothing
told Logos, so the timer rang again 20 seconds later. Now both fire this event, the integration passes
it to Logos, and Logos stops the timer. The official press and stop word still do exactly what they did.
Second, Logos's timers on the LED ring and ringing on the speaker itself (see "Timers" below).

## Timers (3 Dec)

The household: "make Logos the only timer system. I don't want HA [timers], but I want to keep the speed of the local
agent." Logos sets, answers and cancels timers itself, without the model (Logos `docs/voice.md`, "Timers and
alarms"), as quickly as Home Assistant's local intents did. What Home Assistant's timers had besides, this firmware
and the integration 0.3.0 give Logos's timers:

- **The LED ring shows the timer**, exactly as a Home Assistant timer (the official "Timer tick" effect: a segment
  that shrinks as the time runs out). The official `control_leds` asks two scripts whether a timer runs
  (`check_if_timers_active`) and which is the soonest (`fetch_first_active_timer`); this firmware replaces those two
  (`!remove` and a new script of the same id) with versions that count Logos's timer too. Home Assistant's own timers
  still show exactly as before; with both, the soonest wins. (The replacements also no longer read the first of an
  empty list, which the official one would have done once Logos made "a timer is active" true without a Home
  Assistant timer.) The speaker counts Logos's timer down itself (an `interval` of 1 s redraws the ring, as
  `on_timer_tick` does for Home Assistant's).
- **It rings on the speaker itself**: the official `timer_ringing` switch, so the official sound, repeated, the
  blinking ring, the on-device "Stop" word, a press of the button, and the 15-minute cap, all as for a Home Assistant
  timer. A ring Logos started and that ended on the speaker (the press, "Stop", "Okay Nabu", 15 minutes) fires the
  Stop event's `ring_ended` (300 ms after, so the press or the stop word reaches Logos first and is counted as such);
  Logos stops the timer and the ringing on every other speaker. A ring Logos stops itself (stopped on another speaker,
  on Home, by voice) does not fire it. Logos never stops a ring of a Home Assistant timer.

How Logos reaches the speaker:

```
Logos  --HTTP-->  Home Assistant service logos.speaker_timers  (the integration)
                    entity_id: [assist_satellite.…], seconds, left, name, ringing
       integration -->  esphome.<node name>_logos_timers  (this firmware's API action, one per speaker)
                    total_seconds, seconds_left, timer_name, ringing
```

`seconds` 0 means no Logos timer runs. The service answers (asked with `?return_response`) speaker by speaker: `ok`,
`no_firmware` (the official firmware, or an older Logos one), `unavailable` (offline), `not_a_speaker`; Logos falls
back to its spoken announcement every 20 seconds where the speaker cannot ring by itself, and when Home Assistant has
no `logos.speaker_timers` (integration older than 0.3.0). When Home Assistant has started, and whenever a speaker
comes back (restarted, reconnected: it has then forgotten the timer), the integration tells Logos (`POST
/api/v2/voice/speakers`) and Logos sends its timers again; Logos also sends them every minute while one runs.

Which speakers: all the house speakers Logos knows (`TIMER_SPEAKERS`, `ANNOUNCE_ENTITY`) show the household's soonest
timer and ring when it ends, wherever it was set. How it rings (`TIMER_RING` in Logos's `~/.config/logos/speaker`):
`both` (default: "Your pasta timer is done." once, then the speaker's ring), `tone` (the ring only), `words` (no ring
on the speaker: the old announcements).

To switch Home Assistant's timers off once this is in: Settings › Voice assistants › the speaker's assistant ›
"Prefer handling commands locally" off. Every word then goes to Logos (conversation agent "Logos"), and timer
commands are Logos's. Nothing in this firmware needs Home Assistant's timers, and they keep working if used.

Testing it on the device (after flashing, see below): "Hey Home, set a timer for 1 minute": the ring shows a full
circle shrinking over the minute, as a Home Assistant timer; at the end Logos says "Your 1-minute
timer is done." and the speaker rings until you say "Stop" or press the button; Home and the phone alert clear.
"Hey Home, set a timer for 2 minutes", then on Home: +1 min, pause (the ring empties), resume, cancel.

## The LED ring (16 Dec)

The ring shows which agent has been called, how it is going, and when Logos cannot answer. The official looks for
timers, volume, mute, the button and start-up are unchanged. Firmware 16 Dec and integration 0.5.0.

**Looks**

| When | Look |
| --- | --- |
| Waiting after a wake word | The official slow chase, in the agent's colour |
| Listening | The official chase; its brightness follows the voice (never darker than 35 %) |
| Thinking | The official fast breath; after 1.5 s a slow calm breath (2.5 s) |
| Replying | A steady soft glow of the whole ring (about 40 %), shimmering very gently |
| Waiting for an answer with no wake word (a continued conversation) | The lower half of the ring breathes |
| Error | Two soft red blinks (about 40 %), then dark |
| Model off, nothing else to show | The whole ring breathes faintly in red (4 s, peak about 12 %) |
| "Cannot do it" | One red flash (0.6 s, about 60 %) |

Every period and level is a substitution at the top of `firmware/logos-voice-pe.yaml`.

**Firmware actions** (ESPHome services `esphome.<node name>_<action>`)

- `logos_ring_colour(red, green, blue)`: 0 to 255 each. The colour of the animations, at once, also while one runs.
  The official effects take their colour from the speaker's own `LED Ring` light, so this sets that light's colour and
  keeps its on/off state: an idle ring stays dark, and a ring someone turned on changes colour. Like the dial's hue, it
  is kept in flash, so a restart keeps the last colour. The colour is used at full strength.
- `logos_model(available)`: false shows the model-off breath whenever the ring would otherwise be idle (the lowest
  priority: anything else the official `control_leds` shows wins, and timers still show). True ends it. A restart
  assumes true.
- `logos_ring_cannot()`: one red flash, shown when the ring is next idle (within 8 s).

**Service `logos.speaker_ring`** (Logos calls it; nothing to set up)

| Field | Type | Example | |
| --- | --- | --- | --- |
| `entity_id` | list of speakers | `[assist_satellite.kitchen]` | Optional; leave it out to send only `colours` |
| `colour` | `[r, g, b]` | `[255, 128, 0]` | Calls `logos_ring_colour` |
| `model` | bool | `false` | Calls `logos_model(available)` |
| `cannot` | bool | `true` | Calls `logos_ring_cannot` |
| `colours` | wake word or agent name to `[r, g, b]` | `{"finn": [255, 128, 0]}` | Replaces the map used at the wake word |

Asked for a response it answers `{"speakers": {entity_id: word}}`, word being `ok`, `no_firmware` (the firmware lacks an
action asked for; the others are still called), `unavailable` or `not_a_speaker`.

**The colour at the wake word.** Home Assistant has no event for a wake word, but it records the last one heard
(`assist_pipeline`'s `last_wake_up`). When a speaker starts listening, the integration looks that word up in the map and
sets the colour; it names matched without case, spaces, `_` or `-`, and without a leading "hey", "ok" or "okay". The
ring may show the previous colour for a moment (under a second) before it changes. A word not in the map leaves the
colour as it is, and the converse response sets it.

**The converse response** may carry (any line of a streamed answer; put them before the first words):

- `"colour": [r, g, b]`: the answering agent's colour, set at once.
- `"guest": true`: the voice was not known. The reply is shown in white; when the speaker is idle again the agent's
  colour comes back (it is set again at the next wake word in any case).
- `"ring": "cannot"`: the ring flashes, nothing is spoken (the answer is empty, which Home Assistant's pipeline skips
  without an error), and the microphone is not reopened. In a streamed answer, words already sent are still spoken.

**Logos must push after Home Assistant starts, and whenever a speaker comes back** (it is told by `POST
/api/v2/voice/speakers`): `logos.speaker_ring` with `colours` (the whole map), then each speaker's `colour` if it is
known and `model` if it is false. The integration keeps the map in memory only.

## The button (3 Dec)

What the center button does is set in Logos, for the household: Settings › Speaker › The speaker's
button (the household's admin changes it).

| Press | Where it is decided | What it does |
| --- | --- | --- |
| Press | the firmware (official) | stops what is playing; a ringing Logos timer stops too (the Stop event) |
| Hold (1 s) | Logos | talk to the household agent (default), another agent of the household, or nothing |
| Double press | Logos | nothing (default), stop all timers, or one of the household's quick commands |
| Triple press | | nothing |

The official firmware already sends double, triple and long presses to Home Assistant (the
**Button press** event entity). The integration below passes them to Logos (`POST /api/v2/voice/button`)
and does what Logos answers: for Hold, `assist_satellite.start_conversation` (the speaker says "Yes?"
in that agent's voice and listens, no wake word needed; Logos gives the words to that agent); for a
double press, `assist_satellite.announce` of what was done. So Hold and Double press need only the
integration; the Stop event needs this firmware.

## Building

```
scripts/build-firmware                                    # about 15 minutes the first time; needs no secrets
```

It prints the two images and their SHA-256:

- `firmware/build/logos-voice-pe.factory.bin`: the whole flash, for the USB web installer
- `firmware/build/logos-voice-pe.ota.bin`: an over-the-air update

`scripts/build-firmware config` only checks the config and prints it merged with the official one.
The official config pulls its `voice_kit` component from the Voice PE repo's `dev` branch and its
sounds from `dev` too, so two builds a month apart may differ there (as the official builds do).

## Flashing (the owner approves first; nothing here does it)

Before: Logos deployed with the wake words on and Home Assistant's pipeline set to them (Logos
`docs/voice.md`), or the speaker will only blink its error light once a minute.

**Over USB (recommended):** a USB-C data cable from a computer with Chrome or Edge to the Voice
PE, then https://web.esphome.io › Connect › choose the port › Install ›
`logos-voice-pe.factory.bin`. Do not tick "erase": the device keeps its Wi-Fi and the API key
Home Assistant gave it, so Home Assistant carries on with the same device and entities.

**Over Wi-Fi:** from the build machine, with the device's address and Home Assistant's API key for
it (the OTA upload is encrypted with that key; the CLI asks for it without echo):

```
docker run --rm -it --network host -v "$PWD/firmware:/config" -w /config \
  ghcr.io/esphome/esphome@sha256:6351ae811202064bb3eb49dde982609b47acd523103a66d7b9c5c1431beea055 \
  upload --file /config/build/logos-voice-pe.ota.bin --device <speaker address> --prompt-ota-key
```

After either: in Home Assistant the device shows the same entities; the "Wake word" select of the
device no longer matters (the pipeline's streaming wake word engine does).

## Going back to the official firmware

- **USB:** https://esphome.github.io/home-assistant-voice-pe/ (the official web installer) ›
  Connect › Install. It installs the current official release and keeps the device in Home
  Assistant. Then set the pipeline's wake word back to the device's ("Okay Nabu").
- **Over Wi-Fi:** the same `upload` command as above with the official
  `home-assistant-voice-esp32s3.ota.bin` from https://github.com/esphome/home-assistant-voice-pe/releases
  (check its `.sha256`).
- If it ever stops booting, the USB web installer still works: the ESP32-S3 flashes over USB
  whatever the firmware does (Home Assistant's Voice PE help pages describe recovery mode if the
  browser cannot connect).

## Secrets

There are none in the build (11 Dec): no Wi-Fi name or password and no update password, as in the
official firmware, so one built file serves every household. A speaker that has never been on the
Wi-Fi is given it over Bluetooth (Home Assistant's app offers it, or https://web.esphome.io); one
that already has it keeps it across an update. The API key is not in the config either: Home
Assistant sets it on the device when it adopts it, and an update keeps it. A speaker still running
a build from before 11 Dec asks for that build's update password once more, for the update that
replaces it.

## The Home Assistant integration (`custom_components/logos`)

Makes Logos a conversation agent in Home Assistant: the words the speaker heard go to Logos
(`POST /api/v2/voice/converse`), and Logos's answer is spoken. An answer ending in a question
keeps the speaker listening (continued conversation).

Since 0.2.0 it also passes the speaker's button presses to Logos (see "The button" above): it listens
for event entities of ESPHome devices that are voice satellites, and needs Home Assistant 2025.4 or
newer (`assist_satellite.start_conversation`).

Since 0.3.0: the service `logos.speaker_timers` and the sync when a speaker comes back (see "Timers" above). The
Logos user's Home Assistant token (Logos's `~/.config/logos/home-assistant`) calls it; nothing to set up.

Since 0.5.0: the service `logos.speaker_ring`, the colour at the wake word and the `colour`, `guest` and `ring` fields of
the converse response (see "The LED ring" above).

Install with [HACS](https://hacs.xyz): HACS › ⋮ › Custom repositories, add
`https://github.com/GregsGreyCode/logos-voice-pe` as an **Integration**, then download "Logos" and restart Home
Assistant. Or in one step:

[![Add this repository to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=GregsGreyCode&repository=logos-voice-pe&category=integration)

Without HACS: copy `custom_components/logos` into Home Assistant's `/config/custom_components/` and restart.

Then Settings › Devices & services › Add integration › Logos, with
Logos's address on your home network (for example `http://192.0.2.20:8091`) and the token from
`~/.config/logos/voice-converse.token` on the Logos machine. Then pick "Logos" as the
conversation agent of the speaker's assistant. "Prefer handling commands locally": off once Logos's timers are on
the speakers (3 Dec, see "Timers"); on, Home Assistant's own intents (its timers, its lights) answer first.

To update it: HACS offers the new release; or copy `custom_components/logos` over the old one. Restart Home
Assistant either way (no need to add the integration again).

## Testing the integration

In a real Home Assistant, with the speakers' firmware actions and Logos stubbed (Python 3.13 or newer):

```
uv venv -p 3.13 .venv && VIRTUAL_ENV=.venv uv pip install pytest-homeassistant-custom-component
.venv/bin/python -m pytest -q
```

## Licence

MIT (see `LICENSE`, and `NOTICE` for the firmware's origin). The files in `firmware/` are based on the
[Home Assistant Voice Preview Edition firmware](https://github.com/esphome/home-assistant-voice-pe),
whose configuration files are MIT licensed, copyright ESPHome.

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
| `custom_components/logos` | The Home Assistant integration: Logos as a conversation agent |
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

One addition (3 Dec): an event entity **Stop** (event types `press` and `stop_word`). A Logos timer rings
as a Home Assistant announcement; the device's own "Stop" word (on from a second into every
announcement) and a press of the center button cut that announcement short on the device, but nothing
told Logos, so the timer rang again 20 seconds later. Now both fire this event, the integration passes
it to Logos, and Logos stops the timer. The official press and stop word still do exactly what they did.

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
cp firmware/secrets.example.yaml firmware/secrets.yaml    # Wi-Fi and OTA password; never committed
scripts/build-firmware                                    # about 15 minutes the first time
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

The Wi-Fi name and password and the OTA password go in `firmware/secrets.yaml` on the build
machine (`firmware/secrets.example.yaml` shows the keys). That file is never committed (see
`.gitignore`). The API key is not in the config at all: as in the official firmware, Home
Assistant sets it on the device when it adopts it, and an update keeps it.

## The Home Assistant integration (`custom_components/logos`)

Makes Logos a conversation agent in Home Assistant: the words the speaker heard go to Logos
(`POST /api/v2/voice/converse`), and Logos's answer is spoken. An answer ending in a question
keeps the speaker listening (continued conversation).

Since 0.2.0 it also passes the speaker's button presses to Logos (see "The button" above): it listens
for event entities of ESPHome devices that are voice satellites, and needs Home Assistant 2025.4 or
newer (`assist_satellite.start_conversation`).

Install: copy `custom_components/logos` into Home Assistant's `/config/custom_components/`,
restart Home Assistant, then Settings › Devices & services › Add integration › Logos, with
Logos's address (`http://192.0.2.20:8091`) and the token from
`~/.config/logos/voice-converse.token` on the Logos machine. Then pick "Logos" as the
conversation agent of the speaker's assistant, with "Prefer handling commands locally" on.

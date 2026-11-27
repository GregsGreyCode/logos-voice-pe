# logos-voice-pe

Firmware and wake words for the Home Assistant Voice Preview Edition in the Logos household.
Each Logos agent wakes to its own name ("Finn" and "Hey Finn", "Home" and "Hey Home"), and
Logos sends the request to that agent. The plan and its stories (VW.1 to VW.3) are in the Logos
spec doc's Voice tab.

## What lives here

| Path | What |
| --- | --- |
| `firmware/` | ESPHome config, built on the official Voice PE config, plus our wake word models |
| `wake-words/` | One folder per wake word: the trained microWakeWord model and its manifest |
| `training/` | Scripts that train a wake word from Piper-generated samples |
| `scripts/` | Build and flash over Wi-Fi; Logos calls this when an agent is renamed |

## Secrets

The Wi-Fi password, the ESPHome API key and the OTA password go in `firmware/secrets.yaml` on
the build machine. That file is never committed (see `.gitignore`).

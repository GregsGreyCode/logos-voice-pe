"""Constants for the Logos conversation agent."""

DOMAIN = "logos"
CONF_URL = "url"
CONF_TOKEN = "token"
PATH = "/api/v2/voice/converse"
TIMEOUT_S = 60  # Logos answers within 45 s, saying so when an answer will take longer
BUTTON_PATH = "/api/v2/voice/button"
BUTTON_TIMEOUT_S = 10
# The Voice PE's own "Button press" events, and the Logos firmware's "Stop" events.
BUTTON_EVENTS = ("double_press", "triple_press", "long_press", "press", "stop_word", "ring_ended")
# Logos timers on the speakers (0.3.0): Logos calls the service; a speaker or Home Assistant (re)connected is told to
# Logos, which then sends its timers again.
SERVICE_TIMERS = "speaker_timers"
DEVICE_ACTION = "logos_timers"      # the firmware's API action (firmware/logos-voice-pe.yaml)
SYNC_PATH = "/api/v2/voice/speakers"
SYNC_TIMEOUT_S = 10
SYNC_DELAY_S = 3                    # after a speaker comes back: its actions are registered by then
# The LED ring (0.5.0): the firmware's API actions, and the service Logos calls.
SERVICE_RING = "speaker_ring"
ACTION_COLOUR = "logos_ring_colour"
ACTION_MODEL = "logos_model"
ACTION_CANNOT = "logos_ring_cannot"
# Versions (0.6.0): the firmware's ESPHome project (firmware/logos-voice-pe.yaml, esphome.project.name), and the service
# Logos calls to learn what each speaker runs.
SERVICE_VERSIONS = "speaker_versions"
FIRMWARE_PROJECT = "Logos.Voice PE"

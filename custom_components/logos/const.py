"""Constants for the Logos conversation agent."""

DOMAIN = "logos"
CONF_URL = "url"
CONF_TOKEN = "token"
PATH = "/api/v2/voice/converse"
TIMEOUT_S = 60  # Logos answers within 45 s, saying so when an answer will take longer
BUTTON_PATH = "/api/v2/voice/button"
BUTTON_TIMEOUT_S = 10
# The Voice PE's own "Button press" events, and the Logos firmware's "Stop" events.
BUTTON_EVENTS = ("double_press", "triple_press", "long_press", "press", "stop_word")

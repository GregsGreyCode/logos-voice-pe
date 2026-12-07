"""Set up Logos: its address on the home network and the speaker's token."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (CONF_END, CONF_STT, CONF_STT_HOST, CONF_STT_PORT, CONF_TOKEN, CONF_URL, DOMAIN, PATH,
                    STT_PORT)

SCHEMA = vol.Schema({
    vol.Required(CONF_URL, default="http://192.0.2.20:8091"): str,
    vol.Required(CONF_TOKEN): str,
})

# Configure (0.5.0): Logos's speech to text as an entity of this integration, and whether Logos may end the listening.
# Both off until switched on; what each does is in stt.py and the README.
OPTIONS = vol.Schema({
    vol.Required(CONF_STT, default=False): bool,
    vol.Optional(CONF_STT_HOST, default=""): str,
    vol.Required(CONF_STT_PORT, default=STT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
    vol.Required(CONF_END, default=False): bool,
})


class LogosConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LogosOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].rstrip("/")
            token = user_input[CONF_TOKEN].strip()
            session = async_get_clientsession(self.hass)
            try:
                # An empty request: a right token gets 400 (no text), a wrong one 401.
                async with session.post(f"{url}{PATH}", json={"text": ""},
                                        headers={"Authorization": f"Bearer {token}"},
                                        timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status == 401:
                        errors["base"] = "invalid_auth"
                    elif resp.status != 400:
                        errors["base"] = "cannot_connect"
            except (aiohttp.ClientError, TimeoutError):
                errors["base"] = "cannot_connect"
            if not errors:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="Logos", data={CONF_URL: url, CONF_TOKEN: token})
        return self.async_show_form(step_id="user", data_schema=SCHEMA, errors=errors)


class LogosOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_STT_HOST] = str(user_input.get(CONF_STT_HOST) or "").strip()
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(OPTIONS, self.config_entry.options))

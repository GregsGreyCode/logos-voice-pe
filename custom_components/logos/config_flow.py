"""Set up Logos: its address on the home network and the speaker's token."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_TOKEN, CONF_URL, DOMAIN, PATH

SCHEMA = vol.Schema({
    vol.Required(CONF_URL, default="http://192.0.2.20:8091"): str,
    vol.Required(CONF_TOKEN): str,
})


class LogosConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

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

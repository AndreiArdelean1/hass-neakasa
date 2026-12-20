"""Config flow for Neakasa: one entry per account."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback

from .account import NeakasaAccount, account_unique_id
from .api import APIAuthError, APIConnectionError, APIInvalidCredentials
from .const import (
    _LOGGER,
    CONF_HISTORY_DAYS,
    CONF_LIVE_UPDATES,
    CONF_SCAN_INTERVAL,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_LIVE_UPDATES,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_HISTORY_DAYS,
    MAX_SCAN_INTERVAL,
    MIN_HISTORY_DAYS,
    MIN_SCAN_INTERVAL,
)

USER_SCHEMA = vol.Schema({vol.Required(CONF_USERNAME): str, vol.Required(CONF_PASSWORD): str})
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


async def _validate(hass: HomeAssistant, username: str, password: str) -> tuple[dict[str, str], int]:
    """Log in and count the litter boxes. Returns (errors, device count)."""
    try:
        devices = await NeakasaAccount(hass, username, password).async_get_litter_boxes()
    except APIInvalidCredentials:
        return {"base": "invalid_auth"}, 0
    except (APIAuthError, APIConnectionError):
        return {"base": "cannot_connect"}, 0
    except Exception:
        _LOGGER.exception("Unexpected error while validating Neakasa credentials")
        return {"base": "unknown"}, 0
    return {}, len(devices)


class NeakasaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a Neakasa account."""

    VERSION = 2

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            await self.async_set_unique_id(account_unique_id(username))
            self._abort_if_unique_id_configured()

            errors, device_count = await _validate(self.hass, username, password)
            if not errors and device_count == 0:
                return self.async_abort(reason="no_devices_found")
            if not errors:
                return self.async_create_entry(
                    title=username,
                    data={CONF_USERNAME: username, CONF_PASSWORD: password},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, _ = await _validate(self.hass, entry.data[CONF_USERNAME], user_input[CONF_PASSWORD])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the password, or move the entry to another account."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            unique_id = account_unique_id(username)
            if unique_id != entry.unique_id and any(
                other.unique_id == unique_id for other in self._async_current_entries(include_ignore=False)
            ):
                return self.async_abort(reason="already_configured")
            errors, device_count = await _validate(self.hass, username, password)
            if not errors and device_count == 0:
                errors = {"base": "no_devices"}
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    title=username,
                    data_updates={CONF_USERNAME: username, CONF_PASSWORD: password},
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_USERNAME: (user_input or entry.data)[CONF_USERNAME]}
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return NeakasaOptionsFlow()


class NeakasaOptionsFlow(OptionsFlow):
    """Options: polling interval, history length and live updates."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)),
                vol.Required(
                    CONF_HISTORY_DAYS,
                    default=self.config_entry.options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_HISTORY_DAYS, max=MAX_HISTORY_DAYS)),
                vol.Required(
                    CONF_LIVE_UPDATES,
                    default=self.config_entry.options.get(CONF_LIVE_UPDATES, DEFAULT_LIVE_UPDATES),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

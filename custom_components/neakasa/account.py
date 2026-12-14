"""One logged-in Neakasa account, shared by all of its devices."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import APIInvalidCredentials, NeakasaAPI
from .const import _LOGGER, CATEGORY_CAT_LITTER


def account_unique_id(username: str) -> str:
    """Unique id of the config entry for an account."""
    return username.strip().lower()


def mask_username(username: str) -> str:
    """Return a masked form of the account name that is safe to write to logs."""
    name, sep, domain = username.partition("@")
    masked = (name[:1] + "***") if name else "***"
    return f"{masked}{sep}{domain}"


class NeakasaAccount:
    """Holds the API session of one account and renews it when it expires."""

    def __init__(self, hass: HomeAssistant, username: str, password: str) -> None:
        self._hass = hass
        self._username = username
        self._password = password
        self._lock = asyncio.Lock()
        self._api: NeakasaAPI | None = None
        self._logged_in_at: float | None = None
        self.masked_username = mask_username(username)
        # Consecutive logins the cloud answered with "invalid credentials".
        # The cloud's error codes are undocumented and a throttled or failing
        # login can look the same, so callers only ask the user to sign in
        # again once this happened several times in a row.
        self.credential_rejections = 0

    @property
    def current_api(self) -> NeakasaAPI | None:
        """The API of the last successful login, if any."""
        return self._api

    def logged_in_longer_than(self, seconds: float) -> bool:
        """Whether the current session is older than ``seconds``."""
        return self._logged_in_at is None or time.monotonic() - self._logged_in_at > seconds

    async def async_get_api(self, stale: NeakasaAPI | None = None) -> NeakasaAPI:
        """Return a connected API, logging in if needed.

        ``stale`` is an instance the caller saw fail. It is replaced only if it
        is still the current one, so when several devices fail at once the
        first logs in again and the others reuse that new session.
        """
        async with self._lock:
            api = self._api
            if api is not None and api is not stale and api.connected and api._iotToken:
                return api

            _LOGGER.debug("Logging in to Neakasa as %s", self.masked_username)
            api = NeakasaAPI(async_get_clientsession(self._hass), self._hass.async_add_executor_job)
            try:
                await api.connect(self._username, self._password)
            except APIInvalidCredentials:
                self.credential_rejections += 1
                _LOGGER.debug(
                    "Login as %s was rejected (%s in a row)", self.masked_username, self.credential_rejections
                )
                raise
            except Exception as err:
                # Only the type: the message can carry text from the server.
                _LOGGER.debug("Login as %s failed (%s)", self.masked_username, type(err).__name__)
                raise
            self._api = api
            self._logged_in_at = time.monotonic()
            self.credential_rejections = 0
            return api

    async def async_get_litter_boxes(self) -> list[dict[str, Any]]:
        """Return the litter boxes bound to the account."""
        api = await self.async_get_api()
        devices = await api.getDevices()
        return [
            device for device in devices if device.get("categoryKey") == CATEGORY_CAT_LITTER and device.get("iotId")
        ]

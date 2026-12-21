"""One logged-in Neakasa account, shared by all of its devices."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .api import APIInvalidCredentials, APISessionExpired, NeakasaAPI
from .const import _LOGGER, CATEGORY_CAT_LITTER
from .storage import NeakasaStore

# Who holds the account session, as the session status sensor shows it.
SESSION_HOME_ASSISTANT = "home_assistant"
SESSION_TAKEN_OVER = "taken_over"
SESSION_UNKNOWN = "unknown"
SESSION_STATES = [SESSION_HOME_ASSISTANT, SESSION_TAKEN_OVER, SESSION_UNKNOWN]


def account_unique_id(username: str) -> str:
    """Unique id of the config entry for an account."""
    return username.strip().lower()


def mask_username(username: str) -> str:
    """Return a masked form of the account name that is safe to write to logs."""
    name, sep, domain = username.partition("@")
    masked = (name[:1] + "***") if name else "***"
    return f"{masked}{sep}{domain}"


class NeakasaAccount:
    """Holds the API session of one account and renews it when it expires.

    The account server allows one session per account: signing in here signs
    the Neakasa app out, and signing in to the app ends the session held
    here. So the session is saved across restarts, and an expired IoT token
    is renewed without signing in again where possible.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        username: str,
        password: str,
        store: NeakasaStore | None = None,
    ) -> None:
        self._hass = hass
        self._username = username
        self._password = password
        self._store = store
        self._account_key = account_unique_id(username)
        self._lock = asyncio.Lock()
        self._api: NeakasaAPI | None = None
        self._logged_in_at: float | None = None
        # A session resumed from storage that no server accepted yet.
        self.session_unconfirmed = False
        self.masked_username = mask_username(username)
        # Consecutive logins the cloud answered with "invalid credentials".
        # The cloud's error codes are undocumented and a throttled or failing
        # login can look the same, so callers only ask the user to sign in
        # again once this happened several times in a row.
        self.credential_rejections = 0

        self.session_state = SESSION_UNKNOWN
        self.signed_in_at: datetime | None = None
        self.last_accepted: datetime | None = None
        self.last_refused: datetime | None = None
        self.sign_ins = 0
        self._listeners: list[Callable[[], None]] = []

    @property
    def current_api(self) -> NeakasaAPI | None:
        """The API of the last successful login, if any."""
        return self._api

    def logged_in_longer_than(self, seconds: float) -> bool:
        """Whether the current session is older than ``seconds``."""
        return self._logged_in_at is None or time.monotonic() - self._logged_in_at > seconds

    async def async_get_api(
        self,
        stale: NeakasaAPI | None = None,
        *,
        renew: bool = True,
        sign_in: bool = False,
        may_sign_in: bool = True,
    ) -> NeakasaAPI:
        """Return a connected API, logging in if needed.

        ``stale`` is an instance the caller saw fail. It is replaced only if it
        is still the current one, so when several devices fail at once the
        first fixes the session and the others reuse it. With ``renew`` its
        IoT token is renewed first, and there is only a new sign-in if that
        fails. ``sign_in`` always signs in again, to take the session back.
        Without ``may_sign_in`` it never signs in (which signs the app out):
        if the session can't be resumed or renewed, APISessionExpired.
        """
        async with self._lock:
            api = self._api
            if sign_in:
                return await self._sign_in()
            if api is not None and api is not stale and api.connected:
                return api
            if api is None:
                restored = self._restore()
                if restored is not None:
                    return restored
            elif renew:
                # The caller's instance failed, or another call found the
                # IoT session gone: renewing it keeps the app signed in.
                try:
                    await api.renew_iot_session()
                except APIInvalidCredentials:
                    raise
                except Exception as err:  # noqa: BLE001 - any failure falls back to signing in
                    _LOGGER.debug("Renewing the IoT session failed (%s); signing in", type(err).__name__)
                else:
                    _LOGGER.debug("Renewed the IoT session of %s", self.masked_username)
                    self._save(api)
                    return api
            if not may_sign_in:
                raise APISessionExpired("the session can't be renewed without signing in")
            return await self._sign_in()

    def _restore(self) -> NeakasaAPI | None:
        saved = self._store.session_for(self._account_key) if self._store else None
        if not saved:
            return None
        api = NeakasaAPI(async_get_clientsession(self._hass))
        if not api.restore_session(saved):
            return None
        _LOGGER.debug("Resuming the saved Neakasa session of %s", self.masked_username)
        self._api = api
        self._logged_in_at = time.monotonic()
        self.session_unconfirmed = True
        return api

    async def _sign_in(self) -> NeakasaAPI:
        _LOGGER.debug("Logging in to Neakasa as %s", self.masked_username)
        api = NeakasaAPI(async_get_clientsession(self._hass))
        try:
            await api.connect(self._username, self._password)
        except APIInvalidCredentials:
            self.credential_rejections += 1
            _LOGGER.debug("Login as %s was rejected (%s in a row)", self.masked_username, self.credential_rejections)
            raise
        except Exception as err:
            # Only the type: the message can carry text from the server.
            _LOGGER.debug("Login as %s failed (%s)", self.masked_username, type(err).__name__)
            raise
        self._api = api
        self._logged_in_at = time.monotonic()
        self.credential_rejections = 0
        self.sign_ins += 1
        self.signed_in_at = dt_util.utcnow()
        self._save(api)
        self.report_accepted()
        return api

    @callback
    def _save(self, api: NeakasaAPI) -> None:
        if self._store is not None:
            self._store.save_session(self._account_key, api.export_session())

    # ------------------------------------------------------------------
    # Session status
    # ------------------------------------------------------------------

    @callback
    def report_accepted(self) -> None:
        """The account server accepted the session."""
        self.session_unconfirmed = False
        self.last_accepted = dt_util.utcnow()
        self._set_state(SESSION_HOME_ASSISTANT)

    @callback
    def report_refused(self) -> None:
        """The account server refused the session (usually the app signed in)."""
        self.last_refused = dt_util.utcnow()
        self._set_state(SESSION_TAKEN_OVER)

    @callback
    def _set_state(self, state: str) -> None:
        changed = state != self.session_state
        self.session_state = state
        for listener in list(self._listeners):
            listener()
        if changed:
            _LOGGER.debug("Session of %s: %s", self.masked_username, state)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``listener`` when the session status changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @property
    def session_attributes(self) -> dict[str, Any]:
        return {
            "signed_in_at": self.signed_in_at,
            "last_accepted": self.last_accepted,
            "last_refused": self.last_refused,
            "sign_ins": self.sign_ins,
        }

    # ------------------------------------------------------------------

    async def async_get_litter_boxes(self) -> list[dict[str, Any]]:
        """Return the litter boxes bound to the account."""
        api = await self.async_get_api()
        try:
            devices = await api.get_devices()
        except APISessionExpired:
            # A saved or expired session: renew it once.
            api = await self.async_get_api(stale=api)
            devices = await api.get_devices()
        return [
            device for device in devices if device.get("categoryKey") == CATEGORY_CAT_LITTER and device.get("iotId")
        ]

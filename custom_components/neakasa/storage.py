"""What the integration keeps between restarts, per config entry."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1
SAVE_DELAY = 1  # seconds


class NeakasaStore:
    """The saved cloud session and how far the activity was reported.

    ``session`` is what NeakasaAPI.export_session returns, tagged with the
    account it belongs to. ``activity`` holds, per litter box and record
    type, the newest record already reported as an event.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")
        self._data: dict[str, Any] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._data = data if isinstance(data, dict) else {}

    async def async_remove(self) -> None:
        await self._store.async_remove()

    async def async_flush(self) -> None:
        """Write now, so the next setup (a reload) reads the latest."""
        await self._store.async_save(self._data)

    def session_for(self, account: str) -> dict[str, Any] | None:
        """The saved session, if it belongs to ``account``."""
        saved = self._data.get("session")
        if isinstance(saved, dict) and saved.get("account") == account and isinstance(saved.get("api"), dict):
            return saved["api"]
        return None

    @callback
    def save_session(self, account: str, session: dict[str, Any] | None) -> None:
        self._data["session"] = {"account": account, "api": session} if session else None
        self._schedule_save()

    def activity_cursors(self, device_id: str) -> dict[str, int] | None:
        """Newest reported record id per record type, or None for a new box."""
        cursors = self._data.get("activity", {}).get(device_id)
        return dict(cursors) if isinstance(cursors, dict) else None

    @callback
    def save_activity_cursors(self, device_id: str, cursors: dict[str, int]) -> None:
        self._data.setdefault("activity", {})[device_id] = dict(cursors)
        self._schedule_save()

    @callback
    def _schedule_save(self) -> None:
        self._store.async_delay_save(lambda: self._data, SAVE_DELAY)

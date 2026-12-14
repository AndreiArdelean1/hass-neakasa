"""A single cached value that refreshes itself and can stand in for failed fetches."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta


class TimedCache[T]:
    """Holds the last fetched value of something slow or rate limited.

    ``fresh_for`` is how long a value is served without fetching again, and
    ``usable_for`` how long it may stand in when a fetch fails. ``None``
    means forever; zero or less means never.
    """

    def __init__(self, fresh_for: timedelta | None, usable_for: timedelta | None) -> None:
        self._fresh_for = fresh_for
        self._usable_for = usable_for
        self._value: T | None = None
        self._fetched_at: float | None = None
        self._invalidated = False
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        """Fetch again on the next ``get``; the value may still stand in."""
        self._invalidated = True

    def clear(self) -> None:
        """Forget the value; the next ``get`` must fetch and has no fallback."""
        self._value = None
        self._fetched_at = None
        self._invalidated = False

    def _younger_than(self, limit: timedelta | None) -> T | None:
        if self._value is None or self._fetched_at is None:
            return None
        if limit is None:
            return self._value
        if limit <= timedelta(0) or time.monotonic() - self._fetched_at > limit.total_seconds():
            return None
        return self._value

    def _fresh(self) -> T | None:
        return None if self._invalidated else self._younger_than(self._fresh_for)

    async def get(
        self,
        fetch: Callable[[], Awaitable[T]],
        reraise: tuple[type[BaseException], ...] = (),
    ) -> T:
        """Return the value, fetching it first unless it is fresh.

        Concurrent callers share one fetch. When the fetch fails, a value
        that is still usable is returned instead, except for errors of the
        ``reraise`` types, which always propagate.
        """
        if (value := self._fresh()) is not None:
            return value
        async with self._lock:
            # Another caller may have fetched while this one waited.
            if (value := self._fresh()) is not None:
                return value
            try:
                value = await fetch()
            except reraise:
                raise
            except Exception:
                if (fallback := self._younger_than(self._usable_for)) is not None:
                    return fallback
                raise
            self._value = value
            self._fetched_at = time.monotonic()
            self._invalidated = False
            return value

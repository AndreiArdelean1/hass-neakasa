import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any


class ValueCacher:
    def __init__(self, refresh_after: timedelta | None, discard_after: timedelta | None):
        self._refresh_after = refresh_after
        self._discard_after = discard_after
        self._manually_marked_stale = False
        self._value: Any | None = None
        self._last_update: datetime | None = None
        self._lock = asyncio.Lock()

    def set(self, value: Any) -> None:
        self._value = value
        self._last_update = datetime.now(UTC)
        self._manually_marked_stale = False

    def clear(self) -> None:
        self._value = None
        self._last_update = None
        self._manually_marked_stale = False

    def mark_as_stale(self) -> None:
        self._manually_marked_stale = True

    def value_if_not_stale(self) -> Any | None:
        if self._manually_marked_stale or self._value is None or self._last_update is None:
            return None
        if self._refresh_after is not None:
            if self._refresh_after <= timedelta(0):
                return None
            if datetime.now(UTC) - self._last_update > self._refresh_after:
                return None
        return self._value

    def value_if_not_discarded(self) -> Any | None:
        if self._value is None or self._last_update is None:
            return None
        if self._discard_after is not None:
            if self._discard_after <= timedelta(0):
                return None
            if datetime.now(UTC) - self._last_update > self._discard_after:
                return None
        return self._value

    async def get_or_update(
        self,
        update_func: Callable[[], Awaitable[Any]],
        reraise: tuple[type[BaseException], ...] = (),
    ) -> Any:
        """Return the cached value, refreshing it first if it is stale.

        Concurrent callers share one refresh: the lock is held while fetching,
        so the others find the fresh value when they get the lock. If the
        refresh fails, a value that is not yet discarded is returned instead,
        except for errors of the ``reraise`` types, which always propagate.
        """
        current = self.value_if_not_stale()
        if current is not None:
            return current

        async with self._lock:
            current = self.value_if_not_stale()
            if current is not None:
                return current
            try:
                result = await update_func()
            except reraise:
                raise
            except Exception:
                fallback = self.value_if_not_discarded()
                if fallback is not None:
                    return fallback
                raise
            self.set(result)
            return result

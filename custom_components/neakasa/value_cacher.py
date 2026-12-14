import asyncio
from datetime import timedelta, datetime, timezone
from typing import Optional, Any, Awaitable, Callable

class ValueCacher:
    def __init__(self, refresh_after: Optional[timedelta], discard_after: Optional[timedelta]):
        self._refresh_after = refresh_after
        self._discard_after = discard_after
        self._manually_marked_stale = False
        self._value: Optional[Any] = None
        self._last_update: Optional[datetime] = None
        self._lock = asyncio.Lock()

    def set(self, value: Any) -> None:
        self._value = value
        self._last_update = datetime.now(timezone.utc)
        self._manually_marked_stale = False

    def clear(self) -> None:
        self._value = None
        self._last_update = None
        self._manually_marked_stale = False

    def mark_as_stale(self) -> None:
        self._manually_marked_stale = True

    def value_if_not_stale(self) -> Optional[Any]:
        if self._manually_marked_stale or self._value is None or self._last_update is None:
            return None
        if self._refresh_after is not None:
            if self._refresh_after <= timedelta(0):
                return None
            if datetime.now(timezone.utc) - self._last_update > self._refresh_after:
                return None
        return self._value

    def value_if_not_discarded(self) -> Optional[Any]:
        if self._value is None or self._last_update is None:
            return None
        if self._discard_after is not None:
            if self._discard_after <= timedelta(0):
                return None
            if datetime.now(timezone.utc) - self._last_update > self._discard_after:
                return None
        return self._value

    async def get_or_update(self, update_func: Callable[[], Awaitable[Any]]) -> Any:
        """Return the cached value, refreshing it first if it is stale.

        Concurrent callers share one refresh: the lock is held while fetching,
        so the others find the fresh value when they get the lock. If the
        refresh fails, a value that is not yet discarded is returned instead.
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
            except Exception:
                fallback = self.value_if_not_discarded()
                if fallback is not None:
                    return fallback
                raise
            self.set(result)
            return result

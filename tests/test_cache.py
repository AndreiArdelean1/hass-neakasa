"""TimedCache: freshness, fallback on failure and shared fetches."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from custom_components.neakasa.cache import TimedCache


class Source:
    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None

    async def fetch(self) -> int:
        self.calls += 1
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        return self.calls


async def test_serves_fresh_value_and_refetches_when_invalidated() -> None:
    cache, source = TimedCache(fresh_for=timedelta(minutes=5), usable_for=None), Source()
    assert await cache.get(source.fetch) == 1
    assert await cache.get(source.fetch) == 1
    cache.invalidate()
    assert await cache.get(source.fetch) == 2


async def test_zero_freshness_always_fetches() -> None:
    cache, source = TimedCache(fresh_for=timedelta(0), usable_for=None), Source()
    assert [await cache.get(source.fetch) for _ in range(3)] == [1, 2, 3]


async def test_failed_fetch_falls_back_while_usable() -> None:
    source = Source()
    cache = TimedCache(fresh_for=timedelta(0), usable_for=timedelta(minutes=5))
    assert await cache.get(source.fetch) == 1
    source.error = ValueError("down")
    assert await cache.get(source.fetch) == 1
    with pytest.raises(ValueError):
        await cache.get(source.fetch, reraise=(ValueError,))

    unusable = TimedCache(fresh_for=timedelta(0), usable_for=timedelta(0))
    source.error = None
    await unusable.get(source.fetch)
    source.error = ValueError("down")
    with pytest.raises(ValueError):
        await unusable.get(source.fetch)


async def test_concurrent_callers_share_one_fetch() -> None:
    cache, source = TimedCache(fresh_for=timedelta(minutes=5), usable_for=None), Source()
    assert await asyncio.gather(*(cache.get(source.fetch) for _ in range(5))) == [1] * 5
    assert source.calls == 1

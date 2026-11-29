"""The in-process cache in front of the screens' counts and lookups.

Three promises:
1. A value is computed once and then read back until it expires or a write clears it.
2. A write clears every key under its prefix, so a count is never stale after
   our own process changed the table.
3. The cache is bounded and holds plain data only, so it can neither fill the
   task's memory nor hand back an object a caller then changed.
"""
import asyncio

import pytest

from app.core import cache


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(cache, "_enabled", lambda: True)
    cache.clear()
    yield
    cache.clear()


def test_a_value_is_computed_once_then_read_back(on):
    calls = []

    def compute():
        calls.append(1)
        return {"flagged": 3, "mix": [["fraud", 2]]}

    assert cache.cached("compare:counts", 60, compute) == {"flagged": 3, "mix": [["fraud", 2]]}
    assert cache.cached("compare:counts", 60, compute) == {"flagged": 3, "mix": [["fraud", 2]]}
    assert len(calls) == 1


def test_a_value_expires_after_its_seconds(on, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cache, "_now", lambda: now[0])
    calls = []
    cache.cached("compare:counts", 60, lambda: calls.append(1) or 1)
    now[0] += 59
    cache.cached("compare:counts", 60, lambda: calls.append(1) or 1)
    assert len(calls) == 1
    now[0] += 2
    cache.cached("compare:counts", 60, lambda: calls.append(1) or 1)
    assert len(calls) == 2


def test_invalidate_clears_every_key_under_the_prefix_and_nothing_else(on):
    cache.cached("compare:counts", 60, lambda: 1)
    cache.cached("compare:states", 60, lambda: 2)
    cache.cached("intake:counts", 60, lambda: 3)
    cache.invalidate("compare:")
    assert cache.cached("compare:counts", 60, lambda: "fresh") == "fresh"
    assert cache.cached("compare:states", 60, lambda: "fresh") == "fresh"
    assert cache.cached("intake:counts", 60, lambda: "fresh") == 3


def test_a_cached_none_is_still_a_hit(on):
    calls = []

    def compute():
        calls.append(1)
        return None

    cache.cached("stats:", 60, compute)
    cache.cached("stats:", 60, compute)
    assert len(calls) == 1


def test_values_round_trip_as_json_and_are_copies(on):
    value = {"rows": [{"id": 1, "name": "A"}], "total": 1, "ratio": 0.5, "none": None,
             "pair": (1, 2)}
    cache.cached("k", 60, lambda: value)
    read = cache.cached("k", 60, lambda: {"wrong": True})
    assert read == {**value, "pair": [1, 2]}
    read["rows"].append("changed by a caller")
    assert cache.cached("k", 60, lambda: {"wrong": True})["rows"] == [{"id": 1, "name": "A"}]


def test_a_value_that_is_not_plain_data_is_returned_but_not_kept(on):
    calls = []
    cache.cached("k", 60, lambda: calls.append(1) or object())
    cache.cached("k", 60, lambda: calls.append(1) or object())
    assert len(calls) == 2


def test_the_cache_is_bounded_and_drops_the_oldest(on, monkeypatch):
    monkeypatch.setattr(cache, "MAX_ENTRIES", 3)
    for name in ("a", "b", "c", "d"):
        cache.cached(name, 60, lambda name=name: name)
    assert cache.cached("a", 60, lambda: "recomputed") == "recomputed"
    assert cache.cached("d", 60, lambda: "recomputed") == "d"


def test_the_async_form_caches_an_awaited_value(on):
    calls = []

    async def compute():
        calls.append(1)
        return [1, 2]

    async def twice():
        return [await cache.cached_async("compare:x", 60, compute) for _ in range(2)]

    assert asyncio.run(twice()) == [[1, 2], [1, 2]]
    assert len(calls) == 1


def test_off_means_every_value_is_computed(monkeypatch):
    monkeypatch.setattr(cache, "_enabled", lambda: False)
    calls = []
    cache.cached("x", 60, lambda: calls.append(1) or 5)
    cache.cached("x", 60, lambda: calls.append(1) or 5)
    assert len(calls) == 2
    cache.invalidate("x")  # nothing to clear, and no error


def test_the_cache_ships_on_and_no_redis_is_configured():
    """Prod has no Redis, so stage keeps none either: one cache, the same everywhere."""
    from app.config import Settings
    from app.core import config_manager

    assert Settings.model_fields["cache_enabled"].default is True
    assert "redis_url" not in Settings.model_fields
    assert "REDIS_URL" not in config_manager.CONFIG_KEYS

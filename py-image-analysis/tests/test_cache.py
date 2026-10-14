"""The Redis cache in front of the screens' counts and lookups.

Three promises:
1. A value is computed once and then read back until it expires or a write clears it.
2. A write clears every key under its prefix, so a count is never stale after
   our own process changed the table.
3. Redis being down, or not configured, costs a screen nothing -- the value is
   computed as if there were no cache.

The client is a small in-memory stand-in, so nothing here needs a server.
"""
import fnmatch

import pytest

from app.core import cache


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.down = False

    def _check(self):
        if self.down:
            raise ConnectionError("redis is down")

    def get(self, key):
        self._check()
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self._check()
        self.store[key] = value
        self.ttls[key] = ex

    def scan_iter(self, match=None, count=None):
        self._check()
        return [key for key in list(self.store) if fnmatch.fnmatchcase(key, match)]

    def delete(self, *keys):
        self._check()
        for key in keys:
            self.store.pop(key, None)


@pytest.fixture
def fake(monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(cache, "_client", lambda: client)
    cache._down_until = 0.0
    yield client
    cache._down_until = 0.0


def test_a_value_is_computed_once_then_read_back(fake):
    calls = []

    def compute():
        calls.append(1)
        return {"flagged": 3, "mix": [["fraud", 2]]}

    assert cache.cached("compare:counts", 60, compute) == {"flagged": 3, "mix": [["fraud", 2]]}
    assert cache.cached("compare:counts", 60, compute) == {"flagged": 3, "mix": [["fraud", 2]]}
    assert len(calls) == 1
    assert fake.ttls["pia:compare:counts"] == 60


def test_invalidate_clears_every_key_under_the_prefix_and_nothing_else(fake):
    cache.cached("compare:counts", 60, lambda: 1)
    cache.cached("compare:states", 60, lambda: 2)
    cache.cached("intake:counts", 60, lambda: 3)
    cache.invalidate("compare:")
    assert "pia:compare:counts" not in fake.store
    assert "pia:compare:states" not in fake.store
    assert "pia:intake:counts" in fake.store


def test_a_cached_none_is_still_a_hit(fake):
    calls = []

    def compute():
        calls.append(1)
        return None

    cache.cached("stats:", 60, compute)
    cache.cached("stats:", 60, compute)
    assert len(calls) == 1


def test_redis_down_falls_through_to_computing_the_value(fake):
    fake.down = True
    assert cache.cached("compare:counts", 60, lambda: 7) == 7
    # And a write's clear does not raise either.
    cache.invalidate("compare:")


def test_after_a_failure_redis_is_left_alone_for_a_while(fake, monkeypatch):
    """A Redis that is down must not cost every call a connect timeout."""
    fake.down = True
    cache.cached("a", 60, lambda: 1)
    fake.down = False
    tried = []
    real_get = fake.get
    monkeypatch.setattr(fake, "get", lambda key: tried.append(key) or real_get(key))
    cache.cached("a", 60, lambda: 1)
    assert tried == []


def test_no_redis_url_means_no_cache(monkeypatch):
    monkeypatch.setattr(cache, "_client", lambda: None)
    calls = []
    cache.cached("x", 60, lambda: calls.append(1) or 5)
    cache.cached("x", 60, lambda: calls.append(1) or 5)
    assert len(calls) == 2
    cache.invalidate("x")  # nothing to clear, and no error


def test_values_round_trip_as_json(fake):
    value = {"rows": [{"id": 1, "name": "A"}], "total": 1, "ratio": 0.5, "none": None}
    cache.cached("k", 60, lambda: value)
    assert cache.cached("k", 60, lambda: {"wrong": True}) == value


def test_the_shared_server_is_read_in_this_services_own_database():
    """`global.redis.server.url` names no database, and none is database 0 -- someone else's."""
    assert cache.target("redis://10.10.141.234:6379", 4) == "redis://10.10.141.234:6379/4"
    assert cache.target("redis://10.10.141.234:6379/", 4) == "redis://10.10.141.234:6379/4"
    # A URL that names one is taken at its word.
    assert cache.target("redis://localhost:6379/0", 4) == "redis://localhost:6379/0"
    assert cache.target("redis://:pw@host:6380/7?ssl=true", 4) == "redis://:pw@host:6380/7?ssl=true"
    assert cache.target("", 4) == ""


def test_the_database_ships_as_four_and_config_manager_can_move_it():
    from app.config import Settings
    from app.core import config_manager

    assert Settings.model_fields["redis_db"].default == 4
    assert config_manager.CONFIG_KEYS["REDIS_URL"] == "redis.server.url"
    assert config_manager.CONFIG_KEYS["REDIS_DB"] == "redisDb"

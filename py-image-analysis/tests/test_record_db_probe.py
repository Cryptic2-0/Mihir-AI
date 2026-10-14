"""The record pool proves a connection alive only when it sat idle.

A `SELECT 1` before every borrowed connection doubled the round trips of every
query a screen ran. A connection used a moment ago is fine; one that sat idle
long enough for the server to drop it is the case the probe exists for. A
connection already known to be closed is replaced without a round trip at all.
"""
from app.config import Settings
from app.core import query_count
from app.core.record_db import _IDLE_PROBE_S, RecordDatabase


class Probed:
    def __init__(self):
        self.closed = False
        self.probes = 0

    def execute(self, sql, _params=None):
        if sql == "SELECT 1":
            self.probes += 1
        return self

    def close(self):
        self.closed = True


def _pooled(monkeypatch):
    database = RecordDatabase(Settings(
        record_db_host="db.example.com", record_db_pool_size=1, record_db_connect_timeout=1,
    ))
    monkeypatch.setattr(database, "_connect", Probed)
    clock = {"now": 100.0}
    database._clock = lambda: clock["now"]
    return database, clock


def test_a_connection_used_a_moment_ago_is_not_probed(monkeypatch):
    database, clock = _pooled(monkeypatch)
    with database.connection() as first:
        pass
    clock["now"] += 1
    with database.connection() as second:
        assert second is first
    assert first.probes == 0


def test_an_idle_connection_is_probed_before_it_is_handed_out(monkeypatch):
    database, clock = _pooled(monkeypatch)
    with database.connection() as first:
        pass
    clock["now"] += _IDLE_PROBE_S + 1
    with database.connection() as second:
        assert second is first
    assert first.probes == 1


def test_each_borrow_is_counted_for_the_request(monkeypatch):
    database, _ = _pooled(monkeypatch)
    token = query_count.start()
    try:
        with database.connection():
            pass
        with database.connection():
            pass
        assert query_count.current()["record"] == 2
    finally:
        query_count.stop(token)

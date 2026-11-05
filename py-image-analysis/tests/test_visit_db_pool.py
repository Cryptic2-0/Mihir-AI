"""The CRM connection pool.

Every CRM query used to open its own connection: a TCP handshake plus a MySQL
login, measured at 151 ms for the connect alone on 2026-10-12, and a screen ran
four to nine of them. These pin what replaced that: connections are kept and
handed round, a connection that failed is never handed out again, one that sat
idle is proved alive before it is used, and one that is simply old is replaced
before the server's wait_timeout can close it underneath a caller.

Nothing here opens a socket. `_connect` is replaced, and the clock is too.
"""
import pytest

from app.core import query_count
from app.core.visit_db import VisitDatabase, VisitDatabaseError

from tests.test_visit_db import FakeConnection, settings_with


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class PingableConnection(FakeConnection):
    def __init__(self, rows, recorder, alive=True):
        super().__init__(rows, recorder)
        self.alive = alive
        self.pings = 0

    def ping(self, reconnect=False):
        self.pings += 1
        if not self.alive:
            raise ConnectionError("server has gone away")


def pooled(rows=((1,),), **overrides):
    """A VisitDatabase on fake connections, with its clock under test control."""
    db = VisitDatabase(settings=settings_with(**overrides))
    opened, statements = [], []

    def connect():
        connection = PingableConnection(list(rows), statements)
        opened.append(connection)
        return connection

    db._connect = connect
    clock = Clock()
    db._clock = clock
    return db, opened, clock


def test_two_queries_share_one_connection():
    db, opened, _ = pooled()
    db._select("SELECT 1", ())
    db._select("SELECT 1", ())
    assert len(opened) == 1
    assert not opened[0].closed


def test_a_connection_whose_query_failed_is_closed_and_never_reused():
    db, opened, _ = pooled()
    db._select("SELECT 1", ())
    first = opened[0]

    def exploding_cursor():
        raise RuntimeError("connection reset")

    first.cursor = exploding_cursor
    with pytest.raises(VisitDatabaseError, match="Query failed"):
        db._select("SELECT 1", ())
    assert first.closed

    db._select("SELECT 1", ())
    assert len(opened) == 2


def test_a_failed_query_gives_its_slot_back():
    db, opened, _ = pooled(visit_db_pool_size=1)

    def exploding_cursor():
        raise RuntimeError("connection reset")

    db._select("SELECT 1", ())
    opened[0].cursor = exploding_cursor
    with pytest.raises(VisitDatabaseError):
        db._select("SELECT 1", ())
    # With one slot, a leaked permit would make this wait out the connect
    # timeout and raise instead of answering.
    assert db._select("SELECT 1", ()) == [(1,)]


def test_a_recently_used_connection_is_not_pinged():
    db, opened, clock = pooled(visit_db_pool_idle_ping_s=30)
    db._select("SELECT 1", ())
    clock.now += 5
    db._select("SELECT 1", ())
    assert opened[0].pings == 0


def test_an_idle_connection_is_pinged_before_it_is_handed_out():
    db, opened, clock = pooled(visit_db_pool_idle_ping_s=30)
    db._select("SELECT 1", ())
    clock.now += 31
    db._select("SELECT 1", ())
    assert opened[0].pings == 1
    assert len(opened) == 1


def test_an_idle_connection_that_fails_its_ping_is_replaced():
    db, opened, clock = pooled(visit_db_pool_idle_ping_s=30)
    db._select("SELECT 1", ())
    opened[0].alive = False
    clock.now += 31
    assert db._select("SELECT 1", ()) == [(1,)]
    assert opened[0].closed
    assert len(opened) == 2


def test_an_old_connection_is_replaced_without_being_pinged():
    db, opened, clock = pooled(visit_db_pool_max_age_s=600, visit_db_pool_idle_ping_s=30)
    db._select("SELECT 1", ())
    clock.now += 601
    db._select("SELECT 1", ())
    assert opened[0].closed
    assert opened[0].pings == 0
    assert len(opened) == 2


def test_close_closes_every_idle_connection():
    db, opened, _ = pooled()
    db._select("SELECT 1", ())
    db.close()
    assert opened[0].closed


def test_each_query_is_counted_for_the_request_it_runs_in():
    db, _, _ = pooled()
    token = query_count.start()
    try:
        db._select("SELECT 1", ())
        db._select("SELECT 1", ())
        assert query_count.current()["crm"] == 2
    finally:
        query_count.stop(token)


def test_a_query_outside_any_request_is_not_counted_and_does_not_fail():
    db, _, _ = pooled()
    assert query_count.current() is None
    assert db._select("SELECT 1", ()) == [(1,)]


def test_every_crm_read_sees_what_was_committed_since_the_connection_opened(monkeypatch):
    # InnoDB's REPEATABLE READ pins a non-autocommit connection to the snapshot of
    # its first SELECT. A pooled connection lives `visit_db_pool_max_age_s`, so the
    # feeder and the app's visit lookup saw a re-filed visit's previous photo for
    # up to ten minutes (2026-11-04, dh 14143679). Autocommit reads afresh each time.
    import pymysql

    seen = {}
    monkeypatch.setattr("app.core.visit_db.crm_refusal", lambda: None)
    monkeypatch.setattr(pymysql, "connect", lambda **kwargs: seen.update(kwargs) or object())
    VisitDatabase(settings=settings_with())._connect()
    assert seen["autocommit"] is True

"""The one connection pool the record, stage and CRM stores share.

No database here: the opener hands out fakes, and the clock is a number the
test moves.
"""
import threading

import pytest

from app.core.db_pool import ConnectionPool


class Exhausted(RuntimeError):
    pass


class Fake:
    def __init__(self, number):
        self.number = number
        self.closed = False
        self.alive = True
        self.probes = 0

    def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def pool(size=2, *, max_idle_s=30.0, max_age_s=None, wait_s=0.2, **kwargs):
    opened = []

    def open_one():
        connection = Fake(len(opened))
        opened.append(connection)
        return connection

    def is_alive(connection):
        connection.probes += 1
        if connection.alive == "raise":
            raise ConnectionError("server has gone away")
        return connection.alive

    clock = Clock()
    made = ConnectionPool(
        open_one, size, max_idle_s=max_idle_s, max_age_s=max_age_s, is_alive=is_alive,
        exhausted=lambda: Exhausted("Every connection is in use"), wait_s=wait_s,
        clock=clock, **kwargs,
    )
    return made, opened, clock


def test_lends_most_recent_first():
    made, opened, clock = pool(size=2)
    with made.borrow() as first:
        with made.borrow() as second:
            pass
        clock.now += 1
    # `first` went back last, so it is the one lent next.
    with made.borrow() as again:
        assert again is first
    assert len(opened) == 2
    assert made.idle == 2 and made.size == 2


def test_never_lends_more_than_size():
    made, opened, _ = pool(size=2, wait_s=0.2)
    held = threading.Event()
    done = threading.Event()

    def hold_two():
        with made.borrow(), made.borrow():
            held.set()
            done.wait(5)

    thread = threading.Thread(target=hold_two, daemon=True)
    thread.start()
    assert held.wait(5)
    try:
        with pytest.raises(Exhausted, match="Every connection is in use"):
            with made.borrow():
                pass
        assert len(opened) == 2
    finally:
        done.set()
        thread.join(5)
    # Both came back, so the pool lends again.
    with made.borrow():
        pass


def test_a_connection_that_raised_is_closed_and_frees_its_slot():
    made, opened, _ = pool(size=1)
    with pytest.raises(ValueError):
        with made.borrow() as broken:
            raise ValueError("statement blew up")
    assert broken.closed
    assert made.idle == 0
    with made.borrow() as next_one:
        assert next_one is not broken
    with pytest.raises(KeyboardInterrupt):
        with made.borrow():
            raise KeyboardInterrupt
    with made.borrow():
        pass


def test_an_open_that_fails_frees_its_slot():
    calls = []

    def refuse():
        calls.append(1)
        raise Exhausted("server is down")

    made = ConnectionPool(refuse, 1, max_idle_s=30.0, max_age_s=None,
                          is_alive=lambda c: True, exhausted=lambda: RuntimeError("full"),
                          wait_s=0.2)
    for _ in range(3):
        with pytest.raises(Exhausted, match="server is down"):
            with made.borrow():
                pass
    assert len(calls) == 3


def test_an_idle_connection_is_probed_and_replaced_when_dead():
    made, opened, clock = pool(size=1, max_idle_s=30.0)
    with made.borrow() as first:
        pass
    clock.now += 5
    with made.borrow() as same:
        assert same is first
    assert first.probes == 0, "a connection used a moment ago is not probed"

    clock.now += 31
    with made.borrow() as same:
        assert same is first
    assert first.probes == 1

    first.alive = False
    clock.now += 31
    with made.borrow() as replaced:
        assert replaced is not first
    assert first.closed
    assert len(opened) == 2


def test_a_probe_that_raises_counts_as_dead():
    made, opened, clock = pool(size=1)
    with made.borrow() as first:
        pass
    first.alive = "raise"
    clock.now += 31
    with made.borrow() as replaced:
        assert replaced is not first
    assert first.closed


def test_a_closed_connection_is_replaced_without_a_probe():
    made, opened, _ = pool(size=1, is_closed=lambda c: c.closed)
    with made.borrow() as first:
        pass
    first.close()
    with made.borrow() as replaced:
        assert replaced is not first
    assert first.probes == 0


def test_max_age_retires_an_old_connection():
    made, opened, clock = pool(size=1, max_age_s=600.0, max_idle_s=300.0)
    with made.borrow() as first:
        pass
    # Used every few minutes, so never idle, but opened long ago.
    for _ in range(2):
        clock.now += 200
        with made.borrow() as same:
            assert same is first
    clock.now += 201
    with made.borrow() as replaced:
        assert replaced is not first
    assert first.closed
    assert first.probes == 0, "an old connection is retired without a probe"


def test_no_max_age_keeps_a_connection_forever():
    made, opened, clock = pool(size=1, max_age_s=None, max_idle_s=1e9)
    with made.borrow() as first:
        pass
    clock.now += 1e6
    with made.borrow() as same:
        assert same is first


def test_close_closes_idle_only():
    made, opened, _ = pool(size=2)
    with made.borrow() as idle_one:
        pass
    with made.borrow() as held:
        assert held is idle_one
        with made.borrow() as other:
            pass
        made.close()
        assert idle_one is held and not held.closed, "a lent connection is the caller's"
        assert other.closed
        assert made.idle == 0
    assert made.idle == 1


def test_on_wait_hears_how_long_each_borrow_waited():
    waits = []
    made, _, _ = pool(size=1, on_wait=waits.append)
    with made.borrow():
        pass
    assert len(waits) == 1 and waits[0] == 0.0


# --- the three stores, each on this pool --------------------------------------


class StoreConnection:
    """Enough of a psycopg and a pymysql connection for every store's path."""

    def __init__(self):
        self.closed = False
        self.fail = False

    def execute(self, _sql, _params=None):
        return self

    def ping(self, reconnect=False):
        return True

    def cursor(self):
        connection = self

        class Cursor:
            lastrowid = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, _sql, _params=None):
                if connection.fail:
                    raise RuntimeError("connection reset")
                return 1

            def fetchall(self):
                return [(1,)]

        return Cursor()

    def commit(self):
        pass

    def close(self):
        self.closed = True


def _store(kind, monkeypatch):
    """(store, run one query through its public path, its error type)."""
    from app.config import Settings

    if kind == "record":
        from app.core.record_db import RecordDatabase, RecordDatabaseError

        db = RecordDatabase(Settings(record_db_host="db.example.com", record_db_pool_size=1,
                                     record_db_connect_timeout=1))
        run, error = (lambda: db.select("SELECT 1")), RecordDatabaseError
    elif kind == "stage":
        from app.core.stage_db import StageDatabase, StageDatabaseError

        db = StageDatabase(Settings(record_db_host="db.example.com", stage_db_host="db.example.com",
                                    stage_db_pool_size=1, record_db_connect_timeout=1))
        run, error = (lambda: db.select("SELECT 1")), StageDatabaseError
    else:
        from app.core.visit_db import VisitDatabase, VisitDatabaseError
        from tests.test_visit_db import settings_with

        db = VisitDatabase(settings=settings_with(visit_db_pool_size=1, db_connect_timeout=1))
        run, error = (lambda: db._select("SELECT 1", ())), VisitDatabaseError
    opened = []

    def connect():
        opened.append(StoreConnection())
        return opened[-1]

    monkeypatch.setattr(db, "_connect", connect)
    return db, run, error, opened


@pytest.mark.parametrize("kind", ["record", "stage", "crm"])
def test_each_store_never_lends_more_than_its_size(kind, monkeypatch):
    db, run, error, opened = _store(kind, monkeypatch)
    assert db._pool.size == 1
    with db._pool.borrow():
        with pytest.raises(error, match="Every connection is in use"):
            run()
    assert len(opened) == 1
    run()
    assert db._pool.idle == 1


@pytest.mark.parametrize("kind", ["record", "stage", "crm"])
def test_each_store_closes_a_connection_that_raised_and_frees_its_slot(kind, monkeypatch):
    db, run, error, opened = _store(kind, monkeypatch)
    run()
    opened[0].fail = True
    with pytest.raises(error, match="failed"):
        run()
    assert opened[0].closed
    assert db._pool.idle == 0
    run()
    assert len(opened) == 2 and db._pool.idle == 1


def test_the_stage_store_has_a_pool_size_of_its_own():
    """It read `record_db_pool_size`, so raising the record pool for the lanes
    doubled the connections each process holds on the shared Postgres."""
    from app.config import Settings
    from app.core.stage_db import StageDatabase

    assert Settings.model_fields["stage_db_pool_size"].default == 3
    db = StageDatabase(Settings(record_db_host="db.example.com", stage_db_host="db.example.com",
                                record_db_pool_size=10, stage_db_pool_size=2))
    assert db._pool.size == 2

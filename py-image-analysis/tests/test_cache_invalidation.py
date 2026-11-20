"""Every write through the database layer clears what it made stale.

The rule the cache rests on: a count read after our own process wrote the table
it counts is never the old count. It holds because the clearing happens in
`RecordDatabase` itself, for every statement, rather than in each store.
"""
from contextlib import contextmanager

import pytest

from app.config import Settings
from app.core import cache
from app.core.record_db import RecordDatabase, written_table


class Cursor:
    rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        return self

    def executemany(self, sql, rows):
        return self

    def fetchall(self):
        return []


class Connection:
    closed = False

    def cursor(self):
        return Cursor()

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=None):
        return self

    def close(self):
        self.closed = True


@pytest.fixture
def cleared(monkeypatch):
    calls = []
    monkeypatch.setattr(cache, "invalidate_tables", lambda tables: calls.append(set(tables)))
    return calls


@pytest.fixture
def database(monkeypatch):
    db = RecordDatabase(Settings(record_db_host="db.example.com", record_db_pool_size=1,
                                 record_db_connect_timeout=1))
    monkeypatch.setattr(db, "_connect", Connection)
    return db


@pytest.mark.parametrize("sql,table", [
    ("INSERT INTO image_comparisons (a) VALUES (%s)", "image_comparisons"),
    ("  update image_intake SET x = 1", "image_intake"),
    ('DELETE FROM "image_workflow" WHERE image_id = %s', "image_workflow"),
    ("TRUNCATE TABLE image_pipeline", "image_pipeline"),
    ("SELECT * FROM image_comparisons", None),
    ("CREATE TABLE IF NOT EXISTS crm_dealers (dealer_id TEXT)", None),
])
def test_the_table_is_read_off_the_statement(sql, table):
    assert written_table(sql) == table


def test_a_write_clears_its_table(database, cleared):
    database.execute("INSERT INTO image_comparisons (a) VALUES (%s)", (1,))
    assert cleared == [{"image_comparisons"}]


def test_a_bulk_write_clears_its_table(database, cleared):
    database.execute_many("INSERT INTO image_matches (a) VALUES (%s)", [(1,), (2,)])
    assert cleared == [{"image_matches"}]


def test_a_read_clears_nothing(database, cleared):
    database.select("SELECT * FROM image_comparisons")
    assert cleared == []


def test_a_transaction_clears_every_table_it_wrote_once_it_committed(database, cleared):
    with database.transaction() as cursor:
        cursor.execute("INSERT INTO image_intake (a) VALUES (%s)", (1,))
        cursor.execute("UPDATE image_pipeline SET state = %s", ("x",))
        cursor.execute("SELECT 1")
        assert cleared == [], "nothing is cleared before the commit"
    assert cleared == [{"image_intake", "image_pipeline"}]


def test_a_failed_transaction_clears_nothing(database, cleared):
    with pytest.raises(Exception):
        with database.transaction() as cursor:
            cursor.execute("INSERT INTO image_intake (a) VALUES (%s)", (1,))
            raise RuntimeError("rolled back")
    assert cleared == []


def test_each_table_clears_its_own_areas_and_stats(monkeypatch):
    seen = []
    monkeypatch.setattr(cache, "invalidate", lambda *prefixes: seen.append(set(prefixes)))
    cache.invalidate_tables({"image_comparisons", "image_workflow"})
    assert seen == [{"compare:", "pipeline:", "stats:"}]

"""Tests for the visit database reader.

Two things are worth pinning down here and the rest is plumbing: that the query
selects one column and only one, and that a table or column name coming out of
configuration cannot carry SQL with it. Nothing in this file opens a socket --
`_connect` is replaced with a fake cursor that records the statement it was
handed.
"""
from datetime import date

import pytest

from app.config import get_settings
from app.core.visit_db import (
    VisitDatabase,
    VisitDatabaseError,
    get_visit_db,
    reset_visit_db,
    window_date,
)


def settings_with(**overrides):
    base = {
        "db_host": "db.example.invalid",
        "db_port": 3308,
        "db_user": "reader",
        "db_password": "secret",
        "db_name": "visits",
        "db_table": "dealerhistory",
        "db_url_column": "selfieimage_s3",
        "db_order_column": "entry_timestamp",
    }
    base.update(overrides)
    return get_settings().model_copy(update=base)


class FakeCursor:
    def __init__(self, rows, recorder):
        self.rows = rows
        self.recorder = recorder

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        self.recorder.append((sql, params))

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, rows, recorder):
        self.rows = rows
        self.recorder = recorder
        self.closed = False

    def cursor(self):
        return FakeCursor(self.rows, self.recorder)

    def close(self):
        self.closed = True


def db_with_rows(rows, **overrides):
    """A VisitDatabase whose every query returns `rows`."""
    db = VisitDatabase(settings=settings_with(**overrides))
    statements = []
    connections = []

    def connect():
        connection = FakeConnection(rows, statements)
        connections.append(connection)
        return connection

    db._connect = connect
    return db, statements, connections


# --- what it reads ------------------------------------------------------------


def test_selects_the_url_column_and_nothing_else():
    """The row carries latitude, dealer and timestamp. None of them are asked for."""
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)])
    db.latest_urls(5)

    sql, params = statements[0]
    assert sql.startswith("SELECT `selfieimage_s3` FROM `dealerhistory`")
    assert params == (5,)
    for column in ("latitude", "longitude", "dealer_id", "post_user", "dh_id"):
        assert column not in sql


def test_orders_by_the_order_column_without_selecting_it():
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)])
    db.latest_urls(3)

    sql, _ = statements[0]
    assert "ORDER BY `entry_timestamp` DESC" in sql
    # Named in ORDER BY, absent from the projection.
    assert sql.index("ORDER BY") > sql.index("FROM")
    assert "SELECT `entry_timestamp`" not in sql


def test_skips_null_and_empty_links_in_sql():
    db, statements, _ = db_with_rows([])
    db.latest_urls(1)

    sql, _ = statements[0]
    assert "`selfieimage_s3` IS NOT NULL AND `selfieimage_s3` <> ''" in sql


def test_returns_the_links_in_the_order_the_database_gave_them():
    rows = [("https://example.invalid/c.png",), ("https://example.invalid/b.png",)]
    db, _, _ = db_with_rows(rows)
    assert db.latest_urls(2) == [
        "https://example.invalid/c.png",
        "https://example.invalid/b.png",
    ]


def test_drops_duplicate_links_keeping_the_first():
    """The same photograph linked twice is one picture, so it is ingested once."""
    rows = [("https://example.invalid/a.png",)] * 3 + [("https://example.invalid/b.png",)]
    db, _, _ = db_with_rows(rows)
    assert db.latest_urls(4) == ["https://example.invalid/a.png", "https://example.invalid/b.png"]


def test_a_short_list_is_not_padded_out():
    """Returning fewer than asked for is the honest answer; a second query is not."""
    rows = [("https://example.invalid/a.png",)] * 5
    db, statements, _ = db_with_rows(rows)
    assert len(db.latest_urls(5)) == 1
    assert len(statements) == 1


def test_blank_and_whitespace_rows_are_dropped():
    rows = [("  ",), ("",), (None,), (" https://example.invalid/a.png ",)]
    db, _, _ = db_with_rows(rows)
    assert db.latest_urls(4) == ["https://example.invalid/a.png"]


def test_a_zero_or_negative_limit_asks_nothing():
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)])
    assert db.latest_urls(0) == []
    assert db.latest_urls(-1) == []
    assert statements == []


def test_count_reports_rows_that_hold_a_link():
    db, statements, _ = db_with_rows([(2_552_790,)])
    assert db.count() == 2_552_790
    assert "COUNT(*)" in statements[0][0]


# --- how it fails -------------------------------------------------------------


def test_the_connection_is_closed_even_when_the_query_raises():
    db = VisitDatabase(settings=settings_with())
    connection = FakeConnection([], [])

    def exploding_cursor():
        raise RuntimeError("connection reset")

    connection.cursor = exploding_cursor
    db._connect = lambda: connection

    with pytest.raises(VisitDatabaseError, match="Query failed"):
        db.latest_urls(1)
    assert connection.closed


def test_no_db_host_is_a_clear_refusal_rather_than_a_connection_error():
    with pytest.raises(VisitDatabaseError, match="DB_HOST"):
        VisitDatabase(settings=settings_with(db_host=None))


@pytest.mark.parametrize(
    "field,value",
    [
        ("db_table", "dealerhistory; DROP TABLE users"),
        ("db_table", "deal`erhistory"),
        ("db_url_column", "selfieimage_s3, latitude"),
        ("db_order_column", "entry_timestamp) --"),
        ("db_name", "visits`"),
        ("db_table", ""),
    ],
)
def test_an_identifier_that_could_carry_sql_is_refused_not_quoted(field, value):
    """These cannot be bound as parameters, so they are validated instead."""
    with pytest.raises(VisitDatabaseError, match="bare SQL identifier"):
        VisitDatabase(settings=settings_with(**{field: value}))


# --- the singleton ------------------------------------------------------------


def test_reset_drops_the_cached_handle(monkeypatch):
    monkeypatch.setattr("app.core.visit_db.get_settings", settings_with)
    reset_visit_db()
    try:
        first = get_visit_db()
        assert get_visit_db() is first
        reset_visit_db()
        assert get_visit_db() is not first
    finally:
        reset_visit_db()


# --- the window ---------------------------------------------------------------


def test_no_window_is_the_whole_table():
    """The three filters are optional, and omitting them adds no predicate."""
    db, statements, _ = db_with_rows([(7,)])
    db.count()

    sql, params = statements[0]
    assert "entry_timestamp" not in sql
    assert "post_user" not in sql
    assert params == ()


def test_a_date_window_binds_its_values_and_names_only_the_order_column():
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)])
    db.latest_urls(10, date_from="2026-08-01", date_to="2026-08-07")

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert "`entry_timestamp` < %s" in sql
    # Still one column out, whatever went into the predicate.
    assert sql.startswith("SELECT `selfieimage_s3` FROM `dealerhistory`")
    assert params == (date(2026, 8, 1), date(2026, 8, 8), 10)


def test_the_closing_day_is_included_whole():
    """`< the day after` rather than `<= the day`.

    BETWEEN on a DATETIME column drops everything after midnight on the closing
    day, which for a table of timestamps is almost all of it.
    """
    db, statements, _ = db_with_rows([(3,)])
    db.count(date_to="2026-08-07")

    _, params = statements[0]
    assert params == (date(2026, 8, 8),)


def test_post_user_is_bound_never_interpolated():
    """A user id that looks like SQL is a user id that matches nothing."""
    db, statements, _ = db_with_rows([(0,)])
    db.count(post_user="' OR 1=1 --")

    sql, params = statements[0]
    assert "OR 1=1" not in sql
    assert "`post_user` = %s" in sql
    assert params == ("' OR 1=1 --",)


def test_a_blank_post_user_is_every_user_not_an_empty_one():
    db, statements, _ = db_with_rows([(0,)])
    db.count(post_user="   ")

    sql, params = statements[0]
    assert "post_user" not in sql
    assert params == ()


def test_the_user_column_is_validated_like_every_other_identifier():
    with pytest.raises(VisitDatabaseError, match="bare SQL identifier"):
        VisitDatabase(settings=settings_with(db_user_column="post_user) OR (1=1"))


@pytest.mark.parametrize("bad", ["07/08/2026", "yesterday", "2026-13-01", ""])
def test_a_date_that_is_not_a_date_is_refused(bad):
    """A typo has to be an error, not a window that silently matches nothing."""
    if bad == "":
        # Blank is "no bound", which is a different thing and is allowed.
        db, statements, _ = db_with_rows([(1,)])
        db.count(date_from=bad)
        assert "entry_timestamp" not in statements[0][0]
        return
    with pytest.raises(VisitDatabaseError, match="YYYY-MM-DD"):
        window_date(bad, "date_from")


def test_the_limit_still_counts_rows_after_the_window():
    """The window narrows which rows are eligible, not how many come back."""
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)])
    db.latest_urls(4, post_user="4482")

    sql, params = statements[0]
    assert sql.rstrip().endswith("LIMIT %s")
    assert params == ("4482", 4)

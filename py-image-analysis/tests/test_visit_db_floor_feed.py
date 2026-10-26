"""The date floor on the auto watcher's feed.

`DB_MIN_DATE` is the earliest visit this service may bring in, and every read
that SELECTS visits applies it. Two reads that feed the watcher did not: the one
that hands it the uploads after a `dh_id`, and the one that works out where "N
uploads ago" begins. Started from an old position -- by hand, or by a refill --
the watcher would then have imported visits from before the floor.

The floor is 1 April 2026: nothing filed before the current financial year is
brought in. Nothing here opens a socket; see tests/test_visit_db.py.
"""
from datetime import date

from app.config import Settings

from tests.test_visit_db import db_with_rows


def test_the_floor_in_force_is_the_first_of_april_2026():
    assert Settings.model_fields["db_min_date"].default == "2026-04-01"


def test_the_watchers_feed_never_returns_a_visit_before_the_floor():
    db, statements, _ = db_with_rows([], db_min_date="2026-04-01")
    db.new_since(100, limit=50)
    sql, params = statements[0]
    assert "`dh_id` > %s" in sql
    assert "`entry_timestamp` >= %s" in sql
    assert params == (100, date(2026, 4, 1), date(2026, 4, 1), 50)


def test_the_feed_with_no_floor_is_unchanged():
    db, statements, _ = db_with_rows([], db_min_date="")
    db.new_since(100, limit=50)
    sql, params = statements[0]
    assert "entry_timestamp` >=" not in sql
    assert params == (100, 50)


def test_counting_uploads_back_stops_at_the_floor():
    db, statements, _ = db_with_rows([(14050000,)], db_min_date="2026-04-01")
    assert db.dh_id_back(500) == 14050000
    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert params == (date(2026, 4, 1), date(2026, 4, 1), 500)

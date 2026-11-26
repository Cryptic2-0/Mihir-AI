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
        # Off unless a test is about it, so every other test asserts the SQL it
        # is actually about rather than that plus a clause it never mentions.
        # The floor has its own block below.
        "db_min_date": "",
        # The same, for the same reason: the account filter adds an EXISTS to
        # nearly every read, and a test about the URL column or about binding a
        # post_user should not have to know that. The tests that ARE about it set
        # it themselves -- see the account-kind block at the end of this file.
        "account_type_id": 0,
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


# --- the area search's two reads ----------------------------------------------


def _visit_row(url, lat, lon, dealer="D1"):
    """One row in the eight-column order the area reads select."""
    return (url, "2026-08-01", "2026-08-01 10:00:00", lat, lon, dealer, "U1", "Kolkata")


def _linked_visit_row(url, lat, lon, dealer="D1", dh_id=1):
    """The same eight, plus the row's own key.

    `details_for_urls` selects one column more than the area reads do: the
    intake record keeps `dh_id` as its link back to the CRM row, so the lookup
    that resolves a link has to bring it back. A fixture is per-query and not
    per-table for exactly this reason -- a row wider than its own SELECT would
    let a missing column pass.
    """
    return _visit_row(url, lat, lon, dealer) + (dh_id,)


def test_fixes_for_dealer_filters_on_the_dealer_column_by_parameter():
    """A dealer number is a bound value, never interpolated: `' OR 1=1 --` is a
    dealer id that matches nothing, which is the right answer to it."""
    db, statements, _ = db_with_rows([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.fixes_for_dealer("' OR 1=1 --")

    sql, params = statements[0]
    assert "WHERE `dealer_id` = %s" in sql
    assert params == ("' OR 1=1 --",)
    assert "OR 1=1" not in sql


def test_fixes_for_dealer_reads_the_columns_that_place_a_visit():
    db, statements, _ = db_with_rows([_visit_row("https://x/a.png", "22.5", "88.3")])
    found = db.fixes_for_dealer("D1")

    sql, _ = statements[0]
    for column in ("selfieimage_s3", "latitude", "longitude", "dealer_id", "post_user"):
        assert f"`{column}`" in sql
    # Newest first, so "the dealer's most recent indexed selfie" is the first hit.
    assert "ORDER BY `entry_timestamp` DESC" in sql
    assert len(found) == 1
    assert found[0].latitude == 22.5
    assert found[0].has_fix


def test_fixes_for_dealer_skips_rows_with_no_link():
    db, statements, _ = db_with_rows([_visit_row("", "22.5", "88.3")])
    assert db.fixes_for_dealer("D1") == []
    assert "`selfieimage_s3` IS NOT NULL" in statements[0][0]


def test_a_blank_dealer_is_refused():
    db, _, _ = db_with_rows([])
    with pytest.raises(VisitDatabaseError, match="Supply a dealer number"):
        db.fixes_for_dealer("   ")


def test_the_bounding_box_casts_before_it_compares():
    """The columns are `varchar(25)`, so an uncast BETWEEN is a *string*
    comparison -- under which '8.9' is greater than '22.1' and a box across a
    digit boundary returns the wrong rows entirely."""
    db, statements, _ = db_with_rows([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.visits_in_box(22.4, 22.6, 88.2, 88.4)

    sql, params = statements[0]
    assert "CAST(`latitude` AS DECIMAL(12,8)) BETWEEN %s AND %s" in sql
    assert "CAST(`longitude` AS DECIMAL(12,8)) BETWEEN %s AND %s" in sql
    assert params == (22.4, 22.6, 88.2, 88.4)


def test_the_bounding_box_bounds_its_own_row_count():
    db, statements, _ = db_with_rows([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.visits_in_box(22.4, 22.6, 88.2, 88.4, limit=5000)

    sql, params = statements[0]
    assert sql.rstrip().endswith("LIMIT %s")
    assert params[-1] == 5000


def test_a_row_at_zero_zero_has_no_fix():
    """0,0 is the Gulf of Guinea and is what a handset with no fix writes."""
    db, _, _ = db_with_rows([_visit_row("https://x/a.png", "0", "0")])
    found = db.visits_in_box(-1, 1, -1, 1)
    assert found[0].has_fix is False


# --- the June-2025 floor ------------------------------------------------------
#
# `DB_MIN_DATE` is not the ingest window with a different name. The window is
# what a reviewer typed and can widen; the floor is what this service is allowed
# to look at at all, so it is added to every read that *selects* rows and cannot
# be argued out of by a date field. `dealerhistory` reaches back to 2022 and
# those rows are a different corpus.


def floored(rows, floor="2025-06-01", **overrides):
    return db_with_rows(rows, db_min_date=floor, **overrides)


def test_the_floor_bounds_the_ingest_window():
    db, statements, _ = floored([("https://x/a.png",)])
    db.latest_urls(5)

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert date(2025, 6, 1) in params


def test_a_date_from_below_the_floor_is_raised_to_it_not_refused():
    """The reviewer asked for everything from January. Everything this service
    looks at starts in June, and that is the honest answer to it."""
    db, statements, _ = floored([("https://x/a.png",)])
    db.latest_urls(5, date_from="2025-01-01")

    _, params = statements[0]
    assert date(2025, 1, 1) not in params
    assert date(2025, 6, 1) in params


def test_a_date_from_above_the_floor_is_left_alone():
    db, statements, _ = floored([("https://x/a.png",)])
    db.latest_urls(5, date_from="2025-09-01")

    _, params = statements[0]
    assert date(2025, 9, 1) in params
    assert date(2025, 6, 1) not in params


def test_the_floor_bounds_a_dealers_own_visits():
    db, statements, _ = floored([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.fixes_for_dealer("D1")

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert params == ("D1", date(2025, 6, 1), date(2025, 6, 1))


def test_the_floor_bounds_the_bounding_box():
    db, statements, _ = floored([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.visits_in_box(22.4, 22.6, 88.2, 88.4)

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert params == (22.4, 22.6, 88.2, 88.4, date(2025, 6, 1), date(2025, 6, 1))


def test_the_floor_bounds_the_visit_date_as_well_as_the_filing_time():
    """The stage CRM rewrote `entry_timestamp` on 2026-10-13: visits from 2023
    now read as filed that afternoon, so a floor on the filing time alone let
    them back in. A visit is inside the floor only when its own date is too."""
    db, statements, _ = floored([_visit_row("https://x/a.png", "22.5", "88.3")])
    db.visits_in_box(22.4, 22.6, 88.2, 88.4)

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert "`date` >= %s" in sql
    assert params == (22.4, 22.6, 88.2, 88.4, date(2025, 6, 1), date(2025, 6, 1))


def test_the_floor_does_not_touch_a_lookup_by_link():
    """`details_for_urls` reads the visit behind links already chosen. Filtering
    it would strip the date and distance off a match rather than narrow it."""
    db, statements, _ = floored([_linked_visit_row("https://x/a.png", "22.5", "88.3")])
    db.details_for_urls(["https://x/a.png"])

    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" not in sql
    assert params == ("https://x/a.png",)


def test_a_malformed_floor_is_refused_at_construction():
    with pytest.raises(VisitDatabaseError, match="DB_MIN_DATE"):
        VisitDatabase(settings=settings_with(db_min_date="June 2025"))


def test_a_blank_floor_disables_it():
    db, statements, _ = db_with_rows([("https://x/a.png",)], db_min_date="")
    db.latest_urls(5)
    assert "`entry_timestamp` >= %s" not in statements[0][0]


# --- the dealer master --------------------------------------------------------


def test_dealer_types_are_what_a_dealer_is_not_how_the_account_stands():
    """`account_type_tbl` — Dealer, Mason/Contractor, IHB Owner. Not
    `dealer_master.dealer_type`, which is Active/Dormant/Rejected."""
    db, statements, _ = floored([(10, "IHB OWNER", "IHB", 350561), (4, "Mason/Contractor", "MSN", 84884)])
    found = db.dealer_types()

    sql, _ = statements[0]
    assert "FROM `account_type_tbl` a" in sql
    assert "JOIN `dealer_master` m" in sql
    assert "m.`account_type_id` = a.`account_type_id`" in sql
    assert "dealer_type" not in sql
    assert [(t.account_type_id, t.account_title, t.dealers) for t in found] == [
        (10, "IHB OWNER", 350561), (4, "Mason/Contractor", 84884)
    ]


def test_a_type_no_dealer_holds_is_not_offered():
    """The table lists eighteen types and six have no dealers. A choice that can
    only ever return nothing is worse than no choice, so the join drops them."""
    db, statements, _ = floored([])
    db.dealer_types()
    assert "LEFT JOIN" not in statements[0][0]


def test_dealers_of_type_offers_only_dealers_with_a_photograph_to_search():
    """The master holds 350,000 IHB Owners. Offering one with no visits means
    the screen suggests a choice the search then refuses."""
    db, statements, _ = floored([(52830, "M/S DHOODHNATH GUPTA", "803881")])
    found = db.dealers_of_type(4)

    sql, params = statements[0]
    assert "m.`account_type_id` = %s" in sql
    assert "EXISTS (SELECT 1 FROM `dealerhistory` h" in sql
    assert "h.`dealer_id` = m.`dealer_id`" in sql
    assert "h.`selfieimage_s3` IS NOT NULL" in sql
    # The floor applies inside the EXISTS too: a dealer whose only visits are
    # from 2022 has nothing this service will search.
    assert "h.`entry_timestamp` >= %s" in sql
    assert "h.`date` >= %s" in sql
    assert params == (4, date(2025, 6, 1), date(2025, 6, 1), 200)
    assert found[0].dealer_id == "52830"
    assert found[0].dealer_name == "M/S DHOODHNATH GUPTA"


def test_a_search_narrows_by_dealer_number_and_by_nothing_else():
    """One box, one field. Matching the code and the name too meant typing "33"
    offered 233107804, whose number does not start 33 -- which reads as a broken
    filter rather than a wider one."""
    db, statements, _ = floored([])
    db.dealers_of_type(4, "52", limit=20)

    sql, params = statements[0]
    assert sql.count("LIKE %s") == 1
    assert "`dealer_id` AS CHAR) LIKE %s" in sql
    assert "`dealer_code` LIKE" not in sql
    assert "`dealer_name` LIKE" not in sql
    # A prefix, so 52 and 52830 match and 10521 does not.
    assert params[1] == "52%"
    assert params[-1] == 20


def test_a_wildcard_typed_into_the_search_is_a_character_not_a_wildcard():
    """`50%` is a search for those three characters. Unescaped it would be a
    search for everything starting `50`, which is not what was asked."""
    db, statements, _ = floored([])
    db.dealers_of_type(4, "50%_x")

    _, params = statements[0]
    assert params[1] == r"50\%\_x%"


def test_a_type_that_is_not_an_id_is_refused_rather_than_interpolated():
    db, _, _ = floored([])
    with pytest.raises(VisitDatabaseError, match="account_type_tbl"):
        db.dealers_of_type("4 OR 1=1 --")


@pytest.mark.parametrize(
    "field",
    [
        "db_master_table",
        "db_master_dealer_column",
        "db_master_account_type_column",
        "db_account_type_table",
        "db_account_type_title_column",
    ],
)
def test_a_master_identifier_that_could_carry_sql_is_refused(field):
    with pytest.raises(VisitDatabaseError, match="bare SQL identifier"):
        VisitDatabase(settings=settings_with(**{field: "dealer_master; DROP TABLE users"}))


# --- the visits of one site ---------------------------------------------------
#
# `site_visits` is the second read of `dealerhistory` and it reads twelve columns
# where `fixes_for_dealer` reads eight. The four extra ones are the point, so
# they are what these tests assert on.


SITE_ROW = (
    "https://example.invalid/a.png",   # selfieimage_s3
    date(2026, 8, 18),                 # date
    "2026-08-18 09:00:00",             # entry_timestamp
    "26.015341",                       # latitude
    "89.970726",                       # longitude
    "233150871",                       # dealer_id
    "3172",                            # post_user
    "Guwahati",                        # location
    14035174,                          # dh_id
    "Visit",                           # visit_call
    2,                                 # selfie_status
    "<b>Discussion:&nbsp;</b>No Of Running Sites(3)",   # remarks
)


def test_site_visits_reads_the_four_columns_a_progress_reading_needs():
    db, statements, _ = db_with_rows([SITE_ROW])
    found = db.site_visits("233150871")

    sql, params = statements[0]
    for column in ("dh_id", "visit_call", "selfie_status", "remarks"):
        assert f"`{column}`" in sql, f"{column} is not selected"
    assert params == ("233150871",)

    assert len(found) == 1
    visit = found[0]
    assert visit.dh_id == 14035174
    assert visit.visit_call == "Visit"
    assert visit.selfie_status == 2
    assert visit.selfie_rejected is True
    assert visit.declared_running_sites == 3


def test_site_visits_filters_on_the_dealer_column_by_parameter():
    db, statements, _ = db_with_rows([])
    db.site_visits("233150871 OR 1=1 --")
    sql, params = statements[0]
    assert "`dealer_id` = %s" in sql
    assert params == ("233150871 OR 1=1 --",)


def test_site_visits_keeps_a_visit_that_carries_no_photograph():
    """A visit logged without a selfie still dates the account's activity.

    Dropping it here would make a site look as though nobody had been for a
    month. `fixes_for_dealer` drops them; this deliberately does not.
    """
    row = ("", date(2026, 8, 1), "2026-08-01 09:00:00", "26.0", "89.9",
           "D1", "U1", "here", 1, "Call", 0, "")
    db, _, _ = db_with_rows([row])
    found = db.site_visits("D1")
    assert len(found) == 1
    assert found[0].source_url == ""


def test_site_visits_orders_newest_first_and_breaks_ties_on_the_key():
    db, statements, _ = db_with_rows([])
    db.site_visits("D1")
    sql, _ = statements[0]
    assert "ORDER BY `entry_timestamp` DESC, `dh_id` DESC" in sql


def test_site_visits_binds_its_window_and_includes_the_closing_day_whole():
    db, statements, _ = db_with_rows([])
    db.site_visits("D1", date_from="2026-06-01", date_to="2026-08-31")
    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert "`entry_timestamp` < %s" in sql
    assert params == ("D1", date(2026, 6, 1), date(2026, 9, 1))


def test_the_floor_bounds_a_site_read_and_raises_a_lower_date_to_it():
    db, statements, _ = db_with_rows([], db_min_date="2025-06-01")
    db.site_visits("D1", date_from="2024-01-01")
    _, params = statements[0]
    # The two floor clauses and the raised window, all bound, none below the floor.
    assert params == ("D1", date(2025, 6, 1), date(2025, 6, 1), date(2025, 6, 1))


def test_a_blank_dealer_is_refused_by_the_site_read_too():
    db, _, _ = db_with_rows([])
    with pytest.raises(VisitDatabaseError, match="dealer number"):
        db.site_visits("   ")


# --- watching for new rows -----------------------------------------------------


def test_new_since_filters_on_the_key_and_orders_ascending():
    db, statements, _ = db_with_rows([])
    db.new_since(14035174, limit=100)
    sql, params = statements[0]
    assert "`dh_id` > %s" in sql
    assert "ORDER BY `dh_id` ASC" in sql
    assert "LIMIT %s" in sql
    assert params == (14035174, 100)


def test_filed_between_closes_the_range_and_keeps_the_link_rule():
    """The feeder's look-back: the stretch it already passed, photographs only."""
    db, statements, _ = db_with_rows([])
    db.filed_between(100, 600, limit=500)
    sql, params = statements[0]
    assert "`dh_id` > %s AND `dh_id` <= %s" in sql
    assert "`selfieimage_s3` <> ''" in sql
    assert "ORDER BY `dh_id` ASC" in sql
    assert params == (100, 600, 500)


def test_new_since_only_counts_rows_that_carry_a_link():
    db, statements, _ = db_with_rows([])
    db.new_since(0)
    sql, _ = statements[0]
    assert "`selfieimage_s3` IS NOT NULL" in sql
    assert "`selfieimage_s3` <> ''" in sql


def test_new_since_applies_the_date_floor():
    """The watcher ingests every row this returns, and its watermark can be set
    back -- to 0 here, which is the whole table since 2022. So the floor is
    applied: a row that just arrived cannot be behind DB_MIN_DATE, but a row
    reached by walking forward from an old watermark can."""
    db, statements, _ = db_with_rows([], db_min_date="2026-04-01")
    db.new_since(0)
    sql, params = statements[0]
    assert "`entry_timestamp` >= %s" in sql
    assert params == (0, date(2026, 4, 1), date(2026, 4, 1), 500)


def test_new_since_reads_the_twelve_site_visit_columns():
    db, _, _ = db_with_rows([SITE_ROW])
    found = db.new_since(0)
    assert len(found) == 1
    visit = found[0]
    assert visit.dh_id == 14035174
    assert visit.dealer_id == "233150871"
    assert visit.source_url == "https://example.invalid/a.png"


def test_latest_dh_id_reads_the_max():
    db, statements, _ = db_with_rows([(14035174,)])
    assert db.latest_dh_id() == 14035174
    sql, _ = statements[0]
    assert sql == "SELECT MAX(`dh_id`) FROM `dealerhistory`"


def test_latest_dh_id_is_none_on_an_empty_table():
    db, _, _ = db_with_rows([(None,)])
    assert db.latest_dh_id() is None


# --- the dealer master --------------------------------------------------------


PROFILE_ROW = (
    "233150871",          # dealer_id
    "REZZAK",             # dealer_name
    "DLR001",             # dealer_code
    10,                   # account_type_id
    "IHB OWNER",          # account_title
    "Inactive",           # dealer_type
    "26.015341",          # latitude
    "89.970726",          # longitude
    "Barpeta Road",       # location
    "kamrup",             # area
    "Guwahati",           # city
    "783335",             # pin_no
    7,                    # state_id
    5,                    # region
    "tata then shyam",    # other_brand
    "20 mt",              # steel_req
    0,                    # d_status
)


def test_dealer_profiles_joins_the_account_type_and_decodes_positionally():
    db, statements, _ = db_with_rows([PROFILE_ROW])
    found = db.dealer_profiles(["233150871"])

    sql, params = statements[0]
    assert "LEFT JOIN `account_type_tbl`" in sql
    assert "`dealer_id` IN (%s)" in sql
    assert params == ("233150871",)

    profile = found["233150871"]
    assert profile.dealer_name == "REZZAK"
    assert profile.account_type_id == 10
    assert profile.account_title == "IHB OWNER"
    # The account's *kind* and its *standing* are different columns and must not
    # be confused: `dealer_type` here is Active/Inactive/Prospective.
    assert profile.dealer_type == "Inactive"
    assert profile.latitude == pytest.approx(26.015341)
    assert profile.city == "Guwahati"
    assert profile.other_brand == "tata then shyam"
    assert profile.deleted is False
    assert profile.has_fix is True


def test_dealer_profiles_deduplicates_and_ignores_blanks():
    db, statements, _ = db_with_rows([])
    db.dealer_profiles(["D1", "D1", "", None, "D2"])
    _, params = statements[0]
    assert params == ("D1", "D2")


def test_dealer_profiles_asks_nothing_when_there_is_nothing_to_ask():
    db, statements, _ = db_with_rows([])
    assert db.dealer_profiles(["", None]) == {}
    assert statements == []


def test_an_account_with_no_master_row_is_absent_rather_than_empty():
    """`dealerhistory` holds visits against accounts `dealer_master` no longer has.

    Reporting one as an account with no name would hide that.
    """
    db, _, _ = db_with_rows([])
    assert db.dealer_profiles(["D1"]) == {}


def test_a_deleted_account_says_so():
    row = ("D1", "Gone", "", 1, "Dealer", "Rejected", "", "", "", "", "", "", 0, 0, "", "", 1)
    db, _, _ = db_with_rows([row])
    assert db.dealer_profiles(["D1"])["D1"].deleted is True


def test_a_master_row_with_no_usable_fix_has_none():
    """`latitude` is varchar(25); 247,047 of 565,689 rows hold nothing usable."""
    row = ("D1", "N", "", 1, "Dealer", "Survey", "0", "null", "", "", "", "", 0, 0, "", "", 0)
    db, _, _ = db_with_rows([row])
    profile = db.dealer_profiles(["D1"])["D1"]
    assert profile.latitude is None and profile.longitude is None
    assert profile.has_fix is False


# --- the remarks column -------------------------------------------------------
#
# Real remarks, copied verbatim out of `dealerhistory`. The CRM app writes a
# form's answers as HTML wrapping Key(Value) pairs; measured over the 20,000 most
# recent visits carrying a selfie, 37 distinct keys appear.


REAL_REMARK = (
    "<b>Discussion:&nbsp;</b>No Of Running Sites(3), Others Discussion(Quality Rate "
    "Services company history compare of primary and secondary tmt rebar and schemes), "
    "Probable Date Of Activation(24-09-2026)<br><b>Action Plan:&nbsp;</b>Others "
    "Plan(follow up)"
)


def test_parse_remarks_reads_the_form_out_of_the_html():
    from app.core.visit_db import parse_remarks

    pairs = parse_remarks(REAL_REMARK)
    assert pairs["No Of Running Sites"] == "3"
    assert pairs["Probable Date Of Activation"] == "24-09-2026"
    assert pairs["Others Plan"] == "follow up"
    assert "Quality Rate Services" in pairs["Others Discussion"]


def test_the_declared_site_count_is_read_and_a_leading_zero_is_parsed():
    from app.core.visit_db import declared_running_sites

    assert declared_running_sites(REAL_REMARK) == 3
    assert declared_running_sites("No Of Running Sites(04)") == 4


def test_a_form_that_did_not_ask_is_none_and_zero_is_not_none():
    """None and 0 are different answers, and both occur.

    The field is absent on three visits in four; a user who answered `0` said
    the account has no site running.
    """
    from app.core.visit_db import declared_running_sites

    assert declared_running_sites("<b>Discussion: </b>Others Discussion(nothing)") is None
    assert declared_running_sites("") is None
    assert declared_running_sites(None) is None
    assert declared_running_sites("No Of Running Sites(0)") == 0


def test_progress_stage_in_the_remarks_is_the_sales_funnel_not_construction():
    """`Progress Stage(Converted)` means steel was sold, not that a roof is on.

    5,423 real visits carry it, and its values are Visited, Order Placed, KYC
    Done, Converted. Nothing in this service may read it as a construction
    stage, so the parser hands it back under its own name and no construction
    reader ever looks for it.
    """
    from app.core.stage_model import LADDER
    from app.core.visit_db import parse_remarks

    pairs = parse_remarks("<b>Action Plan:&nbsp;</b>Progress Stage(Converted)")
    assert pairs["Progress Stage"] == "Converted"
    assert "Converted" not in LADDER


def test_prose_and_unbalanced_brackets_parse_to_nothing_rather_than_raising():
    from app.core.visit_db import parse_remarks

    assert parse_remarks("just a note from the field user") == {}
    assert parse_remarks("No Of Running Sites(3") == {}
    assert parse_remarks(None) == {}


def test_a_key_written_twice_keeps_the_first_value():
    from app.core.visit_db import parse_remarks

    assert parse_remarks("Others Plan(first), Others Plan(second)")["Others Plan"] == "first"


# --- one kind of account, and nothing else ----------------------------------------
#
# `ACCOUNT_TYPE_ID` -- 10 is IHB OWNER. Enforced at every door into the visit
# table rather than once, because each door would otherwise let another kind in on
# its own. `settings_with` turns it OFF for every other test in this file so those
# assert the SQL they are about; these turn it on.

IHB = 10


def test_the_account_clause_qualifies_the_outer_column():
    """**The bug this test exists for.** `dealer_master` has a `dealer_id` of its
    own, so a bare `dealer_id` inside the subquery resolves to the INNER table's
    -- the condition becomes `k.dealer_id = k.dealer_id`, true for every row, and
    the EXISTS passes the whole table through while looking like a filter.
    Measured against the real database: 819,356 visits and all eight account
    kinds came back."""
    db, statements, _ = db_with_rows([(7,)], account_type_id=IHB)
    db.count()

    sql, params = statements[0]
    assert "`dealerhistory`.`dealer_id`" in sql, sql
    # The inner reference is qualified too, so there is no bare column at all.
    assert "= `dealer_id`" not in sql
    assert "k.`account_type_id` = %s" in sql
    assert params == (IHB,)


def test_the_ingest_window_is_narrowed_to_one_kind():
    db, statements, _ = db_with_rows([("https://example.invalid/a.png",)],
                                     account_type_id=IHB)
    db.latest_urls(5)

    sql, params = statements[0]
    assert "EXISTS" in sql
    assert "dealer_master" in sql
    # The kind is bound, never interpolated, and lands after the window's values.
    assert params[-2:] == (IHB, 5)


def test_the_bounding_box_is_narrowed_to_one_kind():
    """The circle. Without this a neighbour found by place is another kind's
    photograph, paid for and then dropped from the verdict."""
    db, statements, _ = db_with_rows([], account_type_id=IHB)
    db.visits_in_box(22.4, 22.8, 88.2, 88.6)

    sql, params = statements[0]
    assert "EXISTS" in sql
    assert "`dealerhistory`.`dealer_id`" in sql
    assert params[-1] == IHB


def test_no_clause_at_all_when_the_filter_is_off():
    """0 reads every kind, which is what this service did before the rule, and
    the SQL has to be the SQL it was."""
    db, statements, _ = db_with_rows([(7,)], account_type_id=0)
    db.count()

    sql, params = statements[0]
    assert "EXISTS" not in sql
    assert "dealer_master" not in sql
    assert params == ()


def test_only_the_configured_kind_is_offered():
    """A dropdown listing Mason/Contractor when every search over it comes back
    empty invites a question the service has already decided not to answer."""
    db, _, _ = db_with_rows(
        [(10, "IHB OWNER", "IHB", 351874), (4, "Mason/Contractor", "MSN", 85051)],
        account_type_id=IHB,
    )

    assert [kind.account_type_id for kind in db.dealer_types()] == [IHB]


def test_asking_for_another_kind_is_answered_with_nothing():
    """The route takes an id from the dropdown and the dropdown offers one, but a
    hand-made request must not be the way round the rule."""
    db, statements, _ = db_with_rows([("233107804", "A", "C1")], account_type_id=IHB)

    assert db.dealers_of_type(4, limit=10) == []
    assert statements == [], "and it does not even ask the database"
    assert len(db.dealers_of_type(IHB, limit=10)) == 1


def test_an_account_the_master_has_no_row_for_is_not_of_the_wanted_kind():
    """Its kind cannot be established, and letting it through would leak exactly
    where the data is worst."""
    db, _, _ = db_with_rows([("233107804",)], account_type_id=IHB)

    kept = db.dealers_of_kind(["233107804", "999999999"], IHB)
    assert kept == {"233107804"}


def test_dealers_of_kind_asks_for_nothing_when_no_kind_is_wanted():
    db, statements, _ = db_with_rows([], account_type_id=0)

    assert db.dealers_of_kind(["A", "B"], 0) == {"A", "B"}
    assert statements == []


# --- one employee's links, for the verdict's same_user bucket ------------------------


def test_links_by_user_reads_one_employees_links_newest_first():
    db, statements, _ = db_with_rows([("https://s3/a.png",), ("",), ("https://s3/b.png",)])
    assert db.links_by_user("4049", limit=50) == ["https://s3/a.png", "https://s3/b.png"]
    sql, params = statements[0]
    assert sql.startswith("SELECT `selfieimage_s3` FROM `dealerhistory` WHERE `post_user` = %s")
    assert "ORDER BY `dh_id` DESC LIMIT %s" in sql
    assert params == (4049, 50)


def test_links_by_user_keeps_to_the_floor_and_the_account_kind():
    db, statements, _ = db_with_rows([], db_min_date="2026-04-01", account_type_id=10)
    db.links_by_user("4049")
    sql, params = statements[0]
    assert "`date` >= %s" in sql and "EXISTS (SELECT 1 FROM `dealer_master`" in sql
    assert params[0] == 4049 and 10 in params


def test_links_by_user_needs_a_numeric_employee():
    db, statements, _ = db_with_rows([])
    assert db.links_by_user("not-a-number") == [] and statements == []


def test_link_of_reads_one_visits_photo_by_its_key():
    db, statements, _ = db_with_rows([("https://example.invalid/visit.png",)])
    assert db.link_of(4242) == "https://example.invalid/visit.png"
    sql, params = statements[0]
    assert "WHERE `dh_id` = %s" in sql and params == (4242,)


def test_link_of_is_none_for_a_visit_the_crm_does_not_have():
    db, _, _ = db_with_rows([])
    assert db.link_of(4242) is None


def test_filers_of_reads_each_visits_filer_by_its_key():
    db, statements, _ = db_with_rows([(4242, "4666", "233")])
    assert db.filers_of([4242, "4242", None, "x"]) == {4242: {"post_user": "4666", "dealer_id": "233"}}
    sql, params = statements[0]
    assert "`dh_id` IN (%s)" in sql and params == (4242,)


def test_filers_of_asks_nothing_for_no_visits():
    db, statements, _ = db_with_rows([])
    assert db.filers_of([]) == {}
    assert statements == []


def test_links_of_reads_each_visits_photo_by_its_key():
    db, statements, _ = db_with_rows([(4242, " https://example.invalid/new.png "), (4243, None)])
    assert db.links_of([4243, 4242, "4242", None, "x"]) == {
        4242: "https://example.invalid/new.png", 4243: "",
    }
    sql, params = statements[0]
    assert "`dh_id` IN (%s, %s)" in sql and params == (4242, 4243)
    assert len(statements) == 1


def test_links_of_asks_nothing_for_no_visits():
    db, statements, _ = db_with_rows([])
    assert db.links_of([None, "x"]) == {}
    assert statements == []


# --- office visits, which the pipeline leaves out ----------------------------------


def _visit(dh_id, dealer="233", user="4398", day="2026-10-27"):
    from app.core.visit_db import VisitDetail

    return VisitDetail(source_url=f"https://x/{dh_id}.jpg", dh_id=dh_id, dealer_id=dealer,
                       post_user=user, visit_date=day)


def test_office_visits_are_the_ones_the_app_marked_office():
    db, statements, _ = db_with_rows([
        ("233", "4398", date(2026, 10, 27), "Office", "Visit"),
        ("234", "4398", date(2026, 10, 27), "Site", "Visit"),
    ])
    found = db.office_visits([_visit(1), _visit(2, dealer="234"), _visit(3, dealer="235")])

    assert found == {1}
    sql, params = statements[0]
    assert "`account_priority_geotag_transactions`" in sql
    assert set(params) == {"233", "234", "235"}


def test_a_day_with_two_different_picks_is_not_an_office_visit():
    db, _, _ = db_with_rows([
        ("233", "4398", "2026-10-27", "Office", "Visit"),
        ("233", "4398", "2026-10-27", "Site", "Visit"),
    ])
    assert db.office_visits([_visit(1)]) == set()


def test_the_visits_own_pick_outweighs_a_later_edit():
    db, _, _ = db_with_rows([
        ("233", "4398", "2026-10-27", "Office", "Edit"),
        ("233", "4398", "2026-10-27", "Home", "Visit"),
    ])
    assert db.office_visits([_visit(1)]) == set()


def test_office_visits_asks_nothing_for_no_visits():
    db, statements, _ = db_with_rows([])
    assert db.office_visits([]) == set()
    assert db.office_visits([_visit(1, dealer="")]) == set()
    assert statements == []


# --- History reads key on the visit's own date --------------------------------
#
# `entry_timestamp` is `ON UPDATE CURRENT_TIMESTAMP`: it is when the row was last
# touched. On 2026-10-14 a bulk update stamped 2,884,301 rows with that afternoon,
# and every visit an employee filed from April on landed in October's month strip
# (2624: 1,137 on prod). `date` is the day the visit was filed.


def test_the_month_strip_counts_visits_by_the_day_they_were_filed():
    db, statements, _ = db_with_rows([])
    db.visits_by_month(emp_id=2624)
    sql, _ = statements[0]
    assert "YEAR(`date`)" in sql and "MONTH(`date`)" in sql
    assert "entry_timestamp" not in sql


def test_a_finding_is_placed_in_the_month_its_visit_was_filed():
    db, statements, _ = db_with_rows([])
    db.placement_of_urls(["u/1"], emp_id=2624)
    sql, _ = statements[0]
    assert "YEAR(`date`)" in sql and "entry_timestamp" not in sql


def test_a_history_page_runs_newest_visit_first_by_its_own_date():
    db, statements, _ = db_with_rows([])
    db.visits_for_user(2624)
    sql, _ = statements[0]
    assert "ORDER BY `date` DESC, `dh_id` DESC" in sql


def test_a_history_window_is_a_window_on_the_visit_date():
    db, statements, _ = db_with_rows([])
    db.visits_for_user(2624, date_from="2026-06-01", date_to="2026-08-31")
    sql, params = statements[0]
    assert "`date` >= %s" in sql and "`date` < %s" in sql
    assert "`entry_timestamp` >= %s" not in sql
    assert params[:3] == (2624, date(2026, 6, 1), date(2026, 9, 1))

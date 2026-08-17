"""`image_matches`: the audit trail, and the grain an auditor joins on.

These run against a real MySQL and skip without one -- see tests/conftest.py.
What is specific to this table is that one check writes several rows which have
to stay grouped, ordered and individually addressable, and that the usage
stamped on all of them is counted once.
"""
import pytest

from app.core.match_record import MATCH_COLUMNS, match_id_for, row_key

QUERY_URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png"
CHECKED_AT = "2026-08-05 11:22:33"
MATCH_ID = match_id_for("img-query", CHECKED_AT, QUERY_URL)


@pytest.fixture
def store(match_records):
    return match_records


def row(rank=0, **overrides):
    base = {
        "match_row_id": row_key(MATCH_ID, rank),
        "match_id": MATCH_ID,
        "checked_at": CHECKED_AT,
        "query_image_id": "img-query",
        "query_url": QUERY_URL,
        "query_scene": "Building Construction",
        "query_construction_state": "Masonry",
        "candidate_rank": rank,
        "is_primary": rank == 0,
        "candidate_image_id": f"img-candidate-{rank}",
        "candidate_url": f"https://example.com/{rank}.png",
        "candidate_scene": "Building Construction",
        "candidate_construction_state": "Masonry",
        "candidate_ingested_at": "2026-08-04 09:00:00",
        "image_score": 0.9634,
        "scene_score": 0.8812,
        "agreement": 0.75,
        "combined_score": 0.9387,
        "threshold": 0.9,
        "primary_match_found": True,
        "verdict": "match",
        "ranked_by": "combined",
        "matched_fields": ["scene", "construction_state"],
        "differing_fields": ["people_count"],
        "total_candidates": 3,
        "total_tokens": 1168,
        "cost_usd": 0.00027435,
        "message": "Matched img-candidate-0 at 0.9634, at or above the threshold of 0.90.",
        "metadata_json": '{"filter":{}}',
    }
    base.update(overrides)
    return base


# --- the round trip ----------------------------------------------------------


def test_a_row_survives_the_round_trip(store):
    store.put(row())
    back = store.get(row_key(MATCH_ID, 0))

    assert back["query_url"] == QUERY_URL
    assert back["candidate_image_id"] == "img-candidate-0"
    assert back["candidate_rank"] == 0                   # int, not Decimal
    assert back["image_score"] == pytest.approx(0.9634)  # float, not Decimal
    assert back["is_primary"] is True                    # bool, not 1
    assert back["matched_fields"] == ["scene", "construction_state"]


def test_one_check_writes_one_row_per_candidate_grouped_by_match_id(store):
    store.put_many([row(rank=0), row(rank=1), row(rank=2, is_primary=False)])

    assert store.count() == 3
    group = store.for_match(MATCH_ID)
    assert [item["candidate_rank"] for item in group] == [0, 1, 2]
    assert sum(1 for item in group if item["is_primary"]) == 1


def test_a_candidate_can_be_traced_across_every_check_it_appeared_in(store):
    """The join that makes this table worth having: image_id back to the ingest."""
    store.put_many([row(rank=0), row(rank=1)])
    other = match_id_for("img-other", "2026-08-05 12:00:00", QUERY_URL)
    store.put(
        row(
            rank=0,
            match_id=other,
            match_row_id=row_key(other, 0),
            candidate_image_id="img-candidate-1",
        )
    )

    appearances = store.for_candidate("img-candidate-1")
    assert len(appearances) == 2
    assert {item["match_id"] for item in appearances} == {MATCH_ID, other}


def test_a_check_that_found_nothing_still_leaves_a_row(store):
    """An empty corpus is an answer, and it is the one worth being able to prove."""
    store.put(
        row(
            candidate_image_id="",
            candidate_url="",
            candidate_scene="",
            is_primary=False,
            primary_match_found=False,
            verdict="no_match",
            image_score=0,
            total_candidates=0,
            message="The database is empty, or nothing matched the filter.",
        )
    )
    only = store.all()[0]
    assert only["verdict"] == "no_match"
    assert only["candidate_image_id"] == ""
    assert only["total_candidates"] == 0


def test_re_logging_the_same_check_does_not_duplicate_it(store):
    """The row key is derived from the id, so re-writing a row updates it."""
    store.put_many([row(rank=0), row(rank=1)])
    store.put_many([row(rank=0, verdict="no_match"), row(rank=1)])

    assert store.count() == 2
    assert store.get(row_key(MATCH_ID, 0))["verdict"] == "no_match"


def test_two_checks_in_the_same_second_are_two_checks(store):
    """`checked_at` is second-precision, so the id cannot rest on it alone.

    Without the nonce the same image checked twice against the same URL inside
    one second would hash to one id, and the second check would overwrite the
    first instead of being recorded.
    """
    first = match_id_for("img-query", CHECKED_AT, QUERY_URL)
    second = match_id_for("img-query", CHECKED_AT, QUERY_URL)
    assert first != second

    store.put(row(match_id=first, match_row_id=row_key(first, 0)))
    store.put(row(match_id=second, match_row_id=row_key(second, 0)))
    assert store.count() == 2
    assert store.totals()["checks"] == 2


def test_an_explicit_nonce_makes_the_id_reproducible(store):
    assert match_id_for("img-query", CHECKED_AT, QUERY_URL, nonce="fixed") == match_id_for(
        "img-query", CHECKED_AT, QUERY_URL, nonce="fixed"
    )


def test_totals_count_checks_not_rows(store):
    """Usage is stamped on every row of a check; counting rows would multiply it."""
    store.put_many([row(rank=0), row(rank=1), row(rank=2, is_primary=False)])
    missed = match_id_for("img-nothing", "2026-08-05 13:00:00", QUERY_URL)
    store.put(
        row(
            match_id=missed,
            match_row_id=row_key(missed, 0),
            is_primary=False,
            primary_match_found=False,
            verdict="no_match",
            total_tokens=1000,
            cost_usd=0.0002,
        )
    )

    totals = store.totals()
    assert totals["rows"] == 4
    assert totals["checks"] == 2
    assert totals["matched"] == 1
    assert totals["unmatched"] == 1
    assert totals["candidates_considered"] == 4
    # 1168 for the first check counted once, plus 1000 for the second.
    assert totals["total_tokens"] == 2168


def test_totals_of_an_empty_table_are_zero_not_null(store):
    assert store.totals() == {
        "rows": 0, "checks": 0, "matched": 0, "unmatched": 0,
        "candidates_considered": 0, "total_tokens": 0, "total_cost_usd": 0.0,
    }


def test_clearing_empties_the_table(store):
    store.put_many([row(rank=0), row(rank=1)])
    assert store.clear() == 2
    assert store.count() == 0


def test_writing_nothing_is_not_an_error(store):
    assert store.put_many([]) == []
    assert store.count() == 0


# --- what the columns will and will not take ---------------------------------


def test_no_column_is_a_mysql_reserved_word():
    """`rank` became reserved in MySQL 8.0; an unquoted column named it fails."""
    reserved = {"rank", "match", "row", "groups", "over", "lead", "lag", "first_value"}
    assert not reserved.intersection(MATCH_COLUMNS)


def test_a_newline_in_the_message_is_flattened(store):
    store.put(row(message="no match\nsecond line\rthird"))
    assert store.get(row_key(MATCH_ID, 0))["message"] == "no match second line third"


def test_a_quote_in_a_url_reads_back_whole(store):
    awkward = 'https://example.com/a"b\\c,d.png'
    store.put(row(candidate_url=awkward))
    assert store.get(row_key(MATCH_ID, 0))["candidate_url"] == awkward


def test_an_iso_timestamp_becomes_a_mysql_datetime(store):
    store.put(row(checked_at="2026-08-05T11:22:33+00:00"))
    written = store.get(row_key(MATCH_ID, 0))["checked_at"]
    assert written == CHECKED_AT
    assert "T" not in written and "+" not in written


def test_scores_keep_six_decimals(store):
    """DECIMAL(9,6). The fraud cut-offs turn on the fourth place."""
    store.put(row(image_score=0.9634217, scene_score=0.881234))
    back = store.get(row_key(MATCH_ID, 0))
    assert back["image_score"] == pytest.approx(0.963422, abs=1e-9)
    assert back["scene_score"] == pytest.approx(0.881234, abs=1e-9)


def test_a_numeric_column_is_never_handed_none(store):
    """A candidate with no scene vector has no scene score; the column is NOT NULL."""
    store.put(row(scene_score=None, agreement=None, total_tokens=None, cost_usd=None))
    back = store.get(row_key(MATCH_ID, 0))
    assert back["scene_score"] == 0.0
    assert back["agreement"] == 0.0
    assert back["total_tokens"] == 0
    assert back["cost_usd"] == 0.0


def test_field_lists_are_semicolon_joined_and_split_back(store):
    """A field name never contains a semicolon; splitting on "," would be unsafe."""
    store.put(row(matched_fields=["scene", "construction_state"]))
    assert store.get(row_key(MATCH_ID, 0))["matched_fields"] == [
        "scene", "construction_state"
    ]


def test_an_empty_field_list_reads_back_as_an_empty_list(store):
    store.put(row(matched_fields=[], differing_fields=None))
    back = store.get(row_key(MATCH_ID, 0))
    assert back["matched_fields"] == []
    assert back["differing_fields"] == []


# --- reading a page of it ----------------------------------------------------


def test_checks_come_back_newest_first_ranks_ascending(store):
    older = match_id_for("img-old", "2026-08-05 09:00:00", QUERY_URL)
    store.put_many([
        row(rank=0, match_id=older, match_row_id=row_key(older, 0), checked_at="2026-08-05 09:00:00"),
        row(rank=1, match_id=older, match_row_id=row_key(older, 1), checked_at="2026-08-05 09:00:00"),
    ])
    store.put_many([row(rank=0), row(rank=1)])

    ordered = store.all()
    assert [r["match_id"] for r in ordered] == [MATCH_ID, MATCH_ID, older, older]
    assert [r["candidate_rank"] for r in ordered] == [0, 1, 0, 1]


def test_the_window_is_applied_in_sql(store):
    store.put_many([row(rank=rank, is_primary=rank == 0) for rank in range(5)])

    page = store.all(limit=2, offset=1)
    assert [r["candidate_rank"] for r in page] == [1, 2]


def test_the_filters_are_applied_in_sql(store):
    store.put_many([row(rank=0), row(rank=1, is_primary=False)])
    missed = match_id_for("img-nothing", "2026-08-05 13:00:00", QUERY_URL)
    store.put(
        row(
            match_id=missed,
            match_row_id=row_key(missed, 0),
            is_primary=False,
            verdict="no_match",
            candidate_image_id="img-elsewhere",
        )
    )

    assert store.count() == 3
    assert store.count(verdict="no_match") == 1
    assert store.count(primary_only=True) == 1
    assert store.count(match_id=MATCH_ID) == 2
    assert store.count(candidate_image_id="img-elsewhere") == 1
    assert [r["verdict"] for r in store.all(verdict="no_match")] == ["no_match"]
    assert [r["candidate_rank"] for r in store.all(primary_only=True)] == [0]


def test_asking_for_an_unknown_group_is_empty_not_an_error(store):
    assert store.for_match("does-not-exist") == []
    assert store.for_match("") == []
    assert store.for_candidate("") == []
    assert store.get("does-not-exist") is None

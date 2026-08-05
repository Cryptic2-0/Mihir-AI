"""The match CSV: the audit trail, in the shape MySQL has to read back.

Same single assertion as the URL log's tests -- that `LOAD DATA` takes this file
without a warning and without a mangled row -- plus the part that is specific to
this file: one check writes several rows that have to stay grouped, ordered and
individually addressable.
"""
import csv

import pytest

from app.core.match_record import (
    MATCH_COLUMNS,
    MYSQL_TABLE,
    MatchRecordStore,
    load_data_sql,
    match_id_for,
    row_key,
    schema_sql,
)

QUERY_URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png"
CHECKED_AT = "2026-08-05 11:22:33"
MATCH_ID = match_id_for("img-query", CHECKED_AT, QUERY_URL)


@pytest.fixture
def store(tmp_path):
    return MatchRecordStore(str(tmp_path / "matches.csv"))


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
    assert back["candidate_rank"] == 0                  # int, not "0"
    assert back["image_score"] == pytest.approx(0.9634)  # float, not "0.963400"
    assert back["is_primary"] is True                    # bool, not "1"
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


def test_clearing_removes_the_file(store):
    store.put_many([row(rank=0), row(rank=1)])
    assert store.clear() == 2
    assert not store.path.exists()
    assert store.count() == 0


# --- the shape MySQL reads ---------------------------------------------------


def test_the_header_is_the_column_list_in_order(store):
    store.put(row())
    with store.path.open("r", encoding="utf-8", newline="") as handle:
        assert next(csv.reader(handle)) == MATCH_COLUMNS


def test_no_column_is_a_mysql_reserved_word():
    """`rank` became reserved in MySQL 8.0; an unquoted column named it fails."""
    reserved = {"rank", "match", "row", "groups", "over", "lead", "lag", "first_value"}
    assert not reserved.intersection(MATCH_COLUMNS)


def test_every_field_is_quoted(store):
    """Re-quote what the line parses back to: a bare field would differ."""
    import io

    store.put(row())
    line = store.path.read_text(encoding="utf-8").splitlines()[1]
    fields = next(csv.reader([line]))
    assert len(fields) == len(MATCH_COLUMNS)

    buffer = io.StringIO()
    csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator="").writerow(fields)
    assert buffer.getvalue() == line


def test_rows_end_in_a_bare_newline(store):
    """`LINES TERMINATED BY '\\n'`. A CR would be read into the last column."""
    store.put_many([row(rank=0), row(rank=1)])
    assert b"\r" not in store.path.read_bytes()


def test_a_newline_in_the_message_cannot_split_a_row(store):
    store.put(row(message="no match\nsecond line\rthird"))
    assert len(store.path.read_bytes().splitlines()) == 2
    assert store.get(row_key(MATCH_ID, 0))["message"] == "no match second line third"


def test_a_quote_in_a_url_is_doubled_and_reads_back_whole(store):
    awkward = 'https://example.com/a"b,c.png'
    store.put(row(candidate_url=awkward))

    assert '""' in store.path.read_text(encoding="utf-8")
    assert store.get(row_key(MATCH_ID, 0))["candidate_url"] == awkward


def test_the_timestamp_is_a_mysql_datetime_not_an_iso_string(store):
    store.put(row())
    written = store.get(row_key(MATCH_ID, 0))["checked_at"]
    assert written == CHECKED_AT
    assert "T" not in written and "+" not in written


def test_scores_keep_six_decimals(store):
    """The fraud cut-offs turn on the fourth place; two would round them away."""
    store.put(row(image_score=0.9634217, scene_score=0.881234))
    written = next(csv.DictReader(store.path.open("r", encoding="utf-8", newline="")))
    assert written["image_score"] == "0.963422"
    assert written["scene_score"] == "0.881234"


def test_a_numeric_column_is_never_left_blank(store):
    """LOAD DATA turns '' into 0 *and* a warning; write the 0 instead.

    A candidate with no scene vector genuinely has no scene score, and this is
    where that becomes a 0 rather than an empty cell.
    """
    store.put(row(scene_score=None, agreement=None, total_tokens=None, cost_usd=None))
    written = next(csv.DictReader(store.path.open("r", encoding="utf-8", newline="")))
    assert written["scene_score"] == "0.000000"
    assert written["agreement"] == "0.000000"
    assert written["total_tokens"] == "0"
    assert written["cost_usd"] == "0.00000000"


def test_field_lists_are_semicolon_joined(store):
    """A field name never contains a semicolon; splitting on "," would be unsafe."""
    store.put(row(matched_fields=["scene", "construction_state"]))
    written = next(csv.DictReader(store.path.open("r", encoding="utf-8", newline="")))
    assert written["matched_fields"] == "scene; construction_state"
    assert store.get(row_key(MATCH_ID, 0))["matched_fields"] == ["scene", "construction_state"]


# --- the generated SQL -------------------------------------------------------


def test_the_schema_file_is_written_next_to_the_csv(store):
    store.put(row())
    sql = store.schema_path.read_text(encoding="utf-8")
    assert f"CREATE TABLE IF NOT EXISTS {MYSQL_TABLE}" in sql
    assert "LOAD DATA LOCAL INFILE" in sql
    assert "IGNORE 1 LINES" in sql
    # The whole point of the table: it joins back to the ingest side.
    assert "candidate_image_id = image_urls.image_id" in sql


def test_the_load_statement_names_every_column_in_file_order():
    sql = load_data_sql("/tmp/matches.csv")
    listed = [
        line.strip().rstrip(",")
        for line in sql.split("(\n", 1)[1].split("\n")
        if line.strip() not in (");",)
    ]
    assert listed == MATCH_COLUMNS


def test_the_load_statement_declares_the_dialect_that_was_written():
    sql = load_data_sql("/tmp/matches.csv")
    assert "FIELDS TERMINATED BY ',' ENCLOSED BY '\"' ESCAPED BY ''" in sql
    assert "LINES TERMINATED BY '\\n'" in sql
    assert "REPLACE INTO TABLE" in sql


def test_a_windows_path_is_escaped_for_the_sql_literal():
    sql = schema_sql(r"C:\image_data\matches.csv")
    assert r"C:\\image_data\\matches.csv" in sql

"""The local SQLite record database, driven through the real stores.

These do not skip. The PostgreSQL record tests need a server and skip without
one, which on a machine with no database leaves the logs untested end to end --
and the local backend is precisely the code such a machine runs. So this suite
puts real rows through `UrlRecordStore`, `MatchRecordStore` and
`SceneRecordStore` against a file in the test's own temp directory.

What is actually at risk here is the translation, not SQLite: the stores speak
PostgreSQL, and every statement has to come out the other side meaning the same
thing. Most of it needs no translation at all -- SQLite takes `ON CONFLICT ...
DO UPDATE SET x = EXCLUDED.x` and the whole DDL verbatim -- which is exactly why
the round trip is asserted on data rather than on translated SQL strings: a
string test would pass while the data was wrong.
"""
import pytest

from app.config import get_settings
from app.core.match_record import MatchRecordStore, match_id_for, row_key
from app.core.record_db import RecordDatabaseError
from app.core.record_db_local import LocalRecordDatabase, translate
from app.core.scene_record import SceneRecordStore
from app.core.url_record import UrlRecordStore

URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4625-1786960620-7943.png"


@pytest.fixture
def db(tmp_path):
    settings = get_settings().model_copy(
        update={"record_db_host": None, "record_db_path": str(tmp_path / "records.sqlite3")}
    )
    database = LocalRecordDatabase(settings)
    yield database
    database.close()


@pytest.fixture
def urls(db):
    return UrlRecordStore(db)


@pytest.fixture
def matches(db):
    return MatchRecordStore(db)


@pytest.fixture
def scenes(db):
    return SceneRecordStore(db)


def url_row(**overrides):
    row = {
        "source_url": URL,
        "image_id": "img-abc",
        "status": "success",
        "ingested_at": "2026-08-17 16:20:00",
        "mime_type": "image/png",
        "size_bytes": 24447,
        "vector_indexed": True,
        "scene_indexed": True,
        "dimensions": 3072,
        "total_tokens": 1262,
        "cost_usd": 0.00059175,
    }
    row.update(overrides)
    return row


def check_rows(match_id, ranks=3, **overrides):
    rows = []
    for rank in range(ranks):
        row = {
            "match_row_id": row_key(match_id, rank),
            "match_id": match_id,
            "checked_at": "2026-08-17 16:22:00",
            "query_image_id": "img-query",
            "query_url": URL,
            "candidate_rank": rank,
            "is_primary": rank == 0,
            "candidate_image_id": f"img-cand{rank}",
            "candidate_url": f"https://example.com/{rank}.png",
            "image_score": 0.917099,
            "threshold": 0.9,
            "primary_match_found": True,
            "verdict": "match",
            "ranked_by": "combined",
            "total_candidates": ranks,
            "total_tokens": 3401,
            "cost_usd": 0.00237326,
            "matched_fields": ["setting", "locale"],
            "differing_fields": ["people_count"],
        }
        row.update(overrides)
        rows.append(row)
    return rows


# --- the translation ----------------------------------------------------------


def test_the_upsert_passes_through_untouched_but_for_the_placeholders():
    """SQLite has taken PostgreSQL's upsert since 3.24, so there is nothing to
    rewrite -- which is the point: one statement, not two dialects of one."""
    from app.core.url_record import _INSERT_SQL

    out = translate(_INSERT_SQL)
    assert "ON CONFLICT (url_sha256) DO UPDATE SET" in out
    assert "EXCLUDED." in out
    assert "%s" not in out
    assert out.count("?") == _INSERT_SQL.count("%s")


def test_the_no_limit_idiom_becomes_sqlite_s():
    """`LIMIT ALL` is the one piece of PostgreSQL SQLite will not parse."""
    assert translate("SELECT 1 LIMIT ALL OFFSET %s") == "SELECT 1 LIMIT -1 OFFSET ?"


# --- the URL log --------------------------------------------------------------


def test_a_url_round_trips_with_its_types_intact(urls):
    urls.put(url_row())
    back = urls.get(URL)

    assert back["source_url"] == URL
    assert back["image_id"] == "img-abc"
    # A DECIMAL(16,8) has to come back as the float that went in, not as a string
    # and not rounded to two places.
    assert back["cost_usd"] == pytest.approx(0.00059175)
    assert back["total_tokens"] == 1262
    assert back["vector_indexed"] is True
    assert back["scene_indexed"] is True
    # A TIMESTAMP holding a string keeps the string: NUMERIC affinity only
    # converts what is genuinely a number.
    assert back["ingested_at"] == "2026-08-17 16:20:00"


def test_re_submitting_a_link_updates_its_row(urls):
    """The upsert. Keyed by the URL, so this must not collide on the primary key."""
    urls.put(url_row())
    urls.put(url_row(total_tokens=9999, cost_usd=0.5, ingested_at="2026-08-17 16:21:00"))

    assert urls.count() == 1
    back = urls.get(URL)
    assert back["total_tokens"] == 9999
    assert back["cost_usd"] == pytest.approx(0.5)


def test_the_filters_and_the_window_are_pushed_into_sql(urls):
    urls.put(url_row())
    urls.put(url_row(source_url="https://example.com/other.png", image_id="img-other"))
    urls.put(url_row(source_url="https://example.com/dead.png", status="error", image_id=""))

    assert urls.count() == 3
    assert urls.count(status="error") == 1
    assert urls.count(status="success") == 2
    assert urls.count(image_id="img-other") == 1
    assert len(urls.all(limit=2)) == 2
    # The offset-without-limit path, which is where `LIMIT ALL` lives.
    assert len(urls.all(offset=1)) == 2


def test_known_answers_which_links_have_been_seen(urls):
    """What the check run asks before it spends anything -- and the reason the
    local backend matters: without it, skip_seen can never answer yes."""
    urls.put(url_row())
    assert urls.known([URL, "https://example.com/never.png"]) == {URL}
    assert urls.known([]) == set()


def test_url_totals_aggregate_in_one_query(urls):
    urls.put(url_row())
    urls.put(url_row(source_url="https://example.com/dead.png", status="error",
                     image_id="", vector_indexed=False, total_tokens=0, cost_usd=0))

    totals = urls.totals()
    assert totals["urls"] == 2
    assert totals["indexed"] == 1
    # `SUM(CASE WHEN status = 'error' ...)` -- spelled the long way because
    # PostgreSQL will not sum a boolean and MySQL's `SUM(x = y)` does not port.
    assert totals["failed"] == 1
    assert totals["images"] == 1
    assert totals["total_cost_usd"] == pytest.approx(0.00059175)


# --- the match log ------------------------------------------------------------


def test_every_candidate_of_a_check_is_written_in_one_statement(matches):
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id))

    rows = matches.for_match(match_id)
    assert len(rows) == 3
    assert [row["candidate_rank"] for row in rows] == [0, 1, 2]
    # Rank 0 is the winner; is_primary is what records that it was reported.
    assert rows[0]["is_primary"] is True
    assert rows[1]["is_primary"] is False


def test_a_score_survives_the_round_trip_to_six_decimals(matches):
    """DECIMAL(9,6). Cosine differences in the fourth place are what the fraud
    thresholds turn on, so a score that came back rounded would be a wrong
    verdict, not a cosmetic loss."""
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id, ranks=1, image_score=0.904266))

    row = matches.for_match(match_id)[0]
    assert row["image_score"] == pytest.approx(0.904266, abs=1e-9)
    assert row["threshold"] == pytest.approx(0.9)


def test_a_field_list_survives_the_round_trip(matches):
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id, ranks=1))

    row = matches.for_match(match_id)[0]
    assert row["matched_fields"] == ["setting", "locale"]
    assert row["differing_fields"] == ["people_count"]


def test_rewriting_a_check_replaces_its_rows(matches):
    """Keyed on match_id plus rank, so the same check written twice is 3 rows."""
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id))
    matches.put_many(check_rows(match_id))

    assert matches.count() == 3


def test_the_match_filters_are_pushed_into_sql(matches):
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id))
    other = match_id_for("img-two", "2026-08-17 16:23:00", URL, nonce="second")
    matches.put_many(check_rows(other, ranks=1, verdict="no_match",
                                primary_match_found=False, is_primary=False))

    assert matches.count() == 4
    assert matches.count(verdict="match") == 3
    assert matches.count(verdict="no_match") == 1
    assert matches.count(primary_only=True) == 1
    assert matches.count(match_id=other) == 1
    assert len(matches.for_candidate("img-cand1")) == 1


def test_match_totals_count_usage_once_per_check(matches):
    """Usage is stamped on every row of a check, so summing all of them would
    multiply it by the number of candidates."""
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id))

    totals = matches.totals()
    assert totals["rows"] == 3
    assert totals["checks"] == 1
    assert totals["matched"] == 1
    assert totals["unmatched"] == 0
    assert totals["candidates_considered"] == 3
    # One check's tokens, not three rows' worth.
    assert totals["total_tokens"] == 3401
    assert totals["total_cost_usd"] == pytest.approx(0.00237326)


def test_clear_empties_the_table_and_reports_how_many_went(matches):
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id))

    assert matches.clear() == 3
    assert matches.count() == 0


# --- the file itself ----------------------------------------------------------


def test_the_three_logs_share_one_file(tmp_path, urls, matches, scenes):
    urls.put(url_row())
    match_id = match_id_for("img-query", "2026-08-17 16:22:00", URL, nonce="fixed")
    matches.put_many(check_rows(match_id, ranks=1))
    scenes.put({"image_id": "img-abc", "created_at": "2026-08-17 16:20:00",
                "scene": "Building Construction", "equipment": ["mixer"]})

    files = {path.name for path in tmp_path.iterdir()}
    assert "records.sqlite3" in files
    assert urls.count() == 1 and matches.count() == 1 and scenes.count() == 1
    assert scenes.get("img-abc")["equipment"] == ["mixer"]


def test_a_blank_path_is_refused(tmp_path):
    settings = get_settings().model_copy(update={"record_db_host": None, "record_db_path": "  "})
    with pytest.raises(RecordDatabaseError) as exc:
        LocalRecordDatabase(settings)
    assert "RECORD_DB_PATH" in str(exc.value)


def test_it_survives_being_used_from_several_threads(db, urls):
    """A SQLite connection belongs to the thread that opened it, and every caller
    reaches this through run_in_threadpool -- so a shared connection would raise
    on the second thread. One per thread is what makes an ingest run at
    batch_concurrency safe."""
    import concurrent.futures

    def write(index):
        urls.put(url_row(source_url=f"https://example.com/{index}.png", image_id=f"img-{index}"))
        return urls.count(image_id=f"img-{index}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(write, range(12)))

    assert results == [1] * 12
    assert urls.count() == 12

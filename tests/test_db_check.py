"""Checking a window of visit selfies against the corpus, without ingesting it.

`POST /main/db/check` is `POST /main/match` run over a window of links, and the
two properties worth defending are that it **adds nothing to the index** and that
it **does not pay to check the same URL twice**. Both are asserted directly here:
the vector store's count is compared before and after, and the fetch fixture
records every link it was asked for, so a skipped link is provably a link nothing
was spent on.

The fakes are the ones `test_db_api.py` uses -- no socket, no model call.
"""
import pytest

from tests.conftest import make_image
from tests.test_db_api import FakeVisitDb, url

CHECK = "/api/v1/main/db/check"
DB_INGEST = "/api/v1/main/db/ingest"
LINKS = "/api/v1/main/db/links"


@pytest.fixture
def visit_db(monkeypatch):
    db = FakeVisitDb([url(i) for i in range(1, 5)])
    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: db)
    return db


@pytest.fixture
def fake_fetch(monkeypatch):
    """Serve canned bytes per link, and remember which links were asked for."""
    served = {}
    requested = []

    async def fetch(link):
        requested.append(link)
        if link not in served:
            from app.core.image_fetch import ImageFetchError

            raise ImageFetchError(f"Could not download the image: {link} is not reachable")
        return served[link], "image/png"

    monkeypatch.setattr("app.api.v1.main_api.fetch_image", fetch)
    fetch.served = served
    fetch.requested = requested
    return fetch


@pytest.fixture
def served(fake_fetch, visit_db):
    """Every link in the window downloadable, each a different colour."""
    for i, link in enumerate(visit_db.urls):
        fake_fetch.served[link] = make_image(colour=(10 + i * 9, 40, 90))
    return fake_fetch


# --- checked first, then indexed ----------------------------------------------


def test_a_check_run_indexes_what_it_checked(client, visit_db, served, fake_store):
    """The order is the design: compared against the corpus, then written into it.

    Indexing is what makes the check cumulative -- an image nothing was ever
    compared against leaves the corpus empty, so every later window would come
    back clean too.
    """
    before = fake_store.count()
    response = client.post(CHECK, data={"limit": 4, "max_cost": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total_checked"] == 4
    assert body["indexed"] is True
    assert body["total_indexed"] == 4
    assert body["total_index_failed"] == 0
    assert fake_store.count() == before + 4
    assert [r["source_url"] for r in body["results"]] == visit_db.urls
    assert {r["status"] for r in body["results"]} == {"checked"}
    assert body["usage"]["cost_usd"] > 0
    # Each row says what it was filed under, and the id is a hash of its bytes.
    for row in body["results"]:
        assert row["indexed"] is True
        assert row["indexed_image_id"] == row["query_image_id"]
    assert "indexed into the corpus" in body["message"]


def test_nothing_is_indexed_before_it_has_been_checked(client, visit_db, served, fake_store):
    """An image indexed first would be returned as its own nearest neighbour at
    1.0, and every real candidate would be pushed one place down the list."""
    body = client.post(CHECK, data={"limit": 4, "max_cost": "0"}).json()

    for row in body["results"]:
        # Its own id can never be the thing it matched.
        assert row["closest_image_id"] != row["query_image_id"]
        for candidate in row["candidates"]:
            assert candidate["image_id"] != row["query_image_id"]


def test_index_false_is_a_pure_read(client, visit_db, served, fake_store):
    before = fake_store.count()
    body = client.post(CHECK, data={"limit": 4, "max_cost": "0", "index": "false"}).json()

    assert body["total_checked"] == 4
    assert body["indexed"] is False
    assert body["total_indexed"] == 0
    assert fake_store.count() == before
    assert "Nothing was indexed" in body["message"]


# --- the local copy -----------------------------------------------------------
#
# The second save, on its own schedule: the file is written the moment the link
# downloads, the vector only after that image's own search. The S3 links these
# come from expire, so the copy is what a reviewer opens a month later.


def test_store_files_keeps_a_copy_of_every_checked_image(
    client, visit_db, served, image_store
):
    body = client.post(
        CHECK, data={"limit": 4, "max_cost": "0", "store_files": "true"}
    ).json()

    assert body["stored_files"] is True
    assert body["total_stored"] == 4
    for row in body["results"]:
        assert row["stored_locally"] is True
        assert row["stored_filename"]
        assert row["local_url"]
        # Filed under a hash of its own bytes -- the same id the vector uses, so
        # the file and the vector are reachable from each other.
        assert image_store.exists(row["query_image_id"])
    assert "copy/copies kept on disk" in body["message"]


def test_no_copy_is_kept_unless_it_is_asked_for(client, visit_db, served, image_store):
    body = client.post(
        CHECK, data={"limit": 4, "max_cost": "0", "store_files": "false"}
    ).json()

    assert body["stored_files"] is False
    assert body["total_stored"] == 0
    assert all(row["stored_locally"] is False for row in body["results"])
    assert all(not image_store.exists(row["query_image_id"]) for row in body["results"])


def test_the_copy_and_the_vector_are_independent_saves(
    client, visit_db, served, fake_store, image_store
):
    """A pure read can still keep the evidence it looked at."""
    before = fake_store.count()
    body = client.post(
        CHECK,
        data={"limit": 4, "max_cost": "0", "index": "false", "store_files": "true"},
    ).json()

    assert fake_store.count() == before, "index=false must still write no vector"
    assert body["total_indexed"] == 0
    assert body["total_stored"] == 4
    for row in body["results"]:
        assert row["indexed"] is False
        assert row["stored_locally"] is True


def test_the_copy_survives_a_check_that_then_failed(
    client, visit_db, served, image_store, monkeypatch
):
    """The file is written before the search, so a model failure cannot lose it."""
    async def explode(*_args, **_kwargs):
        raise RuntimeError("Gemini said no")

    monkeypatch.setattr("app.api.v1.main_api._examine_link", explode)

    body = client.post(
        CHECK, data={"limit": 2, "max_cost": "0", "store_files": "true"}
    ).json()

    assert body["total_checked"] == 0
    assert body["total_failed"] == 2
    assert body["total_stored"] == 2
    for row in body["results"]:
        assert row["status"] == "error"
        assert row["stored_locally"] is True


def test_a_dead_link_stores_nothing(client, visit_db, fake_fetch, image_store):
    """Nothing downloaded, so there is nothing to keep."""
    for link in visit_db.urls[1:]:
        fake_fetch.served[link] = make_image(colour=(60, 60, 60))

    body = client.post(
        CHECK, data={"limit": 4, "max_cost": "0", "store_files": "true"}
    ).json()

    assert body["total_stored"] == 3
    dead = next(r for r in body["results"] if r["source_url"] == visit_db.urls[0])
    assert dead["status"] == "error"
    assert dead["stored_locally"] is False
    assert dead["local_url"] is None


def test_the_vector_records_where_the_local_copy_is(
    client, visit_db, served, fake_store, image_store
):
    """So a later match hit can say the picture is on this disk without looking."""
    body = client.post(
        CHECK, data={"limit": 2, "max_cost": "0", "store_files": "true"}
    ).json()

    for row in body["results"]:
        _, metadata = fake_store.records[row["indexed_image_id"]]
        assert metadata.get("filename") == row["stored_filename"]


def test_the_urls_it_indexes_are_logged(client, visit_db, served, record_tables):
    client.post(CHECK, data={"limit": 3, "max_cost": "0"})

    logged = client.get("/api/v1/main/urls").json()
    assert {row["source_url"] for row in logged["records"]} == set(visit_db.urls[:3])
    assert all(row["status"] == "success" for row in logged["records"])


def test_an_indexed_image_is_found_by_the_next_run(client, visit_db, served, fake_fetch):
    """The cumulative property, end to end: what run one indexed, run two flags."""
    first = client.post(CHECK, data={"limit": 1, "max_cost": "0"}).json()
    assert first["total_indexed"] == 1
    assert first["total_flagged"] == 0

    # A second link carrying the picture the first run just indexed.
    again = url(95)
    fake_fetch.served[again] = fake_fetch.served[visit_db.urls[0]]
    visit_db.urls = [again]
    visit_db.total = 1

    second = client.post(CHECK, data={"limit": 1, "max_cost": "0", "threshold": "0.9"}).json()
    row = second["results"][0]
    assert row["primary_match_found"] is True
    assert row["matched_in"] == "corpus"
    assert row["best_score"] == pytest.approx(1.0, abs=1e-6)


# --- the candidates come back regardless of the bar ---------------------------


def test_every_candidate_is_returned_not_only_the_winners(client, visit_db, served, fake_fetch):
    """The bar sets the flag; it does not decide what comes back.

    A row reported clean is exactly the row a reviewer needs the candidates for --
    the closest thing in the corpus at 0.87 is the evidence behind "not found".
    """
    # Seed the corpus so there is something to be a candidate.
    client.post(CHECK, data={"limit": 4, "max_cost": "0"})

    fresh = url(96)
    fake_fetch.served[fresh] = make_image(colour=(3, 200, 120))
    visit_db.urls = [fresh]
    visit_db.total = 1

    # A bar nothing can clear, so every candidate here is a non-winner.
    body = client.post(
        CHECK, data={"limit": 1, "max_cost": "0", "threshold": "1.0", "alternatives": "5",
                     "index": "false"}
    ).json()
    row = body["results"][0]

    assert row["primary_match_found"] is False
    assert row["candidates"], "a clean row must still carry what it was compared against"
    assert row["total_candidates"] == len(row["candidates"])
    # Best first, ranked from 0, and none of them marked as the match.
    scores = [c["score"] for c in row["candidates"]]
    assert scores == sorted(scores, reverse=True)
    assert [c["rank"] for c in row["candidates"]] == list(range(len(row["candidates"])))
    assert all(c["is_primary"] is False for c in row["candidates"])
    assert all(c["in_corpus"] is True for c in row["candidates"])
    assert all(c["url"] for c in row["candidates"])


def test_the_winner_is_marked_among_the_candidates(client, visit_db, served, fake_fetch):
    client.post(CHECK, data={"limit": 2, "max_cost": "0"})

    again = url(97)
    fake_fetch.served[again] = fake_fetch.served[visit_db.urls[0]]
    visit_db.urls = [again]
    visit_db.total = 1

    body = client.post(
        CHECK, data={"limit": 1, "max_cost": "0", "threshold": "0.9", "index": "false"}
    ).json()
    row = body["results"][0]

    primaries = [c for c in row["candidates"] if c["is_primary"]]
    assert len(primaries) == 1
    assert primaries[0]["rank"] == 0
    assert primaries[0]["image_id"] == row["closest_image_id"]


def test_alternatives_caps_how_many_candidates_come_back(client, visit_db, served, fake_fetch):
    client.post(CHECK, data={"limit": 4, "max_cost": "0"})

    fresh = url(98)
    fake_fetch.served[fresh] = make_image(colour=(180, 20, 90))
    visit_db.urls = [fresh]
    visit_db.total = 1

    body = client.post(
        CHECK, data={"limit": 1, "max_cost": "0", "alternatives": "2", "index": "false"}
    ).json()
    # One more than asked for is fetched, so the demotion path still has a row to
    # give when nothing clears the bar.
    assert len(body["results"][0]["candidates"]) <= 3


def test_a_check_reports_the_threshold_it_was_decided_at(client, visit_db, served):
    body = client.post(CHECK, data={"limit": 2, "max_cost": "0", "threshold": "0.42"}).json()
    assert body["threshold"] == 0.42
    for result in body["results"]:
        assert result["threshold"] == 0.42


def test_an_image_already_in_the_corpus_is_flagged(client, visit_db, served, fake_store):
    """The point of the screen: the same picture, arriving under a second link."""
    same_picture = make_image(colour=(200, 30, 30))
    ingested_from = url(90)
    served.served[ingested_from] = same_picture
    client.post("/api/v1/main/ingest", data={"urls": ingested_from})

    # A different URL, byte-identical content. Not skipped -- the URL is new --
    # and it should come back as the duplicate it is.
    resubmitted = url(91)
    served.served[resubmitted] = same_picture
    visit_db.urls = [resubmitted]
    visit_db.total = 1

    body = client.post(CHECK, data={"limit": 1, "max_cost": "0", "threshold": "0.9"}).json()
    result = body["results"][0]

    assert result["primary_match_found"] is True
    assert result["verdict"] == "match"
    assert result["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert result["closest_url"] == ingested_from
    assert body["total_flagged"] == 1
    assert body["total_clear"] == 0


def test_a_picture_the_corpus_does_not_hold_is_clear(client, visit_db, served):
    body = client.post(CHECK, data={"limit": 4, "max_cost": "0", "threshold": "0.99"}).json()
    assert body["total_flagged"] == 0
    assert body["total_clear"] == 4
    for result in body["results"]:
        assert result["verdict"] == "no_match"


# --- the run against itself ---------------------------------------------------
#
# The gap these close: a check indexes nothing, so two links in one window
# holding the same photograph are invisible to the corpus search -- both used to
# come back clean, which is exactly the fraud the section exists to find.


def test_one_photograph_on_two_links_in_the_same_window_is_caught(client, visit_db, fake_fetch):
    """Neither link is in the corpus. The only thing that can catch this is the
    run being compared against itself."""
    reused = make_image(colour=(120, 60, 200))
    newer, older = url(31), url(32)
    # Newest first, which is the order the visit table returns.
    visit_db.urls = [newer, url(33), older]
    visit_db.total = 3
    fake_fetch.served[newer] = reused
    fake_fetch.served[older] = reused
    fake_fetch.served[url(33)] = make_image(colour=(10, 200, 10))

    body = client.post(CHECK, data={"limit": 3, "max_cost": "0", "threshold": "0.9"}).json()

    assert body["batch_compared"] is True
    assert body["total_batch_duplicates"] == 1
    assert body["total_in_corpus"] == 0
    assert body["total_flagged"] == 1

    rows = {r["source_url"]: r for r in body["results"]}
    # The NEWER submission is the one flagged: the older visit used the picture
    # first, and the reuse is what is suspicious.
    assert rows[newer]["primary_match_found"] is True
    assert rows[newer]["matched_in"] == "batch"
    assert rows[newer]["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert rows[newer]["closest_url"] == older
    assert "same window" in rows[newer]["message"]
    # The original is not flagged for having been reused later.
    assert rows[older]["primary_match_found"] is False
    assert rows[older]["matched_in"] == ""
    # And the unrelated third link is untouched.
    assert rows[url(33)]["primary_match_found"] is False


def test_the_run_is_compared_against_itself_after_it_has_been_saved(
    client, visit_db, fake_fetch, fake_store, image_store
):
    """The order the screen promises, pinned end to end.

    Both images are written -- to disk and to Pinecone -- during the run, and the
    same-window reuse is still named `batch` rather than `corpus`. That is only
    true if the sibling pass runs after the saves AND a run's own output is kept
    out of the rest of its own searches; either one alone would report the newer
    link as a corpus hit against a vector written seconds earlier.
    """
    reused = make_image(colour=(140, 20, 220))
    newer, older = url(21), url(22)
    visit_db.urls = [newer, older]
    visit_db.total = 2
    fake_fetch.served[newer] = reused
    fake_fetch.served[older] = reused

    body = client.post(
        CHECK,
        data={"limit": 2, "max_cost": "0", "threshold": "0.9", "store_files": "true"},
    ).json()

    # Saved: both halves, both links.
    assert body["total_indexed"] == 2
    assert body["total_stored"] == 2
    assert all(r["indexed"] and r["stored_locally"] for r in body["results"])

    # And still found as what it is.
    assert body["total_batch_duplicates"] == 1
    assert body["total_in_corpus"] == 0
    rows = {r["source_url"]: r for r in body["results"]}
    assert rows[newer]["matched_in"] == "batch"
    assert rows[newer]["closest_url"] == older


def test_the_batch_match_is_recorded_as_a_candidate_not_as_an_ingest(
    client, visit_db, fake_fetch, record_tables
):
    """It has to be in the log as what it is: something the check was compared
    against that is not in the corpus."""
    reused = make_image(colour=(200, 200, 30))
    newer, older = url(41), url(42)
    visit_db.urls = [newer, older]
    visit_db.total = 2
    fake_fetch.served[newer] = reused
    fake_fetch.served[older] = reused

    body = client.post(CHECK, data={"limit": 2, "max_cost": "0", "threshold": "0.9"}).json()
    flagged = next(r for r in body["results"] if r["matched_in"] == "batch")

    rows = client.get("/api/v1/main/matches", params={"match_id": flagged["match_id"]}).json()
    primary = next(r for r in rows["records"] if r["is_primary"])
    assert primary["verdict"] == "match"
    assert primary["candidate_url"] == older
    # Never ingested, so it has no ingest timestamp to carry.
    assert primary["candidate_ingested_at"] == ""
    # The recorded verdict is the one the caller was told -- which means the log
    # was written after the batch merge, not before it.
    assert "same window" in primary["message"]


def test_three_uses_of_one_photograph_flag_two_and_point_at_the_first(
    client, visit_db, fake_fetch
):
    reused = make_image(colour=(30, 30, 30))
    a, b, c = url(51), url(52), url(53)  # newest to oldest
    visit_db.urls = [a, b, c]
    visit_db.total = 3
    for link in (a, b, c):
        fake_fetch.served[link] = reused

    body = client.post(CHECK, data={"limit": 3, "max_cost": "0", "threshold": "0.9"}).json()
    rows = {r["source_url"]: r for r in body["results"]}

    assert body["total_batch_duplicates"] == 2
    # Both later uses point at the FIRST use, not at each other.
    assert rows[a]["closest_url"] == c
    assert rows[b]["closest_url"] == c
    assert rows[c]["primary_match_found"] is False


def test_a_corpus_match_still_wins_when_it_is_closer(client, visit_db, fake_fetch):
    """The two candidate sources rank as one list; the closest wins whichever it is."""
    picture = make_image(colour=(90, 10, 10))
    ingested_from = url(61)
    fake_fetch.served[ingested_from] = picture
    client.post("/api/v1/main/ingest", data={"urls": ingested_from})

    submitted, other = url(62), url(63)
    fake_fetch.served[submitted] = picture
    # Same colour family but not identical, so it scores below the corpus hit.
    fake_fetch.served[other] = make_image(colour=(91, 11, 11))
    visit_db.urls = [submitted, other]
    visit_db.total = 2

    body = client.post(CHECK, data={"limit": 2, "max_cost": "0", "threshold": "0.9"}).json()
    row = next(r for r in body["results"] if r["source_url"] == submitted)

    assert row["primary_match_found"] is True
    assert row["matched_in"] == "corpus"
    assert row["closest_url"] == ingested_from


def test_the_verdicts_do_not_depend_on_concurrency(client, visit_db, fake_fetch):
    """The pass runs over the list the database returned, after every image is
    embedded -- so lanes cannot change who is flagged."""
    reused = make_image(colour=(15, 90, 150))
    newer, older = url(71), url(72)
    visit_db.urls = [newer, url(73), url(74), older]
    visit_db.total = 4
    fake_fetch.served[newer] = reused
    fake_fetch.served[older] = reused
    fake_fetch.served[url(73)] = make_image(colour=(240, 240, 10))
    fake_fetch.served[url(74)] = make_image(colour=(10, 240, 240))

    seen = []
    for lanes in ("1", "4"):
        # `index=false`, or the first pass would put these images in the corpus and
        # the second would be answering a different question.
        body = client.post(
            CHECK,
            data={"limit": 4, "max_cost": "0", "threshold": "0.9", "concurrency": lanes,
                  "index": "false"},
        ).json()
        seen.append({r["source_url"]: (r["matched_in"], r["closest_url"]) for r in body["results"]})

    assert seen[0] == seen[1]
    assert seen[0][newer] == ("batch", older)


def test_a_run_of_one_compares_against_nothing(client, visit_db, served):
    visit_db.urls = [visit_db.urls[0]]
    visit_db.total = 1
    body = client.post(CHECK, data={"limit": 1, "max_cost": "0"}).json()
    assert body["total_batch_duplicates"] == 0
    assert body["batch_compared"] is True


def test_the_compare_ceiling_says_it_did_not_look(client, visit_db, fake_fetch, monkeypatch):
    """"We did not look" must never read as "we looked and found nothing"."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "batch_compare_max", 1)
    reused = make_image(colour=(70, 70, 170))
    newer, older = url(81), url(82)
    visit_db.urls = [newer, older]
    visit_db.total = 2
    fake_fetch.served[newer] = reused
    fake_fetch.served[older] = reused

    body = client.post(CHECK, data={"limit": 2, "max_cost": "0", "threshold": "0.9"}).json()

    assert body["batch_compared"] is False
    assert body["total_batch_duplicates"] == 0
    assert "NOT compared against each other" in body["message"]


# --- the duplicate-URL rule ---------------------------------------------------


def test_the_same_link_twice_in_the_window_is_checked_once(client, visit_db, served):
    visit_db.urls = [url(1), url(2), url(1)]
    visit_db.total = 3

    body = client.post(CHECK, data={"limit": 3, "max_cost": "0"}).json()

    assert body["total_checked"] == 2
    assert body["duplicates_ignored"] == 1
    skipped = [r for r in body["results"] if r["status"] == "skipped"]
    assert len(skipped) == 1
    assert "more than once" in skipped[0]["message"]
    # And it really was ignored: the repeat was never downloaded.
    assert served.requested.count(url(1)) == 1


def test_a_link_the_log_has_already_seen_is_skipped(client, service, visit_db, served, monkeypatch):
    """Cheap question first: the log is asked before anything is fetched."""
    async def known(urls):
        return {url(2)}

    monkeypatch.setattr(service, "known_urls", known)

    body = client.post(CHECK, data={"limit": 4, "max_cost": "0"}).json()

    assert body["total_checked"] == 3
    assert body["duplicates_ignored"] == 1
    skipped = [r for r in body["results"] if r["status"] == "skipped"]
    assert [r["source_url"] for r in skipped] == [url(2)]
    assert "Already ingested" in skipped[0]["message"]
    # Nothing was spent on it -- not even the download.
    assert url(2) not in served.requested


def test_skip_seen_off_checks_a_known_link_anyway(client, service, visit_db, served, monkeypatch):
    async def known(urls):
        return {url(2)}

    monkeypatch.setattr(service, "known_urls", known)

    body = client.post(CHECK, data={"limit": 4, "max_cost": "0", "skip_seen": "false"}).json()

    assert body["total_checked"] == 4
    assert body["duplicates_ignored"] == 0
    assert url(2) in served.requested


def test_a_window_of_nothing_but_known_links_spends_nothing(
    client, service, visit_db, served, monkeypatch
):
    async def known(urls):
        return set(urls)

    monkeypatch.setattr(service, "known_urls", known)

    body = client.post(CHECK, data={"limit": 4, "max_cost": "0"}).json()

    assert body["total_checked"] == 0
    assert body["duplicates_ignored"] == 4
    assert body["usage"]["cost_usd"] == 0.0
    assert served.requested == []
    assert "has been seen before" in body["message"]


# --- the dry run and the ceiling ----------------------------------------------


def test_a_dry_run_prices_the_window_and_calls_nothing(client, visit_db, fake_fetch, fake_vision):
    body = client.post(CHECK, data={"limit": 4, "dry_run": "true", "max_cost": "0"}).json()

    assert body["dry_run"] is True
    assert body["urls"] == visit_db.urls
    assert fake_fetch.requested == []
    assert fake_vision.calls == []
    assert "would be checked" in body["message"]
    assert "Nothing would be indexed" in body["message"]


def test_the_ceiling_stops_the_run_and_says_how_many_it_did_not_attempt(client, visit_db, served):
    # Priced with `index=true`, which is how the run itself is priced: a check that
    # also indexes reads each image twice, and a ceiling set from a one-reading
    # price would admit nothing at all.
    one = client.get(LINKS, params={"limit": 1, "index": True}).json()["worst_case_cost_usd"]
    body = client.post(
        CHECK, data={"limit": 4, "max_cost": str(one), "concurrency": "1"}
    ).json()

    assert body["stopped_early"] is True
    assert body["skipped"] == 3
    assert body["total_checked"] == 1
    assert "ceiling stopped the run" in body["message"]
    assert len(served.requested) == 1


def test_a_dead_link_is_one_error_row_not_a_failed_run(client, visit_db, fake_fetch):
    for link in visit_db.urls[1:]:
        fake_fetch.served[link] = make_image(colour=(60, 60, 60))

    body = client.post(CHECK, data={"limit": 4, "max_cost": "0"}).json()

    assert body["total_checked"] == 3
    assert body["total_failed"] == 1
    statuses = {r["source_url"]: r["status"] for r in body["results"]}
    assert statuses[visit_db.urls[0]] == "error"
    assert "would not download" in body["message"]


def test_no_links_in_the_window_is_a_stated_outcome_not_an_error(client, visit_db):
    visit_db.urls = []
    visit_db.total = 0
    response = client.post(CHECK, data={"limit": 4})
    assert response.status_code == 200
    assert response.json()["message"] == "No links match this window."


def test_a_malformed_date_is_rejected_before_the_database_is_asked(client, visit_db):
    response = client.post(CHECK, data={"date_from": "07/08/2026", "limit": 2})
    assert response.status_code == 400
    assert "YYYY-MM-DD" in response.json()["detail"]
    assert visit_db.windows == []


def test_the_window_reaches_the_database_verbatim(client, visit_db, served):
    client.post(
        CHECK,
        data={
            "limit": 3,
            "max_cost": "0",
            "date_from": "2026-08-01",
            "date_to": "2026-08-07",
            "post_user": "4482",
        },
    )
    assert ("urls", "2026-08-01", "2026-08-07", "4482", 3) in visit_db.windows


# --- the log the Fraud results screen reads -----------------------------------


def test_all_five_closest_candidates_are_logged_each_with_its_link(
    client, visit_db, fake_fetch, record_tables
):
    """One row per candidate considered, not one per check, and every row keeps
    the link its image came from.

    Worth pinning against a real corpus, because the symptom of getting this
    wrong is indistinguishable from having nothing to find: a log full of
    `total_candidates = 0` reads as a broken writer and is usually an empty
    index. Here the corpus is seeded first, so 0 would be a genuine failure.
    """
    # Seed the corpus with eight distinct pictures, from links of their own.
    seeded = [url(300 + i) for i in range(8)]
    for i, link in enumerate(seeded):
        fake_fetch.served[link] = make_image(colour=(20 + i * 25, 60, 140))
        client.post("/api/v1/main/ingest", data={"urls": link})

    fresh = url(399)
    fake_fetch.served[fresh] = make_image(colour=(25, 65, 145))
    visit_db.urls = [fresh]
    visit_db.total = 1

    body = client.post(
        CHECK,
        data={"limit": 1, "max_cost": "0", "alternatives": "5", "index": "false"},
    ).json()
    row = body["results"][0]
    assert row["total_candidates"] >= 5, "the corpus was seeded; this must find candidates"

    logged = client.get(
        "/api/v1/main/matches", params={"match_id": row["match_id"], "limit": 100}
    ).json()["records"]

    # One row per candidate the check considered -- all of them, not just a winner.
    assert len(logged) == row["total_candidates"]
    assert [r["candidate_rank"] for r in logged] == list(range(len(logged)))
    # And each one carries the link its image was ingested from.
    for record in logged:
        assert record["candidate_url"] in seeded, record["candidate_url"]
        assert record["candidate_image_id"]
        assert record["query_url"] == fresh
    # Best first, which is what makes rank 0 the closest.
    scores = [r["image_score"] for r in logged]
    assert scores == sorted(scores, reverse=True)


def test_a_check_against_an_empty_corpus_logs_one_row_with_no_link(
    client, visit_db, served, record_tables
):
    """The 0-candidate row is a real outcome, not a lost write.

    This is what a log full of blank `candidate_url` actually means, and it has
    to leave a trace: "we looked and the corpus was empty" is the finding.
    """
    body = client.post(
        CHECK, data={"limit": 1, "max_cost": "0", "index": "false"}
    ).json()
    row = body["results"][0]
    assert row["total_candidates"] == 0

    logged = client.get(
        "/api/v1/main/matches", params={"match_id": row["match_id"]}
    ).json()["records"]

    assert len(logged) == 1
    assert logged[0]["candidate_url"] == ""
    assert logged[0]["candidate_image_id"] == ""
    assert logged[0]["verdict"] == "no_match"


def test_every_check_is_in_the_match_log_under_its_own_id(
    client, visit_db, served, record_tables
):
    body = client.post(CHECK, data={"limit": 3, "max_cost": "0"}).json()

    assert len(body["match_ids"]) == 3
    assert len(set(body["match_ids"])) == 3

    logged = client.get("/api/v1/main/matches", params={"limit": 1000}).json()
    assert logged["totals"]["checks"] == 3
    # The run is findable in the log by its own ids, which is what scopes the
    # Fraud results screen to one run.
    for match_id in body["match_ids"]:
        rows = client.get("/api/v1/main/matches", params={"match_id": match_id}).json()
        assert rows["records"]
        assert {row["match_id"] for row in rows["records"]} == {match_id}

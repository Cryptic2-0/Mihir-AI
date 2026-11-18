"""The screen's own endpoints: the visit-database ingest, and the corpus.

No socket is opened here either. `get_visit_db` is replaced with a fake that
answers with a fixed list of links and remembers the window it was asked for,
and `fetch_image` serves canned bytes, so what is under test is the pricing,
the ceiling and the shape of the answer -- not MySQL, and not httpx.
"""
import pytest

from tests.conftest import make_image

LINKS = "/api/v1/main/db/links"
DB_INGEST = "/api/v1/main/db/ingest"
CORPUS = "/api/v1/main/corpus"
MATCH = "/api/v1/main/match"

BASE = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4482-2331526"


def url(n: int) -> str:
    return f"{BASE}{n:02d}-0913.png"


class FakeVisitDb:
    """Answers with `urls`, and records every window it was asked about."""

    def __init__(self, urls, total=None):
        self.urls = list(urls)
        self.total = len(self.urls) if total is None else total
        self.windows = []

    def count(self, date_from=None, date_to=None, post_user=None):
        self.windows.append(("count", date_from, date_to, post_user))
        return self.total

    def latest_urls(self, limit, date_from=None, date_to=None, post_user=None):
        self.windows.append(("urls", date_from, date_to, post_user, limit))
        return self.urls[:limit]


@pytest.fixture
def visit_db(monkeypatch):
    """Install a fake visit database. The test fills in `.urls` afterwards."""
    db = FakeVisitDb([url(i) for i in range(1, 7)])
    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: db)
    return db


@pytest.fixture
def fake_fetch(monkeypatch):
    """Serve canned bytes for every link, with a per-URL colour so the vectors differ."""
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
def all_links_served(fake_fetch, visit_db):
    for i, link in enumerate(visit_db.urls):
        fake_fetch.served[link] = make_image(colour=(10 + i * 7, 40, 90))
    return fake_fetch


# --- counting the window ------------------------------------------------------


def test_links_counts_the_window_and_prices_it(client, visit_db):
    visit_db.total = 1284
    response = client.get(LINKS, params={"date_from": "2026-08-01", "date_to": "2026-08-07",
                                         "limit": 250})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total"] == 1284
    # The limit is the cap, so this is what the estimate is multiplied by.
    assert body["selected"] == 250
    assert body["expected_cost_usd"] == pytest.approx(body["cost_per_image_usd"] * 250, rel=1e-6)
    # The worst case reserves two vision calls at the output cap, so it is
    # strictly the larger number -- that is the whole point of showing both.
    assert body["worst_case_cost_usd"] > body["expected_cost_usd"]
    assert visit_db.windows == [("count", "2026-08-01", "2026-08-07", None)]


def test_a_window_smaller_than_the_limit_prices_what_is_there(client, visit_db):
    visit_db.total = 12
    body = client.get(LINKS, params={"limit": 250}).json()
    assert body["selected"] == 12


def test_turning_the_probe_off_is_a_fifteenth_of_the_cost(client, visit_db, monkeypatch):
    from app.config import get_settings

    # The fifteenth is Gemini's: the default probe is Claude now, which costs less.
    monkeypatch.setattr(get_settings(), "gemini_vision_model", "gemini-2.5-flash")
    visit_db.total = 100
    with_scene = client.get(LINKS, params={"limit": 100, "scene": True}).json()
    without = client.get(LINKS, params={"limit": 100, "scene": False}).json()

    assert without["scene"] is False
    assert without["expected_cost_usd"] < with_scene["expected_cost_usd"] / 10


def test_a_malformed_date_is_the_callers_error_not_an_empty_window(client, visit_db):
    response = client.get(LINKS, params={"date_from": "07/08/2026"})
    assert response.status_code == 400
    assert "YYYY-MM-DD" in response.json()["detail"]
    # Rejected before the database was asked anything.
    assert visit_db.windows == []


def test_no_database_configured_is_503_not_500(client, monkeypatch):
    from app.core.visit_db import VisitDatabaseError

    def missing():
        raise VisitDatabaseError("DB_HOST is not set, so there is no visit database to read.")

    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", missing)
    response = client.get(LINKS)
    assert response.status_code == 503
    assert "DB_HOST" in response.json()["detail"]


# --- the dry run --------------------------------------------------------------


def test_a_dry_run_fetches_nothing_and_calls_no_model(client, visit_db, fake_fetch, fake_vision):
    response = client.post(DB_INGEST, data={"limit": 6, "dry_run": "true", "max_cost": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["dry_run"] is True
    assert body["urls"] == visit_db.urls
    assert body["results"] == []
    assert fake_fetch.requested == []
    assert fake_vision.calls == []
    assert "would be ingested" in body["message"]


def test_a_dry_run_says_when_the_ceiling_would_stop_it(client, visit_db):
    # A ceiling of one image's worst case admits exactly one of the six.
    one = client.get(LINKS, params={"limit": 1}).json()["worst_case_cost_usd"]
    body = client.post(DB_INGEST, data={"limit": 6, "dry_run": "true",
                                        "max_cost": str(one)}).json()

    assert body["stopped_early"] is True
    assert body["skipped"] == 5
    assert "would stop early" in body["message"]


def test_a_dry_run_cannot_also_reset_the_index(client, visit_db):
    response = client.post(DB_INGEST, data={"limit": 2, "dry_run": "true", "reset": "true",
                                            "reset_confirm": "DELETE"})
    assert response.status_code == 400
    assert "writes nothing" in response.json()["detail"]


# --- the run itself -----------------------------------------------------------


def test_the_run_ingests_the_window_and_logs_every_link(client, visit_db, all_links_served, record_tables):
    response = client.post(DB_INGEST, data={"limit": 6, "max_cost": "0"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total_processed"] == 6
    assert body["total_failed"] == 0
    assert body["stopped_early"] is False
    assert [r["source_url"] for r in body["results"]] == visit_db.urls
    assert body["usage"]["cost_usd"] > 0

    logged = client.get("/api/v1/main/urls").json()
    assert {row["source_url"] for row in logged["records"]} == set(visit_db.urls)


def test_the_window_reaches_the_database_verbatim(client, visit_db, all_links_served):
    client.post(DB_INGEST, data={"limit": 3, "max_cost": "0", "date_from": "2026-08-01",
                                 "date_to": "2026-08-07", "post_user": "4482"})
    assert ("urls", "2026-08-01", "2026-08-07", "4482", 3) in visit_db.windows


def test_the_ceiling_stops_the_run_and_says_how_many_it_did_not_attempt(
    client, visit_db, all_links_served
):
    # A ceiling of exactly one worst case. The first image reserves all of it;
    # by the time the second is considered, what the first actually spent is
    # already committed, so nothing more fits however cheap it turned out to be.
    one = client.get(LINKS, params={"limit": 1}).json()["worst_case_cost_usd"]
    body = client.post(DB_INGEST, data={"limit": 6, "max_cost": str(one),
                                        "concurrency": "1"}).json()

    assert body["stopped_early"] is True
    assert body["skipped"] == 5
    assert len(body["results"]) == 1
    assert "ceiling stopped the run" in body["message"]
    # And it really did stop: nothing beyond the ceiling was even downloaded.
    assert len(all_links_served.requested) == 1


def test_a_dead_link_does_not_take_the_batch_down(client, visit_db, fake_fetch):
    for link in visit_db.urls[1:]:
        fake_fetch.served[link] = make_image(colour=(90, 90, 90))

    body = client.post(DB_INGEST, data={"limit": 6, "max_cost": "0"}).json()
    assert body["total_processed"] == 5
    assert body["total_failed"] == 1
    statuses = {r["source_url"]: r["status"] for r in body["results"]}
    assert statuses[visit_db.urls[0]] == "error"


def test_turning_the_probe_off_skips_the_vision_call_entirely(
    client, visit_db, all_links_served, fake_vision
):
    body = client.post(DB_INGEST, data={"limit": 2, "max_cost": "0", "scene": "false"}).json()

    assert body["total_processed"] == 2
    assert fake_vision.calls == []
    for result in body["results"]:
        assert result["usage"]["vision_input_tokens"] == 0
        assert result["scene"]["status"] == "disabled"


def test_no_links_in_the_window_is_a_stated_outcome_not_an_error(client, visit_db):
    visit_db.urls = []
    visit_db.total = 0
    response = client.post(DB_INGEST, data={"limit": 6})
    assert response.status_code == 200
    assert response.json()["message"] == "No links match this window."


# --- the reset ----------------------------------------------------------------


def test_reset_without_the_confirmation_is_refused(client, visit_db, all_links_served):
    response = client.post(DB_INGEST, data={"limit": 2, "reset": "true"})
    assert response.status_code == 400
    assert "DELETE" in response.json()["detail"]


def test_reset_empties_the_namespace_before_the_run(
    client, visit_db, all_links_served, fake_store, monkeypatch
):
    fake_store.upsert(ids=["stale"], embeddings=[[0.1] * 8], metadatas=[{}])
    monkeypatch.setattr("app.core.vector_store.get_vector_store", lambda: fake_store)

    body = client.post(DB_INGEST, data={"limit": 2, "max_cost": "0", "reset": "true",
                                        "reset_confirm": "DELETE"}).json()

    assert body["reset"] is True
    assert "stale" not in fake_store.records
    # The two it just ingested are there, so the wipe happened first, not last.
    assert fake_store.count() == 2
    assert body["message"].startswith("Index emptied first.")


# --- indexing the query -------------------------------------------------------


def test_a_match_adds_nothing_by_default(client, fake_fetch, fake_store):
    fake_fetch.served[url(1)] = make_image(colour=(1, 2, 3))
    before = fake_store.count()
    body = client.post(MATCH, data={"url": url(1)}).json()

    assert body["query_indexed"] is False
    assert fake_store.count() == before


def test_index_query_adds_the_query_after_the_search(client, fake_fetch, fake_store, record_tables):
    fake_fetch.served[url(1)] = make_image(colour=(4, 5, 6))
    body = client.post(MATCH, data={"url": url(1), "index_query": "true"}).json()

    assert body["query_indexed"] is True
    # Added after the search ran, so it cannot have been its own match.
    assert body["primary_match"] is None
    assert body["alternatives"] == []
    assert fake_store.exists(body["query"]["image_id"])
    assert "was also indexed" in body["message"]

    # And it is in the URL log, like any other ingest.
    logged = client.get("/api/v1/main/urls").json()
    assert [row["source_url"] for row in logged["records"]] == [url(1)]


def test_an_indexed_query_is_found_by_the_next_match(client, fake_fetch, fake_store):
    """It comes back at 1.0 -- and as the image itself, not as a duplicate.

    The second check is the SAME LINK, so what it finds is its own copy. It is
    reported (`self_match`, and the candidate carries `same_url`) and it is not
    a finding: the threshold is applied to the best score among candidates that
    are not this link's own copy, and here there are none.
    """
    fake_fetch.served[url(1)] = make_image(colour=(7, 8, 9))
    first = client.post(MATCH, data={"url": url(1), "index_query": "true"}).json()

    second = client.post(MATCH, data={"url": url(1), "reuse_recorded": "false"}).json()
    assert second["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert second["self_match"] is True
    assert second["primary_match"] is None
    hit = next(c for c in second["alternatives"] if c["same_url"])
    assert hit["image_id"] == first["query"]["image_id"]


# --- the corpus ---------------------------------------------------------------


def test_corpus_is_empty_before_anything_is_ingested(client):
    body = client.get(CORPUS).json()
    assert body["total_images"] == 0
    assert body["subject_mix"] == []
    assert body["avg_cost_per_image_usd"] == 0.0
    # The field count is a property of the questionnaire, not of the corpus.
    assert body["field_count"] > 0


def test_corpus_counts_subjects_and_splits_the_bill(
    client, visit_db, all_links_served, scene_records
):
    # `scene_records` for the skip: the corpus view is a read of `image_scenes`
    # joined to `image_urls`, and without a record database it is empty.
    client.post(DB_INGEST, data={"limit": 4, "max_cost": "0"})
    body = client.get(CORPUS).json()

    assert body["total_images"] == 4
    assert body["total_embeddings"] == 4
    assert sum(slice_["count"] for slice_ in body["subject_mix"]) == 4
    assert body["subject_mix"][0]["share"] == pytest.approx(1.0)

    keys = [line["key"] for line in body["cost_mix"]]
    assert set(keys) == {
        "vision_output_tokens", "vision_input_tokens", "image_embed_tokens",
    }
    # Largest line first, and the shares account for the whole bill.
    shares = [line["share"] for line in body["cost_mix"]]
    assert shares == sorted(shares, reverse=True)
    assert sum(shares) == pytest.approx(1.0)
    assert body["avg_cost_per_image_usd"] == pytest.approx(body["total_cost_usd"] / 4)


def test_corpus_prices_claude_tokens_on_lines_of_their_own(client, service, monkeypatch):
    """Claude's tokens are billed at Claude's rates, and the spend is the lines' sum.

    Fake totals rather than an ingest: what is under test is the pricing of a
    total that holds both families, which an ingest on one model cannot make.
    """
    async def totals():
        return {
            "vision_input_tokens": 1_000_000, "vision_output_tokens": 0,
            "vision_thought_tokens": 0, "image_embed_tokens": 1_000_000,
            "claude_input_tokens": 2_000_000, "claude_output_tokens": 1_000_000,
            "images": 10,
        }

    monkeypatch.setattr(service, "scene_usage_totals", totals)
    body = client.get(CORPUS).json()
    lines = {line["key"]: line for line in body["cost_mix"]}

    assert lines["claude_input_tokens"]["label"] == "Claude input"
    assert lines["claude_input_tokens"]["count"] == 2_000_000
    assert lines["claude_input_tokens"]["value"] == pytest.approx(0.20)
    assert lines["claude_output_tokens"]["label"] == "Claude output"
    assert lines["claude_output_tokens"]["count"] == 1_000_000
    assert lines["claude_output_tokens"]["value"] == pytest.approx(0.50)
    assert lines["vision_input_tokens"]["value"] == pytest.approx(0.30)

    # The spend is the sum of the lines, the shares account for all of it, and
    # the token total counts the Claude tokens too.
    assert body["total_cost_usd"] == pytest.approx(sum(line["value"] for line in body["cost_mix"]))
    assert body["total_cost_usd"] == pytest.approx(0.20 + 0.50 + 0.30 + 0.45)
    assert sum(line["share"] for line in body["cost_mix"]) == pytest.approx(1.0)
    assert body["total_tokens"] == 5_000_000
    assert body["avg_cost_per_image_usd"] == pytest.approx(body["total_cost_usd"] / 10)

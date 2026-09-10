"""Serving a match out of the log instead of paying to derive it again.

`POST /main/match` asks the cheap question first: has this exact link been
checked before, and does that check still answer what is being asked now? A hit
costs one indexed lookup and one index count, against a download, an image embed
and a vision call.

**The interesting half of this file is what is NOT reused.** Finding the URL is
not enough, and every test below that asserts a *re*-check is guarding a way a
recorded answer can be quietly wrong -- above all a "no match" recorded when the
corpus was smaller, which would report a picture as clean because it was clean
last week. That is the exact failure the fraud check exists to prevent, so it is
the one with the most tests.

The fakes are `test_main_api.py`'s -- no socket, no model call -- and every test
runs against a real record table (SQLite when there is no MySQL), because the
whole feature is a database lookup.
"""
import pytest

from tests.conftest import make_image
from tests.test_main_api import INGEST, MATCH, MATCHES, OTHER_URL, SAMPLE_URL, fake_fetch  # noqa: F401


def _seed_a_duplicate(client, fake_fetch):  # noqa: F811
    """Ingest one picture, then submit it again under a second link.

    Leaves a recorded check with a verdict of `match`, which is the row the
    reuse path is allowed to serve.
    """
    image = make_image(colour=(41, 120, 200))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = image
    first = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert first["primary_match_found"] is True, "the fixture itself must produce a match"
    assert first["from_record"] is False
    return first


# --- the hit ------------------------------------------------------------------


def test_a_link_already_checked_is_answered_from_the_log(
    client, fake_fetch, fake_vision, record_tables  # noqa: F811
):
    first = _seed_a_duplicate(client, fake_fetch)
    fake_fetch.requested.clear()
    fake_vision.calls.clear()

    second = client.post(MATCH, data={"url": OTHER_URL}).json()

    assert second["from_record"] is True
    assert second["checked_at"], "a recorded answer has to say when it was produced"
    # Nothing was spent: no download, no vision call, no bill.
    assert fake_fetch.requested == []
    assert fake_vision.calls == []
    assert second["usage"]["cost_usd"] == 0.0
    # And it is the same answer, not a summary of one.
    assert second["primary_match_found"] == first["primary_match_found"]
    assert second["primary_match"]["image_id"] == first["primary_match"]["image_id"]
    assert second["threshold"] == first["threshold"]
    assert second["match_id"] == first["match_id"]


def test_the_recorded_answer_carries_every_candidate_with_its_link(
    client, fake_fetch, record_tables  # noqa: F811
):
    """The log stores one row per candidate, so the whole ranked list comes back."""
    picture = make_image(colour=(15, 90, 30))
    for i in range(4):
        link = f"https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/seed-{i}.png"
        fake_fetch.served[link] = make_image(colour=(15 + i * 30, 90, 30))
        client.post(INGEST, data={"urls": link})

    fake_fetch.served[OTHER_URL] = picture
    first = client.post(MATCH, data={"url": OTHER_URL, "alternatives": "3"}).json()
    second = client.post(MATCH, data={"url": OTHER_URL, "alternatives": "3"}).json()

    assert second["from_record"] is True
    fresh = ([first["primary_match"]] if first["primary_match"] else []) + first["alternatives"]
    kept = ([second["primary_match"]] if second["primary_match"] else []) + second["alternatives"]
    assert [c["image_id"] for c in kept] == [c["image_id"] for c in fresh]
    assert [c["url"] for c in kept] == [c["url"] for c in fresh]
    assert all(c["url"] for c in kept), "every candidate keeps the link it was ingested from"
    scores = [c["score"] for c in kept]
    assert scores == sorted(scores, reverse=True)


def test_a_no_match_is_reused_while_the_corpus_is_unchanged(
    client, fake_fetch, fake_vision, record_tables  # noqa: F811
):
    """Nothing was added since, so "nothing matched" is still the true answer."""
    fake_fetch.served[OTHER_URL] = make_image(colour=(200, 10, 10))
    first = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert first["primary_match_found"] is False

    fake_vision.calls.clear()
    second = client.post(MATCH, data={"url": OTHER_URL}).json()

    assert second["from_record"] is True
    assert second["primary_match_found"] is False
    assert fake_vision.calls == []


# --- what is deliberately NOT reused ------------------------------------------


def test_a_no_match_is_rechecked_once_the_corpus_has_grown(
    client, fake_fetch, record_tables  # noqa: F811
):
    """The load-bearing guard.

    A check found nothing *in the corpus as it stood*. Serving that again after
    the corpus has grown would report a picture as clean because it was clean
    before the thing it matches was indexed -- which is the whole fraud this
    service exists to catch.
    """
    picture = make_image(colour=(88, 44, 22))
    fake_fetch.served[OTHER_URL] = picture
    first = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert first["primary_match_found"] is False

    # Now index the very picture that link holds.
    fake_fetch.served[SAMPLE_URL] = picture
    client.post(INGEST, data={"urls": SAMPLE_URL})

    second = client.post(MATCH, data={"url": OTHER_URL}).json()

    assert second["from_record"] is False, "a stale clean verdict must never be served"
    assert second["primary_match_found"] is True
    assert second["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert OTHER_URL in fake_fetch.requested


def test_a_different_threshold_is_a_different_question(
    client, fake_fetch, record_tables  # noqa: F811
):
    _seed_a_duplicate(client, fake_fetch)
    fake_fetch.requested.clear()

    body = client.post(MATCH, data={"url": OTHER_URL, "threshold": "1.0"}).json()

    assert body["from_record"] is False
    assert body["threshold"] == 1.0
    assert OTHER_URL in fake_fetch.requested


def test_more_alternatives_than_were_recorded_is_a_recheck(
    client, fake_fetch, record_tables  # noqa: F811
):
    """A check that ranked 2 candidates cannot answer a request for 10."""
    _seed_a_duplicate(client, fake_fetch)
    client.post(MATCH, data={"url": OTHER_URL, "alternatives": "2"})
    fake_fetch.requested.clear()

    reused = client.post(MATCH, data={"url": OTHER_URL, "alternatives": "2"}).json()
    assert reused["from_record"] is True

    wider = client.post(MATCH, data={"url": OTHER_URL, "alternatives": "10"}).json()
    assert wider["from_record"] is False
    assert OTHER_URL in fake_fetch.requested


def test_a_different_filter_is_a_different_corpus(
    client, fake_fetch, record_tables  # noqa: F811
):
    _seed_a_duplicate(client, fake_fetch)
    fake_fetch.requested.clear()

    body = client.post(
        MATCH, data={"url": OTHER_URL, "filter_metadata": '{"source": "visit_db"}'}
    ).json()

    assert body["from_record"] is False
    assert OTHER_URL in fake_fetch.requested


def test_reuse_can_be_turned_off(client, fake_fetch, record_tables):  # noqa: F811
    _seed_a_duplicate(client, fake_fetch)
    fake_fetch.requested.clear()

    body = client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}).json()

    assert body["from_record"] is False
    assert OTHER_URL in fake_fetch.requested


def test_indexing_the_query_always_runs(client, fake_fetch, fake_store, record_tables):  # noqa: F811
    """`index_query` is a write. No recorded answer can have done it.

    The corpus does not grow here, and that is right rather than a miss: the
    query is byte-identical to the picture already indexed and an image is filed
    under a hash of its own bytes, so the upsert lands on the id it already had.
    What has to happen is the *work* -- the download and the write -- and that is
    what the reuse path would have skipped.
    """
    _seed_a_duplicate(client, fake_fetch)
    fake_fetch.requested.clear()

    body = client.post(MATCH, data={"url": OTHER_URL, "index_query": "true"}).json()

    assert body["from_record"] is False
    assert body["query_indexed"] is True
    assert OTHER_URL in fake_fetch.requested
    assert fake_store.exists(body["query"]["image_id"])


def test_indexing_a_new_query_grows_the_corpus(client, fake_fetch, fake_store, record_tables):  # noqa: F811
    """The same path with bytes the corpus has never held."""
    _seed_a_duplicate(client, fake_fetch)
    fresh = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI-fresh.png"
    fake_fetch.served[fresh] = make_image(colour=(3, 199, 77))
    before = fake_store.count()

    body = client.post(MATCH, data={"url": fresh, "index_query": "true"}).json()

    assert body["query_indexed"] is True
    assert fake_store.count() == before + 1


def test_a_link_never_checked_is_checked(client, fake_fetch, record_tables):  # noqa: F811
    fake_fetch.served[OTHER_URL] = make_image(colour=(5, 5, 5))
    body = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert body["from_record"] is False
    assert OTHER_URL in fake_fetch.requested


# --- the image finding itself --------------------------------------------------
#
# A link already ingested is in the corpus, so searching for it returns its own
# vector at 1.0000. That is not a duplicate, and reporting it as one buries
# whatever the picture actually resembles a place further down. The search is left
# alone; the URLs are compared afterwards.


def test_a_link_already_in_the_corpus_finds_itself_and_says_so(
    client, fake_fetch, record_tables  # noqa: F811
):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(90, 140, 60))
    client.post(INGEST, data={"urls": SAMPLE_URL})
    # Something else in the corpus, so there is a real runner-up to fall back to.
    other = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI-other.png"
    fake_fetch.served[other] = make_image(colour=(95, 145, 65))
    client.post(INGEST, data={"urls": other})

    body = client.post(
        MATCH, data={"url": SAMPLE_URL, "reuse_recorded": "false"}
    ).json()

    assert body["self_match"] is True
    # Nothing was dropped or re-ranked -- the 1.0000 hit is still in the list and
    # still marked -- but it does not satisfy the threshold. "Already submitted"
    # has to mean a different picture, and the runner-up here is well below the
    # bar, so the honest answer is that nothing was found.
    assert body["primary_match_found"] is False
    assert body["primary_match"] is None
    assert body["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert "found itself" in body["message"]
    # The self-hit and the closest OTHER image are both listed, and only one of
    # them is marked.
    everything = body["alternatives"]
    assert [c for c in everything if c["same_url"]], "the self-hit is still reported"
    others = [c for c in everything if not c["same_url"]]
    assert others, "a self-match must still show what else it resembles"
    assert max(c["score"] for c in others) < 1.0


def test_only_a_near_identical_hit_can_be_a_self_match(
    client, fake_fetch, record_tables  # noqa: F811
):
    """Below 0.99 the URLs are not even compared.

    Identity is what `same_url` claims, so the score has to support it. A
    candidate at 0.75 is not this image however its URL reads, and asserting
    otherwise would let a stray equal URL override the number.
    """
    from app.api.v1.main_api import SELF_MATCH_MIN_SCORE

    # Two different pictures, both ingested, then the second one checked. Its own
    # copy comes back at 1.0 and the other well below the bar.
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(10, 10, 10))
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = make_image(colour=(240, 10, 120))
    client.post(INGEST, data={"urls": OTHER_URL})

    body = client.post(
        MATCH, data={"url": OTHER_URL, "reuse_recorded": "false", "alternatives": "5"}
    ).json()

    ranked = ([body["primary_match"]] if body["primary_match"] else []) + body["alternatives"]
    for candidate in ranked:
        if candidate["same_url"]:
            assert candidate["score"] >= SELF_MATCH_MIN_SCORE
    # The one below the bar is never flagged, whatever its link says.
    assert all(
        not c["same_url"] for c in ranked if c["score"] < SELF_MATCH_MIN_SCORE
    )


def test_the_same_picture_under_a_different_link_is_a_real_duplicate(
    client, fake_fetch, record_tables  # noqa: F811
):
    """The case the URL comparison must NOT swallow.

    An image is filed under a hash of its own bytes, so this scores 1.0000
    against the identical id -- exactly like a self-match. The difference is the
    URL, and it is the whole difference: this one is the fraud.
    """
    image = make_image(colour=(210, 60, 20))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = image

    body = client.post(MATCH, data={"url": OTHER_URL}).json()

    assert body["self_match"] is False, "a different link is a duplicate, not a self-match"
    assert body["primary_match_found"] is True
    assert body["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert body["primary_match"]["same_url"] is False
    assert "found itself" not in body["message"]


def test_a_recorded_self_match_is_labelled_when_it_is_read_back(
    client, fake_fetch, record_tables  # noqa: F811
):
    """The log stores both URLs, so the same comparison works on a reused answer."""
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(30, 30, 160))
    client.post(INGEST, data={"urls": SAMPLE_URL})
    first = client.post(MATCH, data={"url": SAMPLE_URL, "reuse_recorded": "false"}).json()
    assert first["self_match"] is True

    second = client.post(MATCH, data={"url": SAMPLE_URL}).json()
    if second["from_record"]:
        assert second["self_match"] is True
        # Read back off the stored `candidate_url`, at whatever rank it sits.
        assert any(c["same_url"] for c in second["alternatives"])
    else:
        # Held to the no-match standard on purpose -- see `_reusable`: a self-match
        # is not a finding, and what the picture else resembles changes as the
        # corpus grows.
        assert second["self_match"] is True


def test_a_self_match_does_not_earn_the_matched_exemption_from_recheck(
    client, fake_fetch, record_tables  # noqa: F811
):
    """A recorded match is normally reused whatever the corpus does. Not this one:
    the outstanding question is what ELSE the picture resembles."""
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(140, 200, 40))
    client.post(INGEST, data={"urls": SAMPLE_URL})
    client.post(MATCH, data={"url": SAMPLE_URL, "reuse_recorded": "false"})

    # Grow the corpus, which is exactly what can change the real answer.
    grown = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI-grown.png"
    fake_fetch.served[grown] = make_image(colour=(141, 201, 41))
    client.post(INGEST, data={"urls": grown})
    fake_fetch.requested.clear()

    body = client.post(MATCH, data={"url": SAMPLE_URL}).json()

    assert body["from_record"] is False
    assert SAMPLE_URL in fake_fetch.requested


# --- what the log itself shows ------------------------------------------------


def test_a_reused_answer_does_not_write_a_second_check(
    client, fake_fetch, record_tables  # noqa: F811
):
    """It answered from the log; it did not run, so it has nothing to record.

    A reused answer writing its own row would inflate every count on the Fraud
    results screen with checks that never happened.
    """
    _seed_a_duplicate(client, fake_fetch)
    before = client.get(MATCHES, params={"limit": 1000}).json()["totals"]["checks"]

    client.post(MATCH, data={"url": OTHER_URL})
    client.post(MATCH, data={"url": OTHER_URL})

    after = client.get(MATCHES, params={"limit": 1000}).json()["totals"]["checks"]
    assert after == before

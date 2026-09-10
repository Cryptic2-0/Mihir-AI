"""What the threshold is applied to, and what the answer counts as a duplicate.

Four separate defects lived in one line. `_decide` used to read `refs[0].score`,
and `refs` is in *display* order -- which, whenever the scene evidence had
re-ranked the list, is not the same order as the image scores. So:

* a real duplicate that a weak scene agreement pushed to rank 2 was tested at
  rank 0's weaker score and reported clean;
* `self_match` was read off `primary`, which is null on a no-match, so a link
  already in the corpus went unreported in precisely the case where a reviewer
  most needed telling;
* a self-hit at 1.0000 satisfied the threshold, making "this picture is in the
  corpus twice" and "this picture is in the corpus once, and you asked about it"
  the same row in the log;
* and `is_primary` marked rank 0, so the log named the wrong winner.

Each of those is pinned below, at the API rather than at the function, because
the ordering they depend on is produced by the search and the scene re-rank
together and a unit test of `_decide` would have to fake both.

The fakes are `test_main_api.py`'s: no socket, no model call.
"""
import pytest

from app.api.v1.main_api import _best_by_image_score, _decide
from app.models.schemas import IngestRecord, MatchedImageRef
from tests.conftest import make_image
from tests.test_main_api import INGEST, MATCH, OTHER_URL, SAMPLE_URL, fake_fetch  # noqa: F401

THIRD_URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI-third.png"


def ref(image_id, score, *, url=None, same_url=False):
    return MatchedImageRef(
        image_id=image_id,
        url=url,
        score=score,
        ingest=IngestRecord(source_url=url),
        same_url=same_url,
    )


# --- the unit the whole thing turns on ----------------------------------------


def test_the_best_image_score_is_not_the_top_of_the_list():
    """The list is ranked by the blend; the bar is read against the image score.

    This is the shape the bug had: rank 0 is a weaker photograph that a strong
    scene agreement lifted, and the real duplicate is underneath it.
    """
    ranked = [ref("weak", 0.86), ref("strong", 0.93), ref("weakest", 0.71)]
    assert _best_by_image_score(ranked).image_id == "strong"

    verdict = _decide(ranked, 0.90)
    assert verdict.passed is True
    assert verdict.primary.image_id == "strong"
    assert verdict.best_score == pytest.approx(0.93)
    # The order the caller is shown is untouched -- re-sorting here would hide
    # what the scene evidence did.
    assert [c.image_id for c in verdict.rest] == ["weak", "weakest"]


def test_a_self_hit_does_not_satisfy_the_threshold():
    """An image finding itself is not a duplicate of anything."""
    ranked = [ref("mine", 1.0, url=SAMPLE_URL, same_url=True), ref("other", 0.42)]
    verdict = _decide(ranked, 0.90)

    assert verdict.self_match is True
    assert verdict.passed is False
    assert verdict.primary is None
    # Both numbers are still reported, and they answer different questions.
    assert verdict.best_score == pytest.approx(1.0)
    assert verdict.other_best == pytest.approx(0.42)


def test_a_self_hit_at_any_rank_is_still_found():
    """It used to be read off `primary`, so rank 2 was invisible."""
    ranked = [ref("a", 0.80), ref("b", 0.75), ref("mine", 1.0, url=SAMPLE_URL, same_url=True)]
    verdict = _decide(ranked, 0.99)

    assert verdict.self_match is True
    assert verdict.self_hit.image_id == "mine"


def test_a_link_can_be_both_in_the_corpus_and_a_duplicate():
    """Two findings, not one. The self-hit must not swallow the real one."""
    ranked = [
        ref("mine", 1.0, url=SAMPLE_URL, same_url=True),
        ref("someone_elses", 0.96),
    ]
    verdict = _decide(ranked, 0.90)

    assert verdict.self_match is True
    assert verdict.passed is True
    assert verdict.primary.image_id == "someone_elses"


def test_an_empty_list_decides_nothing():
    verdict = _decide([], 0.90)
    assert verdict.passed is False
    assert verdict.primary is None
    assert verdict.best_score is None
    assert verdict.self_match is False


# --- and the same thing end to end --------------------------------------------


def test_a_duplicate_below_the_top_of_the_ranking_is_still_found(client, fake_fetch):  # noqa: F811
    """The API contract, over a real search and a real re-rank.

    Whatever the scene evidence does to the order, the picture the corpus already
    holds at or above the bar is reported.
    """
    image = make_image(colour=(64, 128, 192))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    # A second, unrelated picture, so the ranking has something to shuffle.
    fake_fetch.served[THIRD_URL] = make_image(colour=(200, 30, 30))
    client.post(INGEST, data={"urls": THIRD_URL})

    fake_fetch.served[OTHER_URL] = image
    body = client.post(
        MATCH, data={"url": OTHER_URL, "reuse_recorded": "false", "alternatives": "5"}
    ).json()

    assert body["primary_match_found"] is True
    assert body["primary_match"]["score"] == pytest.approx(1.0, abs=1e-6)
    assert body["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert body["self_match"] is False


def test_the_log_marks_the_candidate_that_actually_won(client, fake_fetch, record_tables):  # noqa: F811
    """`is_primary`, not "rank 0 if anything passed".

    The two are the same row only while the display order and the image order
    agree, and the scene re-rank exists to make them disagree.
    """
    image = make_image(colour=(15, 90, 45))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = image
    body = client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}).json()

    rows = client.get(f"/api/v1/main/matches?match_id={body['match_id']}").json()["records"]
    primary = [row for row in rows if row["is_primary"]]
    assert len(primary) == 1, "exactly one row is the winner"
    assert primary[0]["candidate_image_id"] == body["primary_match"]["image_id"]

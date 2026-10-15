"""The intake step against real Gemini and real CRM photos (about Rs 2 for the file)."""
import asyncio

import pytest

from app.core.step_intake import run_intake

_used = set()
# One loop for the file: the Gemini client keeps pooled connections that a closed loop strands.
_LOOP = asyncio.new_event_loop()


def _job(visit, dh_id, **meta):
    return {
        "job_id": 0, "step": "intake", "subject": f"dh:{dh_id}", "image_id": "",
        "dh_id": dh_id, "source_url": visit["source_url"], "dealer_id": visit["dealer_id"],
        "post_user": visit["post_user"], "state": "running", "attempts": 1,
        "meta": {"visit_date": visit["visit_date"], "latitude": visit["latitude"],
                 "longitude": visit["longitude"], "source": "live_test", **meta},
    }


def _unused(fresh_visits, n):
    """Visits whose photograph the corpus has never described.

    `fresh_visits` only looks at `image_urls`, which an ingest does not write, and
    a decoy's pipeline row is deleted after each test -- so a photo an earlier run
    paid for still looks fresh, and would come back reused at no cost. The bytes
    are downloaded (free) and their hash looked up in `image_scenes` instead.
    """
    from app.core.image_fetch import fetch_image
    from app.core.image_id import content_id
    from app.core.record_db import get_record_db

    picked = []
    for visit in fresh_visits(n + len(_used) + 40):
        if len(picked) == n:
            break
        if visit["source_url"] in _used:
            continue
        try:
            data, _ = _LOOP.run_until_complete(fetch_image(visit["source_url"]))
        except Exception:  # noqa: BLE001 -- a dead link is not a candidate
            continue
        if get_record_db().scalar(
                "SELECT count(*) FROM image_scenes WHERE image_id = %s", (content_id(data),), 0):
            continue
        picked.append(visit)
        _used.add(visit["source_url"])
    return picked


def _run(job, spend):
    result = _LOOP.run_until_complete(run_intake(job))
    spend.charge(result.cost_usd)
    return result


@pytest.mark.live
def test_a_site_photo_passes_to_verdict(live_settings, spend, fresh_visits, decoy_ids):
    # The door refuses some honest photos; give it up to three before calling it broken.
    visits = _unused(fresh_visits, 3)
    ids = decoy_ids(3)
    results = []
    for visit, dh_id in zip(visits, ids):
        result = _run(_job(visit, dh_id), spend)
        results.append(result)
        if result.next_step == "verdict":
            break
    passed = results[-1]
    assert passed.next_step == "verdict", [(r.pipeline_state, r.note) for r in results]
    assert passed.pipeline_state == "queued_fraud" and passed.image_id
    assert passed.cost_usd > 0


@pytest.mark.live
def test_a_selfie_is_held(live_settings, spend):
    from app.core.record_db import get_record_db

    # A selfie the door refused on 2026-10-14. The pipeline remembers the refusal,
    # so asking again is answered from it and buys nothing. (Most such rows have no
    # vector -- a refusal keeps none under the probe-first order -- so the stored
    # refusal, not the corpus, is what is reused.)
    row = get_record_db().select(
        "SELECT i.source_url, i.dh_id, i.dealer_id, i.post_user, i.visit_date FROM image_intake i "
        "JOIN image_pipeline p ON p.image_id = i.image_id AND p.state = 'held' "
        "WHERE i.verdict = 'reupload' AND i.selfie_framing = 'selfie' AND i.stage = 'model' "
        "AND i.source_url LIKE 'https://%%' ORDER BY i.checked_at DESC LIMIT 1")
    if not row:
        pytest.skip("no held selfie in image_intake")
    row = row[0]
    job = {"job_id": 0, "step": "intake", "subject": f"dh:{row['dh_id']}", "image_id": "",
           "dh_id": row["dh_id"], "source_url": row["source_url"], "dealer_id": row["dealer_id"],
           "post_user": row["post_user"], "state": "running", "attempts": 1,
           "meta": {"visit_date": row["visit_date"], "source": "live_test"}}
    result = _run(job, spend)
    assert (result.next_step, result.pipeline_state) == (None, "held")
    assert result.cost_usd == 0.0


@pytest.mark.live
def test_a_door_already_answered_is_not_asked_again(live_settings, spend, fresh_visits, decoy_ids):
    from app.core.record_db import get_record_db

    visit = _unused(fresh_visits, 1)[0]
    result = _run(_job(visit, decoy_ids(1)[0], door_answered=True), spend)
    assert result.next_step == "verdict" and result.image_id
    asked = get_record_db().scalar(
        "SELECT count(*) FROM image_intake WHERE image_id = %s", (result.image_id,), 0)
    assert asked == 0, "the door was asked although it had been answered"
    assert result.cost_usd > 0  # the describe still ran


@pytest.mark.live
def test_a_backfill_photo_reuses_its_vector(live_settings, spend):
    from app.core.pipeline_record import get_pipeline_store
    from app.core.record_db import get_record_db
    from app.services.embedding_service import EmbeddingService

    row = get_record_db().select(
        "SELECT u.source_url, u.image_id, p.state, p.dh_id FROM image_urls u "
        "JOIN image_pipeline p ON p.image_id = u.image_id "
        "WHERE u.status = 'success' AND u.vector_indexed = 1 AND u.metadata_json LIKE %s "
        "AND NOT EXISTS (SELECT 1 FROM image_scenes s WHERE s.image_id = u.image_id) "
        "ORDER BY u.ingested_at DESC LIMIT 1", ("%fill_corpus%",))
    if not row:
        pytest.skip("no backfill photo without a scene")
    row = row[0]
    visit = {"source_url": row["source_url"], "dealer_id": "", "post_user": "",
             "visit_date": None, "latitude": None, "longitude": None}
    seen = {}

    class Spy(EmbeddingService):
        async def ingest_image(self, *args, **kwargs):
            seen["result"] = await super().ingest_image(*args, **kwargs)
            return seen["result"]

    try:
        result = _LOOP.run_until_complete(
            run_intake(_job(visit, row["dh_id"], door_answered=True), service=Spy()))
        spend.charge(result.cost_usd)
    finally:
        # A real corpus row: put its pipeline state back (the new scene stays).
        get_pipeline_store().mark(row["image_id"], row["state"])
    usage = seen["result"].usage
    assert usage.image_embed_tokens == 0, "the vector was embedded again"
    assert usage.vision_input_tokens > 0, "the describe did not run"

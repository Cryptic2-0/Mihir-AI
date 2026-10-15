"""The verdict step against real Gemini and real photos (about Rs 2-4 for the file).

The photos are the 2026-10-14 fraud bench's (`scripts/fraud_bench.py`), which are
already described in the corpus, so no test pays for an intake. Each job is filed
under a fresh decoy id. The bench photos' own pipeline and review rows are put
back afterwards, so a run leaves the bench as it found it.

Cost control, stated rather than hidden: the circle's embed allowance is 0 here
except in the clean-photo test (1), and at most 2 candidates are read on demand.
Every circle on the bench holds dozens of unindexed neighbours, and the default
allowance of 10 would buy about Rs 2 of embeds per test. The code path is the
same; only the count changes.
"""
import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.core.step_verdict import run_verdict

# One loop for the file: the Gemini client keeps pooled connections that a closed loop strands.
_LOOP = asyncio.new_event_loop()

BENCH = Path(r"C:/Users/SOUMYA~1.SAR/AppData/Local/Temp/tamper_eval/fraud_bench/bench.json")


def _case(key):
    if not BENCH.exists():
        pytest.skip(f"the fraud bench file is not at {BENCH}")
    for case in json.loads(BENCH.read_text(encoding="utf-8"))["cases"]:
        if case["key"] == key:
            return case
    pytest.skip(f"no bench case {key}")


def _job(case, dh_id, *, position=True, **meta):
    filed = case["filed_as"]
    return {
        "job_id": 0, "step": "verdict", "subject": f"dh:{dh_id}",
        "image_id": case["image_id"], "dh_id": dh_id,
        "source_url": case.get("source_url") or case.get("link"),
        "dealer_id": filed["dealer_id"], "post_user": filed["post_user"],
        "state": "running", "attempts": 1,
        "meta": {"visit_date": filed["visit_date"],
                 "latitude": filed["latitude"] if position else None,
                 "longitude": filed["longitude"] if position else None,
                 "location": filed.get("location"), "source": "live_test", **meta},
    }


def _settings(live_settings, embeds=0):
    return live_settings.model_copy(update={
        "auto_watcher_max_embeds": embeds,
        "candidate_read_on_demand": 2,
    })


def _run(job, spend, settings):
    try:
        result = _LOOP.run_until_complete(run_verdict(job, settings=settings))
    except Exception as exc:
        spend.charge(float(getattr(exc, "cost_usd", 0.0) or 0.0))
        raise
    spend.charge(result.cost_usd)
    print(f"\n  {job['image_id']}: {result.pipeline_state} -> {result.next_step}, "
          f"${result.cost_usd:.6f} -- {result.note}")
    return result


@pytest.fixture
def keep(decoy_ids):
    """`keep(image_id)`: put this photo's pipeline and review rows back afterwards.

    Torn down before `decoy_ids`, so the decoy cleanup never sees the job's
    decoy id on a bench photo's row.
    """
    from app.core.record_db import get_record_db

    db = get_record_db()
    held = {}

    def hold(image_id):
        held[image_id] = {
            table: db.select(f"SELECT * FROM {table} WHERE image_id = %s", (image_id,))
            for table in ("image_pipeline", "image_reviews")
        }

    yield hold

    for image_id, tables in held.items():
        for table, rows in tables.items():
            db.execute(f"DELETE FROM {table} WHERE image_id = %s", (image_id,))
            for row in rows:
                columns = list(row)
                db.execute(
                    f"INSERT INTO {table} ({', '.join(columns)}) "
                    f"VALUES ({', '.join(['%s'] * len(columns))})",
                    [row[column] for column in columns],
                )


def _review(image_id):
    from app.core.record_db import get_record_db

    rows = get_record_db().select(
        "SELECT reason FROM image_reviews WHERE image_id = %s", (image_id,))
    return rows[0]["reason"] if rows else None


def _verdict_since(image_id, started):
    from app.core.record_db import get_record_db

    rows = get_record_db().select(
        "SELECT verdict, top_rule, decided_by FROM image_verdicts "
        "WHERE image_id = %s AND judged_at >= %s ORDER BY judged_at DESC LIMIT 1",
        (image_id, started))
    return rows[0] if rows else None


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@pytest.mark.live
def test_clean_photo_goes_to_stage(live_settings, spend, decoy_ids, keep):
    # An honest visit on its own account, which the bench passed as clean.
    case = _case("control_10")
    keep(case["image_id"])
    result = _run(_job(case, decoy_ids(1)[0]), spend, _settings(live_settings, embeds=1))
    assert (result.next_step, result.pipeline_state) == ("stage", "cleared"), result.note
    assert result.image_id == case["image_id"]
    assert result.cost_usd > 0, "the judge was not asked"


@pytest.mark.live
def test_identical_file_on_another_account_is_settled_without_the_judge(
        live_settings, spend, decoy_ids, keep):
    # The bench filed another account's photo, byte for byte, on this account.
    case = _case("other_identical_01")
    keep(case["image_id"])
    started = _now()
    result = _run(_job(case, decoy_ids(1)[0]), spend, _settings(live_settings))
    assert (result.next_step, result.pipeline_state) == (None, "in_review"), result.note
    assert result.cost_usd == 0.0, "the copy rules settle this without a paid call"
    assert "byte-for-byte the same file" in result.note
    logged = _verdict_since(case["image_id"], started)
    assert logged and logged["top_rule"] == "same_file_other_account", logged
    assert "fraud" in (_review(case["image_id"]) or "")


@pytest.mark.live
def test_edited_copy_is_settled_without_the_judge(live_settings, spend, decoy_ids, keep):
    # A recoloured copy of another account's photo: new bytes, the same exposure.
    case = _case("other_edited_01")
    keep(case["image_id"])
    started = _now()
    result = _run(_job(case, decoy_ids(1)[0]), spend, _settings(live_settings))
    assert (result.next_step, result.pipeline_state) == (None, "in_review"), result.note
    assert result.cost_usd == 0.0, "the near-copy line-up settles this without a paid call"
    assert "edited, by its pixels" in result.note
    logged = _verdict_since(case["image_id"], started)
    assert logged and logged["top_rule"] == "edited_copy_other_account", logged


@pytest.mark.live
def test_different_building_is_flagged(live_settings, spend, decoy_ids, keep):
    # Another account's photo (not in the corpus under its own link) filed here.
    case = _case("different_building_04")
    keep(case["image_id"])
    started = _now()
    result = _run(_job(case, decoy_ids(1)[0]), spend, _settings(live_settings))
    assert (result.next_step, result.pipeline_state) == (None, "in_review"), result.note
    logged = _verdict_since(case["image_id"], started)
    assert logged and logged["top_rule"] == "different_building", logged
    assert "fraud" in (_review(case["image_id"]) or "")


@pytest.mark.live
def test_a_challenged_photo_always_goes_to_head_office(live_settings, spend, decoy_ids, keep):
    # An honest photo a person challenged through the door: reviewed whatever the verdict.
    case = _case("control_01")
    keep(case["image_id"])
    result = _run(_job(case, decoy_ids(1)[0], released_by="challenge"), spend,
                  _settings(live_settings))
    assert (result.next_step, result.pipeline_state) == (None, "in_review"), result.note
    assert "challenge" in (_review(case["image_id"]) or ""), "no challenge review was opened"


@pytest.mark.live
def test_nothing_nearby_is_done_with_a_gap(live_settings, spend, decoy_ids, keep):
    # No position: no circle, and that is thin evidence, not a failure. A copy
    # case, so the verdict itself is free.
    case = _case("other_identical_02")
    keep(case["image_id"])
    result = _run(_job(case, decoy_ids(1)[0], position=False), spend, _settings(live_settings))
    assert result.pipeline_state in ("cleared", "in_review")
    assert "no position, so no circle was drawn" in result.note
    assert result.cost_usd == 0.0

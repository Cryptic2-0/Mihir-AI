"""The data move onto the step queues: dry run by default, idempotent when applied."""
import importlib.util
import json
from pathlib import Path

import pytest

from app.core import ingest_queue, job_store, pipeline_record, url_record, verdict_record
from app.core.job_store import JobStore
from app.core.pipeline_record import PipelineStore
from app.core.verdict_record import VERDICT_COLUMNS, VerdictRecordStore

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_step_queues.py"
_spec = importlib.util.spec_from_file_location("migrate_step_queues", _SCRIPT)
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)

_TABLES = (ingest_queue, pipeline_record, verdict_record, url_record, job_store)


@pytest.fixture
def db(record_tables):
    # Created here, not assumed: on a fresh test schema nothing earlier in the
    # run has made image_ingest_queue or image_pipeline yet.
    for module in _TABLES:
        record_tables.ensure_table(module.TABLE, module.CREATE_TABLE_SQL)
        record_tables.execute(f"DELETE FROM {module.TABLE}")
    return record_tables


def _queue(db, image_id, queued_at, *, dh_id=None, url="", state="waiting"):
    # A historical row, written as the old drainer's enqueue wrote one: nothing
    # live writes this table any more, so the test inserts it directly.
    meta = {"dealer_id": "D1"}
    if dh_id is not None:
        meta["dh_id"] = dh_id
    db.execute(
        "INSERT INTO image_ingest_queue (image_id, source_url, queued_at, released_by, state, meta) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (image_id, url, queued_at, "watcher", state, json.dumps(meta)),
    )


def _verdict(db, image_id, verdict, judged_at="2026-10-01 10:00:00"):
    row = {column: "" for column in VERDICT_COLUMNS}
    row.update(
        verdict_id=f"{image_id}|{judged_at}|{verdict}", image_id=image_id, verdict=verdict,
        judged_at=judged_at, rules="[]", facts="{}", rule_version=None, cost_usd=0.0,
    )
    VerdictRecordStore(db).save(row)


def _url(db, image_id, metadata):
    db.execute(
        "INSERT INTO image_urls (url_sha256, source_url, image_id, metadata_json) "
        "VALUES (%s, %s, %s, %s)",
        (f"sha-{image_id}", f"http://x/{image_id}.jpg", image_id, json.dumps(metadata)),
    )


def _states(db):
    return {r["image_id"]: r["state"] for r in db.select("SELECT image_id, state FROM image_pipeline")}


def _seed(db):
    _queue(db, "q2", "2026-10-02 10:00:00", dh_id=22)
    _queue(db, "q1", "2026-10-01 10:00:00", url="http://x/q1.jpg")
    _queue(db, "q3", "2026-10-03 10:00:00")  # no dh_id, no link
    _queue(db, "qdone", "2026-10-01 09:00:00", dh_id=9, state="done")
    store = PipelineStore(db)
    for image_id in ("fill", "clean", "flagged", "sus", "unjudged", "plain"):
        store.mark(image_id, "described")
    _url(db, "fill", {"source": "fill_corpus", "source_url": "x"})
    _url(db, "plain", {"source": "api"})
    _verdict(db, "clean", "no_evidence")
    _verdict(db, "flagged", "fraud")
    _verdict(db, "sus", "suspected")
    # the newest verdict wins: fraud then clean is clean
    _verdict(db, "plain", "fraud", "2026-10-01 10:00:00")
    _verdict(db, "plain", "no_evidence", "2026-10-02 10:00:00")


def test_dry_run_changes_nothing(db):
    _seed(db)
    before = _states(db)
    counts = migrate.migrate(db, apply=False)
    assert counts == {"verdict_jobs": 3, "corpus": 1, "cleared": 2}
    assert _states(db) == before
    assert JobStore(db).summary("verdict")["waiting"] == 0
    assert db.scalar("SELECT COUNT(*) FROM image_ingest_queue WHERE state = 'waiting'") == 3


def test_apply_moves_waiting_rows_to_verdict_jobs(db):
    _seed(db)
    migrate.migrate(db, apply=True)
    jobs = JobStore(db).jobs("verdict", limit=50)
    jobs = sorted(jobs, key=lambda j: j["job_id"])
    assert [j["image_id"] for j in jobs] == ["q1", "q2", "q3"]  # the old line, oldest first
    assert [j["subject"] for j in jobs] == ["url:http://x/q1.jpg", "dh:22", "img:q3"]
    assert jobs[1]["dh_id"] == 22 and jobs[1]["dealer_id"] == "D1"
    assert jobs[0]["meta"]["released_by"] == "watcher"
    # the `done` queue row is not work
    assert all(j["image_id"] != "qdone" for j in jobs)
    # moved rows are marked, so a verdict that finished is never judged again
    states = {r["image_id"]: r["state"] for r in db.select("SELECT image_id, state FROM image_ingest_queue")}
    assert states == {"q1": "done", "q2": "done", "q3": "done", "qdone": "done"}


def test_apply_relabels_backfill_and_clean_watcher_rows(db):
    _seed(db)
    migrate.migrate(db, apply=True)
    assert _states(db) == {
        "fill": "corpus", "clean": "cleared", "plain": "cleared",
        "flagged": "described", "sus": "described", "unjudged": "described",
    }
    # idempotent: a second run changes nothing, even after a moved job has finished
    JobStore(db).claim("verdict")
    again = migrate.migrate(db, apply=True)
    assert again == {"verdict_jobs": 0, "corpus": 0, "cleared": 0}
    assert JobStore(db).summary("verdict")["waiting"] == 2

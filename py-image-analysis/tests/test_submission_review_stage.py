"""Real PostgreSQL regressions for filing-scoped review and stage transitions."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import floor_stage_source, ingest_worker, step_stage, step_verdict
from app.core.approval_record import ApprovalRecordStore
from app.core.comparison_record import ComparisonRecordStore
from app.core.floor_stage_record import FloorReadingStore
from app.core.ingest_worker import FraudCheck
from app.core.job_store import JobStore
from app.core.record_db import RecordDatabaseError
from app.core.review_record import ReviewStore
from app.core.stage_db import StageDatabase
from app.core.steps import StepFailure
from app.core.submission_verdict import SubmissionVerdictStore

IMAGE = "same-photo-bytes"


@pytest.fixture
def stores(record_tables, monkeypatch):
    reviews = ReviewStore(record_tables)
    verdicts = SubmissionVerdictStore(record_tables)
    reviews.clear()
    verdicts.db.execute("DELETE FROM submission_verdicts")
    ComparisonRecordStore(record_tables).db.execute("DELETE FROM image_comparisons")
    ApprovalRecordStore(record_tables).db.execute("DELETE FROM image_approvals")
    # A separate stage connection, restricted to the disposable test schema.
    cfg = record_tables.settings
    stage_cfg = cfg.model_copy(update={"stage_db_host": cfg.record_db_host,
        "stage_db_port": cfg.record_db_port, "stage_db_user": cfg.record_db_user,
        "stage_db_password": cfg.record_db_password, "stage_db_name": cfg.record_db_name})
    stage_db = StageDatabase(stage_cfg)
    original_connect = stage_db._connect
    def scoped_connect():
        connection = original_connect()
        from psycopg import sql
        if cfg.record_db_schema:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(cfg.record_db_schema)))
        return connection
    monkeypatch.setattr(stage_db, "_connect", scoped_connect)
    readings = FloorReadingStore(stage_db)
    readings.clear()
    monkeypatch.setattr("app.core.floor_stage_record.stage_db_enabled", lambda: True)
    monkeypatch.setattr(ingest_worker, "get_review_store", lambda: reviews)
    monkeypatch.setattr(step_verdict, "SubmissionVerdictStore", lambda: verdicts)
    monkeypatch.setattr(step_verdict, "_mark", lambda *a: None)
    monkeypatch.setattr("app.core.project_floors.read_floors", lambda *a, **kw: {})
    scenes = SimpleNamespace(get_many=lambda ids: {key: {"construction_present": True,
        "construction_stage": "structural_frame"} for key in ids})
    visits = SimpleNamespace(details_for_urls=lambda urls: {})
    yield SimpleNamespace(db=record_tables, reviews=reviews, verdicts=verdicts,
        readings=readings, scenes=scenes, visits=visits)
    readings.clear()
    stage_db.close()
    reviews.clear()
    verdicts.db.execute("DELETE FROM submission_verdicts")


def verdict(stores, subject, state="in_review"):
    return stores.verdicts.put({"image_id": IMAGE, "subject": subject, "state": state,
        "source_url": f"https://example.invalid/{subject}.jpg", "dealer_id": subject,
        "visit_date": "2026-10-26", "fraud": "fraud" if state == "in_review" else ""})


def review(stores, subject):
    return stores.reviews.open({"image_id": IMAGE, "subject": subject, "reason": ["fraud"],
        "source_url": f"https://example.invalid/{subject}.jpg", "dealer_id": subject})


def refresh(stores, subject=""):
    return floor_stage_source.refresh_for_image(IMAGE, subject=subject, record_db=stores.db,
        scene_store=stores.scenes, visit_db=stores.visits, reading_store=stores.readings)


def test_identical_content_keeps_independent_reviews_and_provenance(stores):
    review(stores, "")
    stores.reviews.decide(IMAGE, approved=True, note="legacy decision")
    for subject in ("dh:11", "dh:22"):
        review(stores, subject)
        verdict(stores, subject)
    stores.reviews.decide(IMAGE, subject="dh:11", approved=True, note="first visit checked")
    assert stores.reviews.get(IMAGE, "dh:22")["decision"] is None
    assert stores.reviews.get(IMAGE, "dh:22")["dealer_id"] == "dh:22"
    assert stores.reviews.get(IMAGE)["decision"] is True
    assert {one.subject for one in floor_stage_source.candidates(db=stores.db)} == {"dh:11"}
    assert refresh(stores, "dh:11")["written"] == 1
    assert refresh(stores, "dh:22")["written"] == 0


async def test_zero_candidate_verdict_is_durable_and_produces_stage(stores, monkeypatch):
    async def clean(*args, **kwargs):
        return FraudCheck(IMAGE, candidates=0, cost_usd=0.012)
    monkeypatch.setattr(step_verdict, "check_fraud", clean)
    job = {"image_id": IMAGE, "subject": "dh:33", "dh_id": 33, "dealer_id": "D33",
        "source_url": "https://example.invalid/33.jpg", "meta": {"latitude": 1, "longitude": 2}}
    result = await step_verdict.run_verdict(job)
    assert result.next_step == "stage"
    assert stores.verdicts.get(IMAGE, "dh:33")["state"] == "cleared"
    assert stores.db.scalar("SELECT COUNT(*) FROM image_comparisons") == 0
    assert refresh(stores, "dh:33")["written"] == 1
    assert stores.readings.get(IMAGE, "dh:33")["dealer_id"] == "D33"


async def test_failed_durable_verdict_is_retried_with_billed_cost(stores, monkeypatch):
    async def clean(*args, **kwargs):
        return FraudCheck(IMAGE, cost_usd=0.017)
    monkeypatch.setattr(step_verdict, "check_fraud", clean)
    monkeypatch.setattr(stores.verdicts, "put", Mock(side_effect=RecordDatabaseError("disk full")))
    with pytest.raises(StepFailure, match="submission verdict") as raised:
        await step_verdict.run_verdict({"image_id": IMAGE, "subject": "dh:44",
            "meta": {"latitude": 1, "longitude": 2}})
    assert raised.value.cost_usd == 0.017


async def test_failed_review_write_is_not_successful_and_retains_cost(stores, monkeypatch):
    async def flagged(*args, **kwargs):
        return FraudCheck(IMAGE, fraud="fraud", cost_usd=0.019)
    monkeypatch.setattr(step_verdict, "check_fraud", flagged)
    monkeypatch.setattr(stores.reviews, "open", Mock(side_effect=RecordDatabaseError("disk full")))
    with pytest.raises(StepFailure, match="review could not be saved") as raised:
        await step_verdict.run_verdict({"image_id": IMAGE, "subject": "dh:44",
            "meta": {"latitude": 1, "longitude": 2}})
    assert raised.value.cost_usd == 0.019
    assert stores.verdicts.get(IMAGE, "dh:44") is None


def test_reopen_revokes_only_its_filing_before_stage_reconciliation(stores, monkeypatch):
    from app.api.v1.endpoints.stage_detection import _visible_readings
    for subject in ("dh:11", "dh:22"):
        review(stores, subject)
        verdict(stores, subject)
        stores.reviews.decide(IMAGE, subject=subject, approved=True, note="visit verified")
        assert refresh(stores, subject)["written"] == 1
    # An in-flight older event must not suppress the reversal event.
    stores.db.execute("UPDATE pipeline_jobs SET state = 'running' WHERE step = 'stage'")
    stores.reviews.reopen(IMAGE, subject="dh:11", reason="new evidence")
    assert stores.db.scalar("SELECT COUNT(*) FROM pipeline_jobs WHERE step='stage'") == 3
    event = stores.db.select_one("SELECT * FROM pipeline_jobs ORDER BY job_id DESC LIMIT 1")
    import json
    assert json.loads(event["meta"])["review_subject"] == "dh:11"
    real_candidates = floor_stage_source.candidates
    monkeypatch.setattr(floor_stage_source, "candidates", lambda **kw: real_candidates(db=stores.db, **kw))
    # Both physical rows still exist, but the response gate hides the reopened row now.
    assert stores.readings.count() == 2
    visible_total, visible_rows = _visible_readings(stores.readings)
    assert visible_total == 1
    assert [row["subject"] for row in visible_rows] == ["dh:22"]
    monkeypatch.setattr(floor_stage_source, "candidates", real_candidates)
    assert refresh(stores, "dh:11")["removed"] is True
    assert stores.readings.get(IMAGE, "dh:22") is not None
    stores.reviews.decide(IMAGE, subject="dh:11", approved=False, note="fraud confirmed")
    assert not refresh(stores, "dh:11")["passed"]
    assert stores.readings.get(IMAGE, "dh:22") is not None


@pytest.mark.parametrize("reverse", [False, True])
def test_stage_event_failure_rolls_back_review_decision_or_reopen(stores, reverse):
    review(stores, "dh:11")
    if reverse:
        stores.reviews.decide(IMAGE, subject="dh:11", approved=True, note="checked")
    JobStore(stores.db).db
    before = stores.db.scalar("SELECT COUNT(*) FROM pipeline_jobs")
    stores.db.execute("ALTER TABLE pipeline_jobs ADD CONSTRAINT reject_test_stage_event "
                      "CHECK (step <> 'stage') NOT VALID")
    try:
        with pytest.raises(RecordDatabaseError):
            if reverse:
                stores.reviews.reopen(IMAGE, subject="dh:11")
            else:
                stores.reviews.decide(IMAGE, subject="dh:11", approved=True, note="checked")
        assert stores.reviews.get(IMAGE, "dh:11")["decision"] is (True if reverse else None)
        assert stores.db.scalar("SELECT COUNT(*) FROM pipeline_jobs") == before
    finally:
        stores.db.execute("ALTER TABLE pipeline_jobs DROP CONSTRAINT reject_test_stage_event")


def test_legacy_refresh_does_not_erase_scoped_approved_reading(stores):
    review(stores, "dh:11")
    verdict(stores, "dh:11")
    stores.reviews.decide(IMAGE, subject="dh:11", approved=True, note="checked")
    assert refresh(stores, "dh:11")["written"] == 1
    assert not refresh(stores)["passed"]
    assert stores.readings.get(IMAGE, "dh:11") is not None


def test_review_gate_outage_fails_closed(stores, monkeypatch):
    verdict(stores, "dh:11", "cleared")
    original = stores.db.select
    def fail_review(sql, params=()):
        if "image_reviews" in sql:
            raise RecordDatabaseError("review lookup unavailable")
        return original(sql, params)
    monkeypatch.setattr(stores.db, "select", fail_review)
    failures = []
    assert floor_stage_source.candidates(db=stores.db, failures=failures) == []
    assert failures
    assert refresh(stores, "dh:11")["read_failed"]
    monkeypatch.setattr(stores.db, "select", original)


async def test_reconciliation_event_uses_original_review_subject(monkeypatch):
    called = []
    def refresh_event(image_id, *, subject):
        called.append((image_id, subject))
        return {"written": 0}
    monkeypatch.setattr(step_stage, "refresh_for_image", refresh_event)
    await step_stage.run_stage({"image_id": IMAGE, "subject": "review:unique-event",
                               "meta": {"review_subject": "dh:11"}})
    assert called == [(IMAGE, "dh:11")]


def test_review_migration_preserves_legacy_decisions_and_is_repeatable(record_tables):
    from app.core.record_db import RecordDatabase
    from app.core.review_record import CREATE_TABLE_SQL
    db = RecordDatabase(record_tables.settings.model_copy(update={"record_db_pool_size": 1}))
    old = CREATE_TABLE_SQL.split(");", 1)[0] + ");"
    old = "\n".join(line for line in old.splitlines()
        if not line.strip().startswith(("subject ", "source_url ", "dealer_id ", "dh_id ", "visit_date ")))
    old = old.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE").replace(
        "PRIMARY KEY (image_id, subject)", "PRIMARY KEY (image_id)")
    try:
        db.execute(old)
        db.execute("INSERT INTO image_reviews (image_id, reason, decision, reviewer, note) "
                   "VALUES (%s, 'fraud', 1, 'legacy-reviewer', 'old decision')", (IMAGE,))
        reviews = ReviewStore(db)
        assert reviews.get(IMAGE)["decision"] is True
        db._submission_scope_tables = set()  # Prove the actual migration can run twice.
        assert ReviewStore(db).get(IMAGE)["reviewer"] == "legacy-reviewer"
        reviews.open({"image_id": IMAGE, "subject": "dh:11", "reason": "fraud"})
        assert reviews.get(IMAGE, "dh:11")["decision"] is None
        assert reviews.count() == 2
    finally:
        db.close()


def test_stage_migration_preserves_legacy_reading_and_is_repeatable(record_tables):
    from app.core.record_db import RecordDatabase
    from app.core.floor_stage_record import CREATE_FLOOR_READINGS_SQL
    db = RecordDatabase(record_tables.settings.model_copy(update={"record_db_pool_size": 1}))
    old = CREATE_FLOOR_READINGS_SQL.split(");", 1)[0] + ");"
    old = "\n".join(line for line in old.splitlines() if not line.strip().startswith("subject "))
    old = old.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE").replace(
        "PRIMARY KEY (image_id, subject)", "PRIMARY KEY (image_id)")
    try:
        db.execute(old)
        db.execute("INSERT INTO floor_readings (image_id, headline_stage, dealer_id) "
                   "VALUES (%s, 'structural_frame', 'legacy-dealer')", (IMAGE,))
        readings = FloorReadingStore(db)
        assert readings.get(IMAGE)["dealer_id"] == "legacy-dealer"
        db._submission_scope_tables = set()
        assert FloorReadingStore(db).get(IMAGE)["headline_stage"] == "structural_frame"
        readings.put({"image_id": IMAGE, "subject": "dh:11", "dealer_id": "new-dealer"})
        assert readings.count() == 2
        assert readings.get(IMAGE)["dealer_id"] == "legacy-dealer"
    finally:
        db.close()


def test_submission_schema_matches_installation_script():
    from pathlib import Path
    from tests.test_record_db import _tables, _indexes
    from app.core.submission_verdict import CREATE_TABLE_SQL
    script = (Path(__file__).resolve().parents[1] / "scripts/postgres_init.sql").read_text(encoding="utf-8")
    assert _tables(script)["submission_verdicts"] == _tables(CREATE_TABLE_SQL)["submission_verdicts"]
    assert _indexes(script)["submission_verdicts"] == _indexes(CREATE_TABLE_SQL)["submission_verdicts"]


async def test_stage_page_counts_only_currently_eligible_filings(stores, monkeypatch):
    from fastapi import HTTPException
    from app.api.v1.endpoints import stage_detection
    for subject in ("dh:11", "dh:22"):
        review(stores, subject)
        verdict(stores, subject)
        stores.reviews.decide(IMAGE, subject=subject, approved=True, note="visit verified")
        refresh(stores, subject)
    stores.reviews.reopen(IMAGE, subject="dh:11")
    monkeypatch.setattr("app.core.record_db.get_record_db", lambda: stores.db)
    monkeypatch.setattr(stage_detection, "get_floor_reading_store", lambda: stores.readings)
    monkeypatch.setattr(stage_detection, "stage_db_enabled", lambda: True)
    monkeypatch.setattr(stage_detection, "reconcile_stage_readings", lambda: {})
    monkeypatch.setattr(stage_detection, "_with_crm", lambda rows: rows)
    monkeypatch.setattr(stage_detection, "_with_priority", lambda store, rows: rows)
    result = await stage_detection.list_floor_readings(subject=None, dealer_id=None, stage=None,
        image_id=IMAGE, source_url=None, limit=1, offset=0)
    assert result.total == 1
    assert len(result.items) == 1 and result.items[0].subject == "dh:22"
    with pytest.raises(HTTPException) as raised:
        await stage_detection.get_floor_reading(IMAGE, "dh:11")
    assert raised.value.status_code == 404


async def test_review_api_selects_exact_filing_and_records_verified_reviewer(stores, monkeypatch):
    from fastapi import HTTPException
    from app.api.v1.endpoints import review as endpoint
    from app.core.auth import CASPrincipal
    from app.models.schemas import ReviewDecision
    review(stores, "dh:11")
    review(stores, "dh:22")
    monkeypatch.setattr(endpoint, "get_review_store", lambda: stores.reviews)
    monkeypatch.setattr(endpoint, "_move_pipeline", lambda *args: None)
    monkeypatch.setattr(endpoint, "_dossier", lambda rows: {
        "verdicts": {}, "logged": {}, "intakes": {}, "objections": {},
        "pipeline": {}, "names": {}, "photos": set(), "tampers": {},
    })
    with pytest.raises(HTTPException) as missing:
        await endpoint.get_review(IMAGE)
    assert missing.value.status_code == 404
    result = await endpoint.decide_review(IMAGE, ReviewDecision(
        subject="dh:11", approved=True, reviewer="forged-body-name", note="visit verified"),
        principal=CASPrincipal("trusted-reviewer", "ADMIN"))
    assert result.subject == "dh:11"
    assert result.reviewer == "trusted-reviewer"
    assert result.dealer_id == "dh:11"
    assert stores.reviews.get(IMAGE, "dh:22")["decision"] is None


@pytest.mark.parametrize("failure", [None, "review", "verdict"])
async def test_legacy_queue_keeps_scope_and_retries_incomplete_persistence(stores, monkeypatch, failure):
    import app.core.submission_verdict as submissions
    review(stores, "")
    stores.reviews.decide(IMAGE, approved=True, note="historical asset decision")
    worker = ingest_worker.IngestQueueWorker()
    finished, marked = [], []
    queue = SimpleNamespace(finish=lambda *args: finished.append(args))
    monkeypatch.setattr(ingest_worker, "get_ingest_queue_store", lambda: queue)
    monkeypatch.setattr(submissions, "get_record_db", lambda: stores.db)
    monkeypatch.setattr(worker, "_mark", lambda image, state, *args, **kw: marked.append(state))
    async def fix(link):
        return None, None
    async def flagged(*args, **kwargs):
        return FraudCheck(IMAGE, fraud="fraud", cost_usd=0.019)
    monkeypatch.setattr(ingest_worker, "_fix_for", fix)
    monkeypatch.setattr(ingest_worker, "check_fraud", flagged)
    if failure == "review":
        monkeypatch.setattr(stores.reviews, "open", Mock(side_effect=RecordDatabaseError("review write failed")))
    elif failure == "verdict":
        monkeypatch.setattr(submissions.SubmissionVerdictStore, "put", Mock(side_effect=RecordDatabaseError("verdict write failed")))
    result = await worker._run_one({"image_id": IMAGE, "attempts": 1,
        "source_url": "https://example.invalid/new.jpg", "meta": {"dh_id": 55, "dealer_id": "D55"}})
    if failure:
        assert result == "error" and finished[-1][1] == "error"
        assert not marked and worker.done == 0 and worker.failed == 1
        assert stores.verdicts.get(IMAGE, "dh:55") is None
    else:
        assert result == "done" and marked == ["in_review"]
        assert stores.verdicts.get(IMAGE, "dh:55")["state"] == "in_review"
        assert stores.reviews.get(IMAGE, "dh:55")["decision"] is None
        assert stores.reviews.get(IMAGE)["decision"] is True


def test_stage_gate_exact_filing_keys_do_not_expand_sibling_scopes(stores):
    for subject in ("", "dh:11", "dh:22"):
        verdict(stores, subject, "cleared")
    assert [(one.image_id, one.subject) for one in floor_stage_source.candidates(
        db=stores.db, filing_keys=[(IMAGE, "dh:11")])] == [(IMAGE, "dh:11")]
    assert [(one.image_id, one.subject) for one in floor_stage_source.candidates(
        db=stores.db, filing_keys=[(IMAGE, "")])] == [(IMAGE, "")]
    assert floor_stage_source.candidates(db=stores.db, filing_keys=[]) == []

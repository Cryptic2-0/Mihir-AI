"""Shared photo assets must not mix different visits in the workflow view."""
from unittest.mock import Mock

import pytest

from app.core.submission_verdict import SubmissionVerdictStore
from app.core.review_record import ReviewStore
from app.core.workflow_build import build_for, subject_for_link


@pytest.fixture
def filings(record_tables, monkeypatch):
    from app.core.comparison_record import CREATE_TABLE_SQL, TABLE
    record_tables.ensure_table(TABLE, CREATE_TABLE_SQL)
    record_tables.execute("DELETE FROM image_comparisons")
    monkeypatch.setattr("app.core.floor_stage_record.stage_db_enabled", lambda: False)
    ReviewStore(record_tables).db
    record_tables.execute("DELETE FROM image_reviews")
    store = SubmissionVerdictStore(record_tables)
    for index in (1, 2):
        store.put({"image_id": "shared-workflow-photo", "subject": f"dh:{index}",
                   "state": "in_review", "fraud": "fraud", "dealer_id": f"dealer-{index}",
                   "dh_id": index, "source_url": f"https://example.test/{index}",
                   "visit_date": f"2026-10-0{index}"})
    return record_tables


def test_explicit_workflow_preserves_visit_provenance(filings):
    for index in (1, 2):
        row = build_for("shared-workflow-photo", subject=f"dh:{index}", record_db=filings)
        assert row["subject"] == f"dh:{index}"
        assert row["dh_id"] == index
        assert row["dealer_id"] == f"dealer-{index}"
        assert row["source_url"] == f"https://example.test/{index}"
        assert row["visit_date"] == f"2026-10-0{index}"
        assert row["reached"] == 3


def test_link_resolves_only_its_own_filing(filings):
    assert subject_for_link("https://example.test/1", "shared-workflow-photo", record_db=filings) == "dh:1"
    assert subject_for_link("https://example.test/2", "shared-workflow-photo", record_db=filings) == "dh:2"
    assert subject_for_link("https://example.test/absent", "shared-workflow-photo", record_db=filings) == ""


def test_explicit_legacy_scope_never_uses_a_new_submission(filings):
    assert build_for("shared-workflow-photo", subject="", record_db=filings) is None


def test_unknown_filing_cannot_borrow_asset_evidence(filings):
    filings.execute(
        "INSERT INTO image_comparisons (comparison_id, left_image_id, similarity) "
        "VALUES (%s, %s, %s)", ("e" * 64, "shared-workflow-photo", 0.99))
    assert build_for("shared-workflow-photo", subject="dh:unknown", record_db=filings) is None


def test_zero_pair_filing_does_not_inherit_another_visits_similarity(filings):
    filings.execute(
        "INSERT INTO image_comparisons (comparison_id, left_image_id, similarity) "
        "VALUES (%s, %s, %s)", ("e" * 64, "shared-workflow-photo", 0.99))
    row = build_for("shared-workflow-photo", subject="dh:1", record_db=filings)
    assert row["comparison_id"] == ""
    assert row["similarity"] is None
    assert row["fraud"] == "fraud"


async def test_cached_workflow_for_another_visit_is_rebuilt(monkeypatch):
    from app.api.v1.endpoints import workflow
    store = Mock()
    store.get.return_value = {"image_id": "photo", "subject": "dh:2"}
    store.put.side_effect = lambda row: row
    build = Mock(return_value={"image_id": "photo", "subject": "dh:1"})
    monkeypatch.setattr(workflow, "_needs_record_db", lambda: None)
    monkeypatch.setattr(workflow, "get_workflow_store", lambda: store)
    monkeypatch.setattr(workflow, "build_for", build)
    row = await workflow.one_workflow("photo", refresh=False, subject="dh:1")
    assert row["subject"] == "dh:1"
    build.assert_called_once_with("photo", subject="dh:1")

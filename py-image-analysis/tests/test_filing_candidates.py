"""Repeated URLs must not conceal known reuse of an immutable image asset."""
import pytest

from app.core.submission_verdict import SubmissionVerdictStore
from app.core.record_db import RecordDatabaseError
from tests.test_candidates import run, FakeVisits, visit


@pytest.fixture
def filing_store(record_tables, monkeypatch):
    monkeypatch.setattr("app.core.submission_verdict.get_record_db", lambda: record_tables)
    store = SubmissionVerdictStore(record_tables)
    store.put({"image_id": "img_upload", "subject": "dh:10", "dh_id": 10,
               "source_url": "s3://upload.jpg", "dealer_id": "original-account",
               "visit_date": "2025-07-01", "state": "cleared"})
    return store


def test_same_url_in_another_visit_is_an_identity_candidate(filing_store):
    found = run(dh_id=20, dealer_id="new-account")
    assert len(found.duplicates) == 1
    prior = found.duplicates[0]
    assert prior.source_url == found.upload.source_url
    assert prior.dh_id == 10
    assert prior.dealer_id == "original-account"
    assert prior.same_dealer is False
    assert prior.days_apart == 31
    assert found.read_errors == []


def test_retry_of_the_same_visit_does_not_accuse_itself(filing_store):
    assert run(dh_id=10).candidates == []


def test_unscoped_request_does_not_guess_its_visit(filing_store):
    assert run().candidates == []


def test_missing_old_metadata_is_not_filled_from_latest_visit(filing_store):
    filing_store.put({"image_id": "img_upload", "subject": "dh:10", "dh_id": 10,
                      "source_url": "s3://upload.jpg", "state": "cleared"})
    latest = visit("s3://upload.jpg", date="2025-08-01", dealer="new-account")
    found = run(dh_id=20, visit_db=FakeVisits(details={latest.source_url: latest}))
    assert found.duplicates[0].visit_date is None
    assert found.duplicates[0].dealer_id is None
    assert found.duplicates[0].same_dealer is None


def test_ledger_outage_is_retryable_evidence_failure(monkeypatch):
    def down():
        raise RecordDatabaseError("unavailable")
    monkeypatch.setattr("app.core.submission_verdict.get_record_db", down)
    found = run(dh_id=20)
    assert found.read_errors
    assert "earlier filings" in found.read_errors[0]

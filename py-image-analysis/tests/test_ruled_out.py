"""Photos that leave the checking set: refused at intake, or flagged and not cleared.

Soumya, 2026-11-02: a photo the door turned away or the verdict flagged is not a
reference a new upload should be judged against. It leaves every bucket, copies
included. Two things it must not do:

  * drop the honest original of a file that was later filed again as a copy --
    the flag is on the copy's filing, not on the bytes;
  * hide a refusal a challenge released, or a flag head office approved.
"""
import pytest

from app.core.candidates import IDENTITY_BUCKET
from app.core.fraud_check import _FRAUD_WORDS
from app.core.record_db import RecordDatabaseError
from app.core.pipeline_record import TABLE as PIPELINE_TABLE, PipelineStore
from app.core.review_record import TABLE as REVIEW_TABLE, ReviewStore
from app.core.ruled_out import FLAGGED, RuledOut, RuledOutStore
from app.core.submission_verdict import SubmissionVerdictStore
from app.core.url_record import TABLE as URL_TABLE, UrlRecordStore
from tests.test_candidates import FakeUrls, FakeVectors, FakeVisits, run, visit

IDS = ["ro_held", "ro_released", "ro_flag", "ro_approved", "ro_upheld", "ro_open",
       "ro_orig", "ro_corpus", "ro_clean"]


def test_flagged_means_what_the_verdict_means():
    assert set(FLAGGED) == set(_FRAUD_WORDS)


# --- the store, against the record database --------------------------------------


@pytest.fixture
def db(record_tables):
    PipelineStore(record_tables).db
    ReviewStore(record_tables).db
    SubmissionVerdictStore(record_tables).db
    UrlRecordStore(record_tables).db
    for table in (PIPELINE_TABLE, REVIEW_TABLE):
        record_tables.execute(f"DELETE FROM {table} WHERE image_id = ANY(%s)", (IDS,))
    yield record_tables
    for table in (PIPELINE_TABLE, REVIEW_TABLE):
        record_tables.execute(f"DELETE FROM {table} WHERE image_id = ANY(%s)", (IDS,))


def _state(db, image_id, state):
    db.execute(f"INSERT INTO {PIPELINE_TABLE} (image_id, state) VALUES (%s, %s)", (image_id, state))


def _filing(db, image_id, dh_id, fraud="", state="in_review", decision="none"):
    link = f"s3://{image_id}-{dh_id}.jpg"
    SubmissionVerdictStore(db).put({"image_id": image_id, "subject": f"dh:{dh_id}", "dh_id": dh_id,
                                    "source_url": link, "state": state, "fraud": fraud})
    if decision != "none":
        db.execute(f"INSERT INTO {REVIEW_TABLE} (image_id, subject, reason, decision) "
                   "VALUES (%s, %s, 'fraud', %s)", (image_id, f"dh:{dh_id}", decision))
    return link


def _link(db, image_id, link):
    db.execute(f"INSERT INTO {URL_TABLE} (url_sha256, source_url, image_id, status) "
               "VALUES (md5(%s) || md5(%s), %s, %s, 'ingested')", (link, link, link, image_id))


def test_a_refusal_is_out_and_a_released_one_is_not(db):
    _state(db, "ro_held", "held")
    _state(db, "ro_released", "released")
    found = RuledOutStore(db).lookup(["ro_held", "ro_released"])
    assert found.refused == {"ro_held"}


def test_a_flag_is_out_until_head_office_approves_it(db):
    flag = _filing(db, "ro_flag", 1, fraud="fraud")
    _filing(db, "ro_approved", 2, fraud="suspected", decision=1)
    upheld = _filing(db, "ro_upheld", 3, decision=0)
    still_open = _filing(db, "ro_open", 4, fraud="fraud", decision=None)
    _filing(db, "ro_clean", 5, state="cleared")
    for image_id, link in (("ro_flag", flag), ("ro_upheld", upheld), ("ro_open", still_open)):
        _link(db, image_id, link)
    found = RuledOutStore(db).lookup(["ro_flag", "ro_approved", "ro_upheld", "ro_open", "ro_clean"])
    assert set(found.bad_filings) == {"ro_flag", "ro_upheld", "ro_open"}
    assert found.bad_filings["ro_flag"] == {(1, flag)}
    assert found.clean == {"ro_approved", "ro_clean"}


def test_an_honest_original_of_a_flagged_copy_stays_clean(db):
    """The same bytes filed twice: once honestly, once as a flagged copy."""
    _filing(db, "ro_orig", 1, state="cleared")
    _filing(db, "ro_orig", 2, fraud="fraud")
    # Filed before verdicts existed, or put in by the corpus fill: a link, no verdict.
    copy = _filing(db, "ro_corpus", 3, fraud="fraud")
    _link(db, "ro_corpus", copy)
    _link(db, "ro_corpus", "s3://history.jpg")
    found = RuledOutStore(db).lookup(["ro_orig", "ro_corpus"])
    assert found.clean == {"ro_orig", "ro_corpus"}


def test_nothing_asked_is_nothing_read(db):
    assert RuledOutStore(db).lookup([]) == RuledOut()


# --- the gather step, with the lookup faked ----------------------------------------


class FakeRuledOut:
    def __init__(self, found=None, fail=False):
        self.found = found or RuledOut()
        self.fail = fail
        self.asked = []

    def lookup(self, image_ids):
        self.asked.append(sorted(image_ids))
        if self.fail:
            raise RecordDatabaseError("record database down")
        return self.found


def _three():
    rows = [visit("s3://a.jpg"), visit("s3://b.jpg"), visit("s3://c.jpg")]
    urls = FakeUrls({"s3://a.jpg": "img_a", "s3://b.jpg": "img_b", "s3://c.jpg": "img_c"})
    return dict(visit_db=FakeVisits(rows), url_store=urls)


def test_refused_and_flagged_photos_leave_the_set():
    store = FakeRuledOut(RuledOut(refused={"img_a"}, bad_filings={"img_b": {(7, "s3://b.jpg")}}))
    found = run(ruled_out_store=store, **_three())
    assert [one.image_id for one in found.candidates] == ["img_c"]
    assert store.asked == [["img_a", "img_b", "img_c"]]
    assert any("2 photograph(s)" in gap and "refused" in gap for gap in found.gaps)
    assert found.read_errors == []


def test_a_flagged_file_with_an_honest_filing_stays():
    store = FakeRuledOut(RuledOut(bad_filings={"img_b": {(7, "s3://b.jpg")}}, clean={"img_b"}))
    found = run(ruled_out_store=store, **_three())
    assert {one.image_id for one in found.candidates} == {"img_a", "img_b", "img_c"}


def test_only_the_bad_filing_of_the_uploads_own_file_leaves(monkeypatch):
    from app.core import candidates as module
    from app.core.candidates import Candidate

    def filings(upload, settings, gaps):
        return [Candidate(index=0, source_url=f"s3://upload-{dh}.jpg", image_id=upload.image_id,
                          buckets=[IDENTITY_BUCKET], same_image=True, similarity=1.0, dh_id=dh)
                for dh in (10, 11)]
    monkeypatch.setattr(module, "_previous_filings", filings)
    store = FakeRuledOut(RuledOut(refused={"img_upload"},
                                  bad_filings={"img_upload": {(11, "s3://upload-11.jpg")}}))
    found = run(dh_id=20, ruled_out_store=store)
    assert [one.dh_id for one in found.duplicates] == [10]


def test_an_outage_is_a_read_error_and_keeps_the_set():
    found = run(ruled_out_store=FakeRuledOut(fail=True), **_three())
    assert len(found.candidates) == 3
    assert any("refused or flagged" in error for error in found.read_errors)


def test_an_empty_set_asks_nothing():
    store = FakeRuledOut()
    run(ruled_out_store=store, vector_store=FakeVectors())
    assert store.asked == []

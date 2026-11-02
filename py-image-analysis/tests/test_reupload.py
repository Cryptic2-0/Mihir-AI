"""Reupload attempts, what is left and until when: `reupload_state`."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.core.reupload import reupload_state
from tests.test_my_photos import queue
from tests.test_visit_check import check, jobs  # noqa: F401 -- fixtures, used by name
from tests.test_intake_challenge import (  # noqa: F401
    _challenge_wired,
    _seed_check,
    challenges,
    wired,
)

SETTINGS = SimpleNamespace(reupload_max_attempts=3, reupload_window_minutes=60)
T = datetime(2026, 11, 2, 10, 0, 0)
FMT = "%Y-%m-%d %H:%M:%S"


def refused(intakes, tables, n, link, at=T, dh_id=1):
    key = check(intakes, tables, intake_id=f"{n}" * 64, image_id=f"img-{n}", dh_id=dh_id,
                checked_at=at.strftime(FMT))
    tables.execute("UPDATE image_intake SET source_url = %s WHERE intake_id = %s", (link, key))
    return key


def state(jobs, intakes, current="refused", now=T + timedelta(minutes=10), dh_id=1):
    return reupload_state(dh_id, current, jobs, intakes, SETTINGS, now=now)


def test_never_refused_has_no_deadline(jobs, intake_records):
    queue(jobs, 1, source_url="https://crm/a.jpg")
    got = state(jobs, intake_records, current="checking")
    assert got == {"is_reupload": False, "used": 0, "max": 3, "remaining": 3,
                   "deadline": None, "allowed": False}


def test_first_refusal_starts_the_clock_and_allows_reupload(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    got = state(jobs, intake_records)
    assert got["used"] == 0 and got["remaining"] == 3 and got["is_reupload"] is False
    assert got["deadline"] == (T + timedelta(minutes=60)).strftime(FMT) and got["allowed"] is True


def test_second_photo_is_a_reupload_and_uses_one(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    queue(jobs, 1, source_url="https://crm/b.jpg")
    got = state(jobs, intake_records)
    assert got["is_reupload"] is True and got["used"] == 1 and got["remaining"] == 2
    assert got["deadline"] == (T + timedelta(minutes=60)).strftime(FMT)


def test_same_link_twice_counts_once(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    queue(jobs, 1, source_url="https://crm/a.jpg")
    assert state(jobs, intake_records)["used"] == 0


def test_challenge_released_job_is_not_an_attempt(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    queue(jobs, 1, source_url="https://crm/other.jpg", meta={"released_by": "challenge"})
    assert state(jobs, intake_records)["used"] == 0


def test_three_reuploads_leave_none(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    for link in ("b", "c", "d"):
        job = queue(jobs, 1, source_url=f"https://crm/{link}.jpg")
        jobs.db.execute("UPDATE pipeline_jobs SET state = 'done' WHERE job_id = %s", (job["job_id"],))
    got = state(jobs, intake_records)
    assert got["used"] == 3 and got["remaining"] == 0 and got["allowed"] is False


def test_window_expired_is_not_allowed(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    got = state(jobs, intake_records, now=T + timedelta(minutes=61))
    assert got["remaining"] == 3 and got["allowed"] is False


def test_accepted_is_not_allowed(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    assert state(jobs, intake_records, current="accepted")["allowed"] is False


def test_first_refusal_not_the_latest_sets_the_deadline(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg", at=T)
    refused(intake_records, record_tables, 2, "https://crm/b.jpg", at=T + timedelta(minutes=30))
    got = state(jobs, intake_records, now=T + timedelta(minutes=40))
    assert got["deadline"] == (T + timedelta(minutes=60)).strftime(FMT)


def test_refusal_without_a_check_row_starts_the_clock_from_its_job(jobs, intake_records):
    job = queue(jobs, 1, source_url="https://crm/a.jpg")
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', outcome = 'held', finished_at = %s "
                    "WHERE job_id = %s", (T.strftime(FMT), job["job_id"]))
    got = state(jobs, intake_records)
    assert got["deadline"] == (T + timedelta(minutes=60)).strftime(FMT) and got["allowed"] is True


def test_same_bytes_under_a_new_link_is_not_a_reupload(jobs, intake_records, record_tables):
    for link in ("a", "b"):
        job = queue(jobs, 1, source_url=f"https://crm/{link}.jpg")
        jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', image_id = 'img-same' "
                        "WHERE job_id = %s", (job["job_id"],))
    assert state(jobs, intake_records, current="accepted")["used"] == 0


def test_the_crms_current_link_counts_before_it_is_queued(jobs, intake_records, record_tables):
    refused(intake_records, record_tables, 1, "https://crm/a.jpg")
    got = reupload_state(1, "not_seen", jobs, intake_records, SETTINGS,
                         now=T + timedelta(minutes=10), current_link="https://crm/b.jpg")
    assert got["used"] == 1 and got["is_reupload"] is True

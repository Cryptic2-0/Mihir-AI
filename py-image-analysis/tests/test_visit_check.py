"""What became of one CRM visit's photograph, as the Retail CRM app asks it.

The app files the visit through the CRM and keeps the `dh_id` it got back; the
feeder queues the visit; the app then asks `GET /api/v1/intake/visit/{dh_id}`.
"""
import pytest

from app.core.intake_record import TABLE as INTAKE_TABLE
from app.core.job_store import JobStore
from app.core.visit_check import visit_status
from tests.test_intake_challenge import (  # noqa: F401 -- fixtures, used by name
    _challenge_wired,
    _seed_check,
    challenges,
    wired,
)


@pytest.fixture
def jobs(record_tables):
    return JobStore(record_tables)


def check(intakes, record_tables, *, intake_id, image_id, dh_id, verdict="reupload",
          post_user="ravi.k", checked_at="2026-10-28 10:00:00"):
    _seed_check(intakes, intake_id=intake_id, verdict=verdict)
    record_tables.execute(
        f"UPDATE {INTAKE_TABLE} SET image_id = %s, dh_id = %s, post_user = %s, checked_at = %s "
        "WHERE intake_id = %s",
        (image_id, dh_id, post_user, checked_at, intake_id),
    )
    return intake_id


def done(jobs, dh_id, *, image_id="", outcome="", meta=None, source_url=""):
    job = jobs.add("intake", subject=f"dh:{dh_id}", dh_id=dh_id, source_url=source_url, meta=meta or {})
    jobs.db.execute(
        "UPDATE pipeline_jobs SET state = 'done', image_id = %s, outcome = %s WHERE job_id = %s",
        (image_id, outcome, job["job_id"]),
    )
    return job


# --- the state, from the job and the check -------------------------------------


def test_a_visit_nobody_has_seen_is_not_seen(jobs, intake_records):
    answer = visit_status(1, jobs, intake_records)
    assert answer["state"] == "not_seen" and answer["row"] is None


def test_a_waiting_job_says_how_many_are_ahead(jobs, intake_records):
    for dh_id in (1, 2, 3):
        jobs.add("intake", subject=f"dh:{dh_id}", dh_id=dh_id)
    answer = visit_status(3, jobs, intake_records)
    assert answer["state"] == "checking" and answer["ahead"] == 2


def test_a_running_job_is_checking_with_none_ahead(jobs, intake_records):
    jobs.add("intake", subject="dh:1", dh_id=1)
    jobs.claim("intake")
    answer = visit_status(1, jobs, intake_records)
    assert answer["state"] == "checking" and answer["ahead"] == 0


def test_a_failed_job_is_failed(jobs, intake_records):
    job = jobs.add("intake", subject="dh:1", dh_id=1)
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'failed' WHERE job_id = %s", (job["job_id"],))
    assert visit_status(1, jobs, intake_records)["state"] == "failed"


def test_a_refusal_answers_from_the_check_of_the_jobs_photo(jobs, intake_records, record_tables):
    key = check(intake_records, record_tables, intake_id="a" * 64, image_id="img-7", dh_id=7)
    done(jobs, 7, image_id="img-7", outcome="held")
    answer = visit_status(7, jobs, intake_records)
    assert answer["state"] == "refused" and answer["row"]["intake_id"] == key


def test_a_reused_verdict_answers_for_the_second_visit(jobs, intake_records, record_tables):
    """The same bytes under a second visit write no second check row."""
    key = check(intake_records, record_tables, intake_id="a" * 64, image_id="img-7", dh_id=7)
    done(jobs, 8, image_id="img-7", outcome="held")
    answer = visit_status(8, jobs, intake_records)
    assert answer["state"] == "refused" and answer["row"]["intake_id"] == key


def test_an_accepted_photo_is_accepted(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="b" * 64, image_id="img-9", dh_id=9,
          verdict="accept")
    done(jobs, 9, image_id="img-9", outcome="queued_fraud")
    assert visit_status(9, jobs, intake_records)["state"] == "accepted"


def test_a_check_with_no_job_answers_from_its_dh_id(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="c" * 64, image_id="img-5", dh_id=5)
    answer = visit_status(5, jobs, intake_records)
    assert answer["state"] == "refused" and answer["row"]["intake_id"] == "c" * 64


def test_a_challenge_release_is_not_the_visits_own_check(jobs, intake_records, record_tables):
    check(intake_records, record_tables, intake_id="a" * 64, image_id="img-10", dh_id=10)
    done(jobs, 10, image_id="img-10", outcome="held")
    jobs.add("intake", subject="dh:10", dh_id=10,
             meta={"released_by": "challenge", "intake_id": "a" * 64})
    assert visit_status(10, jobs, intake_records)["state"] == "refused"


def test_a_visit_filed_again_is_not_answered_from_its_old_photo(jobs, intake_records, record_tables):
    """A second filing that day keeps the `dh_id` and puts a new photo on the row."""
    check(intake_records, record_tables, intake_id="a" * 64, image_id="img-7", dh_id=7)
    done(jobs, 7, image_id="img-7", outcome="held", source_url="http://x/7.jpg")
    assert visit_status(7, jobs, intake_records, current_link="http://x/7.jpg")["state"] == "refused"
    answer = visit_status(7, jobs, intake_records, current_link="http://x/7-again.jpg")
    assert answer["state"] == "not_seen" and answer["row"] is None


def test_a_done_job_with_no_check_reads_its_outcome(jobs, intake_records):
    done(jobs, 11, outcome="held")
    done(jobs, 12, outcome="queued_fraud")
    assert visit_status(11, jobs, intake_records)["state"] == "refused"
    assert visit_status(12, jobs, intake_records)["state"] == "accepted"


# --- the route --------------------------------------------------------------------


def test_the_route_words_the_reasons_and_shows_the_challenge(wired, record_tables, monkeypatch):
    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/visit.jpg", described=True)
    client.post(f"/api/v1/intake/{intake_id}/challenge",
                data={"reason": "The house is in the frame", "challenger": "ravi.k"})

    answer = client.get("/api/v1/intake/visit/4242")

    assert answer.status_code == 200
    body = answer.json()
    assert body["dh_id"] == 4242 and body["state"] == "refused"
    assert body["reasons"][0]["rule"] == "building_incomplete"
    assert body["reasons"][0]["message"]
    assert body["check"]["intake_id"] == intake_id
    assert body["check"]["source_url"] == "https://example.invalid/visit.jpg"
    assert body["check"]["challenged"] is True
    assert body["check"]["challenge_reason"] == "The house is in the frame"


def test_the_route_answers_not_seen_for_an_unknown_visit(wired, record_tables, monkeypatch):
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_job_store", lambda: JobStore(record_tables))
    client, _ = wired
    body = client.get("/api/v1/intake/visit/999").json()
    assert body["state"] == "not_seen" and body["check"] is None and body["reasons"] == []


def test_the_list_narrows_to_one_employee_and_one_visit(wired, record_tables):
    client, intakes = wired
    check(intakes, record_tables, intake_id="a" * 64, image_id="img-1", dh_id=1, post_user="ravi.k")
    check(intakes, record_tables, intake_id="b" * 64, image_id="img-2", dh_id=2, post_user="ravi.k")
    check(intakes, record_tables, intake_id="c" * 64, image_id="img-3", dh_id=3, post_user="asha.m")

    mine = client.get("/api/v1/intake", params={"post_user": "ravi.k"}).json()
    one = client.get("/api/v1/intake", params={"dh_id": 2}).json()

    assert sorted(c["intake_id"] for c in mine["checks"]) == ["a" * 64, "b" * 64]
    assert mine["total"] == 2
    assert [c["intake_id"] for c in one["checks"]] == ["b" * 64]


def test_the_route_compares_the_check_with_the_visits_photo_now(wired, record_tables, monkeypatch):
    from types import SimpleNamespace

    client, jobs, intake_id = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/visit.jpg", described=True)
    monkeypatch.setattr("app.core.visit_db.get_visit_db",
                        lambda: SimpleNamespace(link_of=lambda dh_id: "https://example.invalid/again.jpg"))
    assert client.get("/api/v1/intake/visit/4242").json()["state"] == "not_seen"

    monkeypatch.setattr("app.core.visit_db.get_visit_db",
                        lambda: SimpleNamespace(link_of=lambda dh_id: "https://example.invalid/visit.jpg"))
    assert client.get("/api/v1/intake/visit/4242").json()["state"] == "refused"


def test_the_list_narrows_to_the_challenged_checks(wired, record_tables, challenges):
    """The Challenged view: the refusals somebody objected to, whatever came of it."""
    client, intakes = wired
    check(intakes, record_tables, intake_id="a" * 64, image_id="img-1", dh_id=1)
    check(intakes, record_tables, intake_id="b" * 64, image_id="img-2", dh_id=2)
    challenges.put({"intake_id": "b" * 64, "challenged": True, "challenger": "ravi.k",
                    "reason": "The house is in the frame"})

    objected = client.get("/api/v1/intake", params={"challenged": True}).json()
    others = client.get("/api/v1/intake", params={"challenged": False}).json()

    assert [c["intake_id"] for c in objected["checks"]] == ["b" * 64]
    assert objected["total"] == 1
    assert [c["intake_id"] for c in others["checks"]] == ["a" * 64]

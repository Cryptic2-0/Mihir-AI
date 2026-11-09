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


def test_the_route_says_what_the_photo_shows(wired, record_tables, monkeypatch):
    # The app shows this under "What the photo shows", on accepts and refusals
    # alike: `intake_note` is written only on a refusal.
    import app.api.v1.endpoints.intake as module

    client, _, _ = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/visit.jpg", described=False)
    module.get_scene_record_store().put(
        {"image_id": "img-challenge-1", "summary": "A two-storey house with its walls plastered."})

    check = client.get("/api/v1/intake/visit/4242").json()["check"]
    listed = client.get("/api/v1/intake", params={"dh_id": 4242}).json()["checks"][0]

    assert check["photo_description"] == "A two-storey house with its walls plastered."
    assert listed["photo_description"] == "A two-storey house with its walls plastered."


def test_a_photo_never_described_has_no_description(wired, record_tables, monkeypatch):
    client, _, _ = _challenge_wired(
        wired, record_tables, monkeypatch,
        source_url="https://example.invalid/visit.jpg", described=False)

    assert client.get("/api/v1/intake/visit/4242").json()["check"]["photo_description"] == ""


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


# --- the app's call: the photo is saved, check it now ----------------------------


class Crm:
    """One CRM visit as the route reads it."""

    def __init__(self, link="https://example.invalid/77.jpg", dealer="D1", allowed=("D1",),
                 dated=True):
        from app.core.visit_db import VisitDetail

        self.link = link
        self.allowed = set(allowed)
        self.row = VisitDetail(source_url=link or "", dh_id=77, dealer_id=dealer,
                               post_user="ravi.k", location="Pune", latitude=18.5,
                               longitude=73.8, visit_date="2026-10-30")
        self.dated = dated

    def link_of(self, dh_id):
        return self.link

    def filed_between(self, low, high, limit=500):
        return [self.row] if self.dated and low < 77 <= high and self.link else []

    def dealers_of_kind(self, dealer_ids, account_type_id):
        return {d for d in dealer_ids if d in self.allowed}

    office = False

    def office_visits(self, rows):
        return {r.dh_id for r in rows} if self.office else set()


@pytest.fixture
def app_call(wired, record_tables, monkeypatch):
    """The route with the job store on the test database, a fake CRM visit 77,
    the queue switched on and a stand-in intake step."""
    import app.api.v1.endpoints.intake as module
    import app.core.queue_worker as worker
    from app.core.steps import StepResult

    client, intakes = wired
    jobs = JobStore(record_tables)
    monkeypatch.setattr(module, "get_job_store", lambda: jobs)
    monkeypatch.setattr(worker, "get_job_store", lambda: jobs)

    class On:
        def enabled(self, step):
            return True

        def cap_inr(self, step):
            return None

    monkeypatch.setattr(worker, "get_queue_switches", lambda: On())
    crm = Crm()
    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: crm)
    ran = type("Ran", (list,), {"slow": 0})()

    async def intake_step(job, settings=None):
        ran.append(job["dh_id"])
        if ran.slow:
            import asyncio

            await asyncio.sleep(ran.slow)
        check(intakes, record_tables, intake_id="e" * 64, image_id="img-77", dh_id=77)
        record_tables.execute(f"UPDATE {INTAKE_TABLE} SET source_url = %s WHERE intake_id = %s",
                              (crm.link, "e" * 64))
        return StepResult(None, "held", image_id="img-77")

    monkeypatch.setitem(worker.RUNNERS, "intake", intake_step)
    return client, jobs, crm, ran


def saved(client, dh_id=77, **body):
    return client.post(f"/api/v1/intake/visit/{dh_id}", json={"photo_saved": True, **body})


def test_the_app_call_checks_the_photo_and_answers_in_the_same_call(app_call):
    client, jobs, _, ran = app_call
    answer = saved(client)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["state"] == "refused" and body["check"]["intake_id"] == "e" * 64
    assert body["reasons"][0]["rule"] == "building_incomplete"
    assert ran == [77]
    job = jobs.latest_for_dh("intake", 77)
    assert job["state"] == "done" and job["subject"] == "dh:77"
    assert job["post_user"] == "ravi.k" and job["meta"]["source"] == "crm"


def test_the_app_call_twice_checks_once(app_call):
    client, _, _, ran = app_call
    saved(client)
    assert saved(client).json()["state"] == "refused"
    assert ran == [77]


def test_a_slow_check_answers_checking(app_call, monkeypatch):
    """Past VISIT_CHECK_WAIT_S the call answers `checking`; the check goes on."""
    import app.api.v1.endpoints.intake as module
    from app.config import get_settings

    client, _, _, ran = app_call
    quick = get_settings().model_copy(update={"visit_check_wait_s": 0.05})
    monkeypatch.setattr(module, "get_settings", lambda: quick)
    ran.slow = 0.5
    assert saved(client).json()["state"] == "checking"
    assert ran == [77]


def _hold_dealer_d1(jobs):
    """A running intake job for dealer D1: the same IHB as CRM visit 77, so the
    visit's own job is held behind it. Returns the running row."""
    jobs.add("intake", subject="dh:9", dealer_id="D1", post_user="x")
    return jobs.claim("intake")


def test_the_app_call_waits_for_the_same_dealer_then_checks(app_call, monkeypatch):
    import threading
    import time

    import app.core.queue_worker as worker

    client, jobs, _, ran = app_call
    monkeypatch.setattr(worker, "HOLD_RETRY_S", 0.01)
    running = _hold_dealer_d1(jobs)
    assert running is not None
    lifter = threading.Thread(
        target=lambda: (time.sleep(0.1), jobs.finish(running["job_id"],
                                                     started_at=running["started_at"])))
    lifter.start()
    try:
        assert saved(client).json()["state"] == "refused"
    finally:
        lifter.join()
    assert ran == [77]


def test_the_app_call_held_past_its_budget_answers_checking_and_leaves_it_queued(
        app_call, monkeypatch):
    import app.api.v1.endpoints.intake as module
    import app.core.queue_worker as worker
    from app.config import get_settings

    client, jobs, _, ran = app_call
    monkeypatch.setattr(worker, "HOLD_RETRY_S", 0.01)
    quick = get_settings().model_copy(update={"visit_check_wait_s": 0.05})
    monkeypatch.setattr(module, "get_settings", lambda: quick)
    _hold_dealer_d1(jobs)
    assert saved(client).json()["state"] == "checking"
    assert ran == []
    assert jobs.latest_for_dh("intake", 77)["state"] == "waiting"


def test_the_feeder_after_the_app_call_queues_nothing_new(app_call):
    from app.core.feeder import queue_visit

    client, jobs, crm, ran = app_call
    saved(client)
    again = queue_visit(jobs, "crm", crm.row)
    assert again["job_id"] == jobs.latest_for_dh("intake", 77)["job_id"]
    assert ran == [77]


def test_a_new_photo_on_the_same_visit_is_checked_again(app_call):
    import dataclasses

    client, _, crm, ran = app_call
    saved(client)
    crm.link = "https://example.invalid/77-again.jpg"
    crm.row = dataclasses.replace(crm.row, source_url=crm.link)
    saved(client)
    assert ran == [77, 77]


def test_the_check_goes_on_after_the_call_answers(app_call, monkeypatch):
    """The caller's wait ended at its budget; the check was still recorded."""
    import time

    import app.api.v1.endpoints.intake as module
    from app.config import get_settings

    client, jobs, _, ran = app_call
    quick = get_settings().model_copy(update={"visit_check_wait_s": 0.05})
    monkeypatch.setattr(module, "get_settings", lambda: quick)
    ran.slow = 0.5
    assert saved(client).json()["state"] == "checking"
    # The stand-in takes 0.5 s: look for the record for up to 5 s, so a loaded
    # machine does not fail it.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and jobs.latest_for_dh("intake", 77)["state"] != "done":
        time.sleep(0.05)
    assert jobs.latest_for_dh("intake", 77)["state"] == "done"


def test_the_default_budget_is_12_s():
    from app.config import get_settings

    assert get_settings().visit_check_wait_s == 12.0


def test_the_app_call_needs_the_photo_saved(app_call):
    client, _, _, ran = app_call
    assert saved(client, photo_saved=False).status_code == 400
    assert ran == []


def test_the_app_call_for_a_visit_the_crm_does_not_have_is_404(app_call):
    client, _, crm, ran = app_call
    crm.link = None
    assert saved(client).status_code == 404
    assert ran == []


def test_the_app_call_before_the_photo_lands_is_409(app_call):
    client, _, crm, ran = app_call
    crm.link = ""
    assert saved(client).status_code == 409
    assert ran == []


def test_the_app_call_for_another_kind_of_account_is_422(app_call):
    client, jobs, crm, ran = app_call
    crm.allowed = set()
    assert saved(client).status_code == 422
    assert ran == [] and jobs.latest_for_dh("intake", 77) is None


def test_the_app_call_for_an_office_visit_is_422(app_call):
    client, jobs, crm, ran = app_call
    crm.office = True
    answer = saved(client)
    assert answer.status_code == 422
    assert "office visit" in answer.json()["detail"]
    assert ran == [] and jobs.latest_for_dh("intake", 77) is None


def test_the_app_call_with_the_queue_off_leaves_the_visit_waiting(app_call, monkeypatch):
    import app.core.queue_worker as worker

    client, jobs, _, ran = app_call

    class Off:
        def enabled(self, step):
            return False

        def cap_inr(self, step):
            return None

    monkeypatch.setattr(worker, "get_queue_switches", lambda: Off())
    body = saved(client).json()
    assert body["state"] == "checking" and ran == []
    assert jobs.latest_for_dh("intake", 77)["state"] == "waiting"



# --- the app's floor reading: shown whatever the fraud check says -----------------


def _stage_wired(wired, record_tables, monkeypatch, *, verdict, outcome, reading=None):
    import app.api.v1.endpoints.intake as module

    client, intakes = wired
    jobs = JobStore(record_tables)
    monkeypatch.setattr(module, "get_job_store", lambda: jobs)
    check(intakes, record_tables, intake_id="e" * 64, image_id="img-stage", dh_id=4300, verdict=verdict)
    done(jobs, 4300, image_id="img-stage", outcome=outcome)
    asked = []

    def read(image_id, **kwargs):
        asked.append((image_id, kwargs))
        return reading

    monkeypatch.setattr(module, "reading_for_photo", read)
    monkeypatch.setattr(module, "_photo_position", lambda image_id: (22.58, 88.48))
    monkeypatch.setattr(module, "_reading_tmt", lambda row: None)
    return client, asked


# A stored reading's shape, gate fields included, as `reading_for_photo` returns it.
SUSPECTED = {
    "image_id": "img-stage", "subject": "dh:4300", "read_at": "2026-11-05 14:48:18",
    "comparison_id": "c" * 64, "passed_gate": "", "approved": None, "approved_by": "",
    "note": "Project 440680 has no usable floor estimate.", "dealer_id": "D1", "project_id": 440680,
    "headline_stage": "structural_frame", "headline_floor": 1, "floors_observed": 2,
    "floors_estimated": None, "whole_building_stage": "structural_frame",
    "floor_stages": [
        {"floor_index": 0, "stage": "structural_frame", "work_complete": False, "evidence": "columns"},
        {"floor_index": 1, "stage": "structural_frame", "work_complete": False, "evidence": "columns"},
    ],
}


def test_the_app_is_shown_an_accepted_photos_stage_with_nothing_of_the_fraud_check(
        wired, record_tables, monkeypatch):
    # Accepted at intake, and the verdict queue has it -- suspected or not, the
    # answer is the same shape: the stage, and no word of the gate.
    client, asked = _stage_wired(wired, record_tables, monkeypatch, verdict="accept",
                                 outcome="queued_fraud", reading=SUSPECTED)

    body = client.get("/api/v1/intake/visit/4300/stage").json()

    assert body["state"] == "ready"
    assert body["headline_stage"] == "structural_frame" and body["headline_floor"] == 1
    assert [row["floor_index"] for row in body["floor_stages"]] == [0, 1]
    for gate_word in ("passed_gate", "comparison_id", "approved", "approved_by", "verdict", "fraud", "note"):
        assert gate_word not in body
    assert asked[0][0] == "img-stage"
    assert asked[0][1]["subject"] == "dh:4300"
    assert (asked[0][1]["latitude"], asked[0][1]["longitude"]) == (22.58, 88.48)


def test_a_refused_photo_has_no_stage_for_the_app(wired, record_tables, monkeypatch):
    client, asked = _stage_wired(wired, record_tables, monkeypatch, verdict="reupload",
                                 outcome="held", reading=SUSPECTED)

    body = client.get("/api/v1/intake/visit/4300/stage").json()

    assert body["state"] == "not_accepted" and body["floor_stages"] == []
    assert asked == []


def test_an_accepted_photo_with_no_stage_on_file_says_so(wired, record_tables, monkeypatch):
    client, _ = _stage_wired(wired, record_tables, monkeypatch, verdict="accept",
                             outcome="queued_fraud", reading=None)

    assert client.get("/api/v1/intake/visit/4300/stage").json()["state"] == "no_reading"

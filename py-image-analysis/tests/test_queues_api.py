"""The queues routes: status, job lists, requeue, the feeder's switch, and the old /auto
routes retired."""
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.core.feeder import Feeder, FeedStore
from app.core.job_store import JobStore
from tests.test_feeder import FakeCrm, visit

# Fixtures and the intake-row helper of the challenge tests, used as they are.
from tests.test_intake_challenge import _seed_check, challenges, wired  # noqa: F401


class FakeSwitches:
    """Fixed switch answers: no config-manager call is made in tests."""

    STATES = {
        "intake": {"enabled": True, "source": "config-manager", "cap_inr": 400.0},
        "verdict": {"enabled": False, "source": "unset", "cap_inr": 1000.0},
        "stage": {"enabled": True, "source": "stale", "cap_inr": None},
    }

    def state(self, step):
        return dict(self.STATES[step])

    def peek(self, step):
        return dict(self.STATES[step])


@pytest.fixture
def jobs(record_tables, monkeypatch):
    store = JobStore(record_tables)
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_job_store", lambda: store)
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_queue_switches", lambda: FakeSwitches())
    return store


def test_queues_report_switch_depth_and_spend(client, jobs):
    jobs.add("intake", subject="dh:1")
    jobs.add("intake", subject="dh:2")
    jobs.add("intake", subject="dh:3")
    jobs.claim("intake")  # dh:1 is running
    jobs.claim("intake")  # dh:2 is running
    jobs.finish(jobs.claim("intake")["job_id"], cost_usd=0.5)
    jobs.add("intake", subject="dh:4")
    jobs.add("verdict", subject="dh:9")

    response = client.get("/api/v1/queues")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) >= {"feeder", "queues"}
    assert set(body["queues"]) == {"intake", "verdict", "stage"}
    intake = body["queues"]["intake"]
    assert intake["switch"] == {"enabled": True, "source": "config-manager"}
    assert intake["cap_inr"] == 400.0
    assert intake["spent_today_inr"] == 44.0  # $0.50 at 88 a dollar
    assert (intake["waiting"], intake["running"], intake["failed"]) == (1, 2, 0)
    assert intake["oldest_queued_at"]
    assert intake["current"]["step"] == "intake"
    verdict = body["queues"]["verdict"]
    assert verdict["switch"] == {"enabled": False, "source": "unset"}
    assert verdict["waiting"] == 1 and verdict["current"] is None
    assert body["queues"]["stage"]["cap_inr"] is None
    assert body["queues"]["stage"]["spent_today_inr"] == 0.0


def test_failed_jobs_are_listed_and_requeued(client, jobs):
    jobs.add("verdict", subject="dh:1")
    first = jobs.claim("verdict")
    for _ in range(3):  # three attempts, no waiting between them
        jobs.fail(first["job_id"], "boom", wait_s=0)
        jobs.claim("verdict")
    jobs.add("verdict", subject="dh:2")

    listed = client.get("/api/v1/queues/verdict/jobs?state=failed")
    assert listed.status_code == 200
    rows = listed.json()["jobs"]
    assert [row["job_id"] for row in rows] == [first["job_id"]]
    assert rows[0]["last_error"] == "boom"

    assert client.get("/api/v1/queues/nope/jobs").status_code == 404
    assert client.get("/api/v1/queues/verdict/jobs?state=nope").status_code == 422
    assert client.get("/api/v1/queues/verdict/jobs?limit=501").status_code == 422

    answer = client.post(f"/api/v1/queues/jobs/{first['job_id']}/requeue")
    assert answer.status_code == 200
    assert answer.json()["job"]["state"] == "waiting"
    # No longer failed: a second press, a waiting job and a missing one are all 404.
    assert client.post(f"/api/v1/queues/jobs/{first['job_id']}/requeue").status_code == 404
    assert client.post("/api/v1/queues/jobs/999999999/requeue").status_code == 404


def test_every_failed_job_of_a_queue_is_requeued_in_one_press(client, jobs):
    for subject in ("dh:1", "dh:2"):
        job = jobs.add("verdict", subject=subject)
        for _ in range(3):
            jobs.claim("verdict")
            jobs.fail(job["job_id"], "boom", wait_s=0)
    stuck = jobs.add("intake", subject="dh:3")
    for _ in range(3):
        jobs.claim("intake")
        jobs.fail(stuck["job_id"], "boom", wait_s=0)

    answer = client.post("/api/v1/queues/verdict/requeue-failed", data={"by": "ops"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"step": "verdict", "requeued": 2, "still_failed": 0}
    queues = client.get("/api/v1/queues").json()["queues"]
    assert (queues["verdict"]["waiting"], queues["verdict"]["failed"]) == (2, 0)
    assert queues["intake"]["failed"] == 1

    assert client.post("/api/v1/queues/nope/requeue-failed").status_code == 404


def test_active_intake_jobs_match_the_funnel_and_paginate(client, jobs):
    done = jobs.add("intake", subject="dh:1")
    jobs.claim("intake")
    jobs.finish(done["job_id"])
    failed = jobs.add("intake", subject="dh:2")
    for _ in range(3):
        jobs.claim("intake")
        jobs.fail(failed["job_id"], "failed", wait_s=0)
    running = jobs.add("intake", subject="dh:3")
    jobs.claim("intake")
    waiting = jobs.add("intake", subject="dh:4")
    jobs.add("verdict", subject="dh:5")

    response = client.get("/api/v1/queues/intake/jobs?state=active")
    assert response.status_code == 200, response.text
    assert [row["job_id"] for row in response.json()["jobs"]] == [
        running["job_id"], waiting["job_id"],
    ]
    page = client.get("/api/v1/queues/intake/jobs?state=active&limit=1&offset=1")
    assert page.status_code == 200, page.text
    assert [row["job_id"] for row in page.json()["jobs"]] == [waiting["job_id"]]


def test_the_worker_says_when_it_last_ticked_and_jobs_carry_their_outcome(
        client, jobs, monkeypatch):
    workers = {"intake": {"running": True, "last_tick": "running",
                          "last_tick_at": "2026-10-16 10:00:00", "last_error": ""}}
    monkeypatch.setattr("app.api.v1.endpoints.queues.worker_status", lambda: workers)

    worker = client.get("/api/v1/queues").json()["queues"]["intake"]["worker"]
    assert worker["last_tick"] == "running"
    assert worker["last_tick_at"] == "2026-10-16 10:00:00"

    a = jobs.add("stage", subject="dh:1", image_id="img-1")
    jobs.claim("stage")
    jobs.finish(a["job_id"], outcome="staged")
    listed = client.get("/api/v1/queues/stage/jobs").json()["jobs"]
    assert listed[0]["outcome"] == "staged"


def test_the_status_screens_never_wait_on_config_manager(client, jobs, monkeypatch):
    """`/queues` and `/auto/status` read what the workers last read, never a live switch."""

    class PeekOnly(FakeSwitches):
        def state(self, step):
            raise AssertionError("a live switch read on a status screen")

    monkeypatch.setattr("app.api.v1.endpoints.queues.get_queue_switches", lambda: PeekOnly())

    response = client.get("/api/v1/queues")
    assert response.status_code == 200, response.text
    assert response.json()["queues"]["intake"]["switch"]["enabled"] is True
    assert client.get("/api/v1/auto/status").json()["running"] is True


def test_clear_empties_only_the_waiting_jobs_of_intake_or_verdict(client, jobs):
    jobs.add("intake", subject="dh:1")
    jobs.claim("intake")  # dh:1 is running and finishes
    jobs.add("intake", subject="dh:2")
    jobs.add("intake", subject="dh:3")
    jobs.add("verdict", subject="dh:4")
    jobs.add("stage", subject="dh:5")

    answer = client.post("/api/v1/queues/intake/clear", data={"by": "ops"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"step": "intake", "cleared": 2}
    queues = client.get("/api/v1/queues").json()["queues"]
    assert (queues["intake"]["waiting"], queues["intake"]["running"]) == (0, 1)
    assert queues["verdict"]["waiting"] == 1

    assert client.post("/api/v1/queues/verdict/clear").json()["cleared"] == 1
    assert client.post("/api/v1/queues/stage/clear").status_code == 404
    assert client.post("/api/v1/queues/nope/clear").status_code == 404
    assert client.get("/api/v1/queues").json()["queues"]["stage"]["waiting"] == 1


def test_a_requeue_the_database_refuses_is_a_502_not_a_404(client, jobs, monkeypatch):
    from app.core.record_db import RecordDatabaseError

    def down(job_id):
        raise RecordDatabaseError("Statement failed: connection refused")

    monkeypatch.setattr(jobs, "requeue", down)
    response = client.post("/api/v1/queues/jobs/1/requeue")
    assert response.status_code == 502
    # The driver's words stay in the log; the client is told which database it was.
    assert response.json()["detail"] == "The record database could not answer."


def test_the_auto_status_watermark_is_the_crm_feeders_place(client, jobs, monkeypatch):
    class Feeder:
        store = SimpleNamespace(switch=lambda: {"enabled": True})

        def status(self):
            return {"crm": {"position": 4242, "last_poll_at": None, "last_error": None}}

    monkeypatch.setattr("app.api.v1.endpoints.queues.get_feeder", lambda: Feeder())
    assert client.get("/api/v1/auto/status").json()["watermark"] == 4242


@pytest.fixture
def feeder(record_tables, jobs, monkeypatch):
    """The feeder the routes press, on a fake CRM filed up to visit 101."""
    crm = FakeCrm([visit(100), visit(101)])
    one = Feeder(store=FeedStore(db=record_tables), jobs=jobs, sources={"crm": lambda: crm},
                 settings=get_settings().model_copy(update={
                     "auto_watcher_batch": 10, "auto_watcher_poll_interval_s": 5.0,
                     "auto_watcher_account_type_id": 0, "account_type_id": 10,
                     # No look-back: FakeCrm has no `filed_between` to answer one.
                     "auto_watcher_lookback": 0}))
    one.crm = crm
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_feeder", lambda: one)
    return one


def test_the_feeder_is_off_until_started_and_says_who(client, feeder):
    assert client.get("/api/v1/queues").json()["feeder_switch"]["enabled"] is False
    assert "feeder is stopped" in client.get("/api/v1/auto/status").json()["doing"]

    started = client.post("/api/v1/queues/feeder/start", data={"by": "ops"})
    assert started.status_code == 200, started.text
    assert started.json()["feeder_switch"]["enabled"] is True
    assert started.json()["feeder_switch"]["changed_by"] == "ops"
    assert client.get("/api/v1/queues").json()["feeder_switch"]["enabled"] is True
    assert "feeder is stopped" not in client.get("/api/v1/auto/status").json()["doing"]

    stopped = client.post("/api/v1/queues/feeder/stop")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["feeder_switch"]["enabled"] is False


def test_start_resumes_unless_told_from_now(client, feeder):
    feeder.store.advance("crm", 100)
    feeder.crm.rows += [visit(102), visit(103)]
    client.post("/api/v1/queues/feeder/start")
    assert feeder.store.position("crm") == 100  # 101 to 103 are still to be queued

    client.post("/api/v1/queues/feeder/stop")
    answer = client.post("/api/v1/queues/feeder/start?from_now=true")
    assert answer.status_code == 200, answer.text
    assert answer.json()["feeder"]["crm"]["position"] == 103
    assert feeder.store.position("crm") == 103


def test_a_start_from_now_that_cannot_read_the_crm_starts_nothing(client, feeder):
    def down():
        raise RuntimeError("CRM unreachable")

    feeder.crm.latest_dh_id = down
    answer = client.post("/api/v1/queues/feeder/start?from_now=true")
    assert answer.status_code == 502
    assert "CRM unreachable" in answer.json()["detail"]
    assert feeder.store.switch()["enabled"] is False


def test_start_and_stop_name_the_config_keys(client):
    for route in ("/api/v1/auto/start", "/api/v1/auto/stop"):
        response = client.post(route)
        assert response.status_code == 409
        detail = response.json()["detail"]
        for key in ("queueIntakeEnabled", "queueVerdictEnabled", "queueStageEnabled"):
            assert f"py-image-analysis.v1.{key}" in detail
        assert "config-manager" in detail


def test_the_old_queue_routes_are_gone(client):
    assert client.get("/api/v1/auto/queue").status_code in (404, 405)
    assert client.post("/api/v1/auto/queue/drain").status_code in (404, 405)
    assert client.post("/api/v1/auto/queue/x/requeue").status_code in (404, 405)


def test_the_auto_status_is_filled_from_the_queues(client, jobs):
    jobs.add("verdict", subject="dh:5")
    body = client.get("/api/v1/auto/status").json()
    assert body["running"] is True  # intake and stage are on
    assert body["behind"] == 1
    assert body["detected"] == 1
    assert "intake" in body["doing"] and "stage" in body["doing"]


def test_the_status_survives_a_failing_job_store(client, monkeypatch):
    class Broken:
        def summary(self, step):
            raise RuntimeError("database gone")

    monkeypatch.setattr("app.api.v1.endpoints.queues.get_queue_switches", lambda: FakeSwitches())
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_job_store", lambda: Broken())

    response = client.get("/api/v1/auto/status")

    assert response.status_code == 200
    body = response.json()
    assert body["running"] is False
    assert body["error"]


def test_a_challenged_photo_shows_how_many_are_ahead(wired, challenges, jobs, monkeypatch):  # noqa: F811
    import app.api.v1.endpoints.intake as module

    client, intake_records = wired
    monkeypatch.setattr(module, "get_job_store", lambda: jobs)
    intake_id = _seed_check(intake_records)
    jobs.add("verdict", subject="dh:1")
    jobs.add("verdict", subject="dh:2")
    jobs.add("verdict", subject="img:img-challenge-1", image_id="img-challenge-1")

    before = client.get("/api/v1/intake").json()["checks"][0]
    assert before["verdict_ahead"] is None  # not challenged

    challenges.put({"intake_id": intake_id, "challenged": True, "challenger": "fe",
                    "reason": "the whole plot is in frame"})
    after = client.get("/api/v1/intake").json()["checks"][0]
    assert after["intake_id"] == intake_id
    assert after["verdict_ahead"] == 2

    jobs.claim("verdict")  # dh:1 starts: one fewer ahead
    assert client.get("/api/v1/intake").json()["checks"][0]["verdict_ahead"] == 1


def test_clearing_intake_pins_the_feeders_look_back(client, jobs, feeder):
    """Clear deletes the waiting jobs; the look-back must not queue them again."""
    feeder.store.advance("crm", 101)
    assert client.post("/api/v1/queues/intake/clear", data={"by": "ops"}).status_code == 200
    assert feeder.store.floor("crm") == 101


def test_starting_the_feeder_pins_its_look_back(client, feeder):
    """A Start after a long stop must not re-read visits whose finished jobs were purged."""
    feeder.store.advance("crm", 101)
    assert client.post("/api/v1/queues/feeder/start", data={"by": "ops"}).status_code == 200
    assert feeder.store.floor("crm") == 101

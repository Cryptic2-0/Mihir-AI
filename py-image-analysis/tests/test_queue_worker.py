"""The queue workers: switch, cap, routing of outcomes, and independence of steps."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.core.job_store import JobStore, RETRY_WAITS_S
from app.core.queue_worker import QueueWorker, midnight_ist_local
from app.core.steps import RateLimited, StepFailure, StepResult


class Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 15, 12, 0, 0)

    def __call__(self):
        return self.now.strftime("%Y-%m-%d %H:%M:%S")

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Switches:
    def __init__(self, on=True, cap=None):
        self.on = on
        self.cap = cap

    def enabled(self, step):
        return self.on

    def cap_inr(self, step):
        return self.cap


class Settings:
    queue_idle_sleep_s = 0.01
    queue_stale_after_s = 900
    queue_lanes_intake = 2
    queue_lanes_verdict = 3
    queue_lanes_stage = 1
    visit_check_concurrency = 2


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(record_tables, clock):
    return JobStore(db=record_tables, clock=clock)


def make(step, run, store, switches=None, boundary="2000-01-01 00:00:00", lanes=1):
    return QueueWorker(
        step, run, store=store, switches=switches or Switches(), settings=Settings(),
        boundary=lambda: boundary, lanes=lanes,
    )


def go(coro):
    return asyncio.run(coro)


def test_an_off_switch_claims_nothing(store):
    store.add("intake", subject="dh:1")
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult(None, "x")

    worker = make("intake", run, store, Switches(on=False))
    assert go(worker.tick()) == "off"
    assert calls == [] and store.summary("intake")["waiting"] == 1


def test_a_reached_cap_claims_nothing(store):
    a = store.add("intake", subject="dh:1")
    store.claim("intake")
    store.finish(a["job_id"], cost_usd=400 / 88.0)  # exactly the cap
    store.add("intake", subject="dh:2")
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult(None, "x")

    worker = make("intake", run, store, Switches(cap=400.0))
    assert go(worker.tick()) == "capped"
    assert calls == [] and store.summary("intake")["waiting"] == 1


def test_cap_reached_mid_job_pauses_the_next(store):
    store.add("verdict", subject="dh:1")
    store.add("verdict", subject="dh:2")

    async def run(job):
        return StepResult(None, "x", cost_usd=100 / 88.0)

    worker = make("verdict", run, store, Switches(cap=100.0))
    assert go(worker.tick()) == "done"      # the job in flight finishes and pays
    assert go(worker.tick()) == "capped"    # the next one waits
    assert store.summary("verdict")["waiting"] == 1


def test_a_failure_waits_then_retries(store, clock):
    a = store.add("verdict", subject="dh:1")
    outcomes = [StepFailure("store down"), StepResult(None, "x")]

    async def run(job):
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    worker = make("verdict", run, store)
    assert go(worker.tick()) == "retry"
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 1 and "store down" in job["last_error"]
    assert go(worker.tick()) == "idle"      # not ready yet
    clock.advance(RETRY_WAITS_S[0])
    assert go(worker.tick()) == "done"
    assert store.get(a["job_id"])["state"] == "done"


def test_an_unexpected_error_fails_and_the_third_is_final(store, clock):
    a = store.add("verdict", subject="dh:1")

    async def run(job):
        raise ValueError("bug")

    worker = make("verdict", run, store)
    results = []
    for _ in range(3):
        results.append(go(worker.tick()))
        clock.advance(RETRY_WAITS_S[-1])
    assert results == ["retry", "retry", "failed"]
    assert store.get(a["job_id"])["state"] == "failed"
    assert worker.status()["last_error"] == "bug"


def test_a_failed_attempts_cost_counts(store):
    a = store.add("verdict", subject="dh:1")

    async def run(job):
        err = StepFailure("x")
        err.cost_usd = 0.01
        raise err

    go(make("verdict", run, store).tick())
    assert store.get(a["job_id"])["cost_usd"] == pytest.approx(0.01)


def test_a_rate_limit_waits_without_an_attempt(store, clock):
    a = store.add("verdict", subject="dh:1")

    async def run(job):
        raise RateLimited("slow down", wait_s=120)

    worker = make("verdict", run, store)
    assert go(worker.tick()) == "retry"
    job = store.get(a["job_id"])
    assert job["attempts"] == 0 and job["state"] == "waiting"
    clock.advance(119)
    assert go(worker.tick()) == "idle"


def test_success_adds_the_next_steps_job(store):
    a = store.add(
        "intake", subject="dh:7", image_id="old", dh_id=7, source_url="http://x/a.jpg",
        dealer_id="d1", post_user="u1", meta={"k": 1},
    )

    async def run(job):
        return StepResult("verdict", "kept", image_id="new", cost_usd=0.002)

    worker = make("intake", run, store)
    assert go(worker.tick()) == "done"
    done = store.get(a["job_id"])
    assert done["state"] == "done" and done["cost_usd"] == pytest.approx(0.002)
    nxt = store.claim("verdict")
    assert nxt["subject"] == "dh:7" and nxt["image_id"] == "new"
    assert (nxt["dh_id"], nxt["source_url"], nxt["dealer_id"], nxt["post_user"], nxt["meta"]) == (
        7, "http://x/a.jpg", "d1", "u1", {"k": 1})


@pytest.mark.parametrize("claim_next", [False, True])
def test_a_reclaimed_job_whose_next_job_exists_is_finished_without_running(store, clock, claim_next):
    a = store.add("intake", subject="dh:3")
    store.claim("intake")
    clock.advance(901)
    store.release_stale(900)  # attempts = 1, waiting again
    clock.advance(1)
    nxt = store.add("verdict", subject="dh:3")  # the first run's successor, queued after
    if claim_next:
        store.claim("verdict")
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult("verdict", "x", cost_usd=0.5)

    assert go(make("intake", run, store).tick()) == "done"
    assert calls == []
    job = store.get(a["job_id"])
    assert job["state"] == "done" and job["cost_usd"] == 0.0
    # Not a blank outcome: the row says why it finished without running.
    assert job["outcome"] == "next_queued"
    assert store.jobs("verdict")[0]["job_id"] == nxt["job_id"] and len(store.jobs("verdict")) == 1


def test_a_retried_job_with_no_next_job_runs_normally(store, clock):
    a = store.add("intake", subject="dh:4")
    store.claim("intake")
    store.fail(a["job_id"], "boom")
    clock.advance(RETRY_WAITS_S[0])
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult("verdict", "x", image_id="i")

    assert go(make("intake", run, store).tick()) == "done"
    assert len(calls) == 1 and store.claim("verdict")["subject"] == "dh:4"


def test_no_next_step_adds_nothing(store):
    store.add("stage", subject="dh:7")

    async def run(job):
        return StepResult(None, "done")

    assert go(make("stage", run, store).tick()) == "done"
    assert store.claim("verdict") is None


def test_status_reports_the_job_in_progress(store):
    store.add("intake", subject="dh:9")
    seen = {}

    async def run(job):
        seen.update(worker.status())
        return StepResult(None, "x")

    worker = make("intake", run, store)
    go(worker.tick())
    assert seen["current"]["subject"] == "dh:9" and seen["current"]["job_id"]
    after = worker.status()
    assert after["current"] is None and after["last_tick"] == "done" and after["ticks"] == 1
    assert after["step"] == "intake" and after["running"] is False


def test_status_says_running_while_a_job_is_in_hand_and_when_it_last_ticked(store):
    """`last_tick` was set only after the pass returned, so a worker deep in a long
    job read "idle" for the whole of it."""
    store.add("verdict", subject="dh:9")
    seen = {}

    async def run(job):
        seen.update(worker.status())
        return StepResult(None, "cleared")

    worker = make("verdict", run, store)
    assert worker.status()["last_tick_at"] == ""
    go(worker.tick())

    assert seen["last_tick"] == "running"
    assert datetime.strptime(seen["last_tick_at"], "%Y-%m-%d %H:%M:%S")
    after = worker.status()
    assert after["last_tick"] == "done"
    assert datetime.strptime(after["last_tick_at"], "%Y-%m-%d %H:%M:%S")


def test_a_success_clears_the_last_error(store, clock):
    store.add("verdict", subject="dh:1")
    outcomes = [StepFailure("store down"), StepResult(None, "cleared")]

    async def run(job):
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    worker = make("verdict", run, store)
    assert go(worker.tick()) == "retry"
    assert worker.status()["last_error"] == "store down"
    clock.advance(RETRY_WAITS_S[0])
    assert go(worker.tick()) == "done"
    assert worker.status()["last_error"] == ""


def test_the_job_row_keeps_the_photo_and_what_the_step_answered(store):
    """An intake job is queued with no image id, and the StepResult's photo and
    state were thrown away at finish, so the row said nothing about the outcome."""
    a = store.add("intake", subject="dh:7", source_url="http://x/a.jpg")

    async def run(job):
        return StepResult(None, "held", image_id="img-7")

    assert go(make("intake", run, store).tick()) == "done"
    done = store.get(a["job_id"])
    assert (done["state"], done["image_id"], done["outcome"]) == ("done", "img-7", "held")


def test_the_switches_are_kept_warm_even_while_every_worker_is_busy():
    """`/queues` only peeks, so something must re-read the switches every 30 s even
    when a long job holds a worker's own tick."""
    from app.core.queue_worker import keep_switches_warm

    read = []

    class Sw:
        def state(self, step):
            read.append(step)
            return {"enabled": True, "source": "config-manager", "cap_inr": None}

    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        raise asyncio.CancelledError  # one round is enough

    with pytest.raises(asyncio.CancelledError):
        go(keep_switches_warm(Sw(), sleep=sleep))
    assert read == ["intake", "verdict", "stage"] and waits == [30.0]


class Lease:
    """`QueueLease`, answering one way."""

    def __init__(self, holds):
        self._holds = holds

    def holds(self):
        return self._holds


def test_a_worker_whose_process_does_not_hold_the_queues_claims_nothing(store, clock):
    """The old task in a rolling deploy stands by: it claims nothing, and it sweeps
    nothing either -- a job that looks stale to it may be one the holder is running."""
    store.add("intake", subject="dh:1")
    store.claim("intake")
    store.add("intake", subject="dh:2")
    clock.advance(1000)  # past the 900 s sweep
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult(None, "x")

    worker = QueueWorker("intake", run, store=store, switches=Switches(), settings=Settings(),
                         boundary=lambda: "2000-01-01 00:00:00", lease=Lease(False))
    assert go(worker.tick()) == "standby"
    assert calls == []
    summary = store.summary("intake")
    assert (summary["running"], summary["waiting"]) == (1, 1)


def test_the_process_holding_the_queues_works_them(store):
    store.add("intake", subject="dh:1")

    async def run(job):
        return StepResult(None, "x")

    worker = QueueWorker("intake", run, store=store, switches=Switches(), settings=Settings(),
                         boundary=lambda: "2000-01-01 00:00:00", lease=Lease(True))
    assert go(worker.tick()) == "done"


def test_the_api_workers_answer_to_the_process_lease(monkeypatch):
    """The workers the API starts at boot are the ones a deploy overlaps."""
    from app.core import queue_worker

    lease = Lease(False)
    started = []
    monkeypatch.setattr("app.core.queue_lease.get_queue_lease", lambda: lease)
    monkeypatch.setattr(queue_worker, "_workers", {})
    monkeypatch.setattr(queue_worker, "_warmer", None)
    monkeypatch.setattr(QueueWorker, "start", lambda self: started.append(self))

    async def no_warmer(*_args, **_kwargs):
        return None

    monkeypatch.setattr(queue_worker, "keep_switches_warm", no_warmer)

    async def boot():
        queue_worker.start_workers(Settings())

    go(boot())
    assert sorted(worker.step for worker in started) == ["intake", "stage", "verdict"]
    assert all(worker._lease is lease for worker in started)


def test_a_standing_by_worker_waits_like_a_switched_off_one():
    sleeps = []
    outcomes = ["standby"]

    class Worker(QueueWorker):
        async def tick(self, lane=1):
            if not outcomes:
                raise asyncio.CancelledError
            return outcomes.pop(0)

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    worker = Worker("verdict", None, store=object(), switches=Switches(), settings=Settings())
    worker._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        go(worker._loop())
    assert sleeps == [worker.paused_sleep_s]


def test_midnight_ist_in_local_naive_time():
    value = midnight_ist_local()
    assert datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def test_midnight_ist_for_a_utc_and_an_ist_process():
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 10, 15, 20, 0, tzinfo=timezone.utc)  # 01:30 on the 16th in IST
    assert midnight_ist_local(now, timezone.utc) == "2026-10-15 18:30:00"
    assert midnight_ist_local(now, ist) == "2026-10-16 00:00:00"
    early = datetime(2026, 10, 15, 18, 0, tzinfo=timezone.utc)  # 23:30 on the 15th in IST
    assert midnight_ist_local(early, timezone.utc) == "2026-10-14 18:30:00"


def test_a_failed_add_of_the_next_job_retries_instead_of_losing_the_photo(store):
    a = store.add("intake", subject="dh:5")
    real_add = store.add
    calls = {"n": 0}

    def flaky_add(step, **kw):
        if step == "verdict" and calls["n"] == 0:
            calls["n"] += 1
            raise RuntimeError("db blip")
        return real_add(step, **kw)

    store.add = flaky_add

    async def run(job):
        return StepResult("verdict", "kept", image_id="img", cost_usd=0.002)

    worker = make("intake", run, store)
    assert go(worker.tick()) == "retry"
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and "could not queue the next step" in job["last_error"]
    assert job["cost_usd"] == pytest.approx(0.002)
    assert store.claim("verdict") is None
    # the retry (ready again) adds then finishes
    store.db.execute("UPDATE pipeline_jobs SET not_before = NULL WHERE job_id = %s", (a["job_id"],))
    assert go(worker.tick()) == "done"
    assert store.get(a["job_id"])["state"] == "done"
    assert store.claim("verdict")["subject"] == "dh:5"


def test_a_slow_verdict_does_not_stop_intake(store):
    for n in range(5):
        store.add("intake", subject=f"dh:{n}")
    for n in range(2):
        store.add("verdict", subject=f"dh:{100 + n}")
    stamps = {"intake": [], "verdict": []}

    async def intake(job):
        await asyncio.sleep(0.05)
        stamps["intake"].append(asyncio.get_running_loop().time())
        return StepResult(None, "x")

    async def verdict(job):
        await asyncio.sleep(2.0)
        stamps["verdict"].append(asyncio.get_running_loop().time())
        return StepResult(None, "x")

    async def main():
        workers = [make("intake", intake, store), make("verdict", verdict, store)]
        for w in workers:
            w.start()
        try:
            for _ in range(400):
                if len(stamps["verdict"]) >= 2 and len(stamps["intake"]) >= 5:
                    break
                await asyncio.sleep(0.05)
        finally:
            for w in workers:
                await w.stop()

    go(main())
    assert len(stamps["intake"]) == 5 and len(stamps["verdict"]) == 2
    assert max(stamps["intake"]) < stamps["verdict"][1]


def test_a_failing_tick_backs_off_up_to_a_minute_and_resets_on_success():
    """A store that is down fails every tick; the log must not get a traceback every 2 s."""
    outcomes = [RuntimeError("store down")] * 7 + ["idle", RuntimeError("store down")]
    sleeps = []

    class Worker(QueueWorker):
        async def tick(self, lane=1):
            if not outcomes:
                raise asyncio.CancelledError  # the end of the script: stop the loop
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    worker = Worker("verdict", None, store=object(), switches=Switches(), settings=Settings())
    worker._idle_s = 2.0
    worker._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        go(worker._loop())
    assert sleeps == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 2.0, 2.0]


def test_a_tick_that_goes_through_clears_the_error_a_failed_tick_left():
    """The record database went down and came back (stage, 2026-11-23): every
    lane kept "Could not connect" on the Queues panel for hours, while ticking
    idle, because only a finished JOB cleared it. A tick that goes through is
    the store answering again, so the outage's error goes with it."""
    outcomes = [RuntimeError("Could not connect to db"), "idle"]
    seen = []

    class Worker(QueueWorker):
        async def tick(self, lane=1):
            seen.append(self.status()["last_error"])
            if not outcomes:
                raise asyncio.CancelledError
            out = outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

    async def fake_sleep(seconds):
        pass

    worker = Worker("verdict", None, store=object(), switches=Switches(), settings=Settings())
    worker._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        go(worker._loop())
    assert seen == ["", "Could not connect to db", ""]


def test_a_jobs_own_error_is_not_cleared_by_the_tick_that_reported_it(store, clock):
    """A failed job's error is set inside a tick that itself goes through: that
    error stays until a job succeeds, as before."""
    store.add("verdict", subject="dh:1")

    async def run(job):
        raise StepFailure("judge down")

    class Once(QueueWorker):
        ticks = 0

        async def tick(self, lane=1):
            if Once.ticks:
                raise asyncio.CancelledError
            Once.ticks += 1
            return await super().tick(lane)

    async def fake_sleep(seconds):
        pass

    worker = Once("verdict", run, store=store, switches=Switches(), settings=Settings(),
                  boundary=lambda: "2000-01-01 00:00:00")
    worker._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        go(worker._loop())
    assert worker.status()["last_error"] == "judge down"


def test_run_now_runs_that_job_out_of_turn(store):
    from app.core.queue_worker import run_now

    store.add("intake", subject="dh:1")
    wanted = store.add("intake", subject="dh:2")
    ran = []

    async def run(job):
        ran.append(job["subject"])
        return StepResult("verdict", "queued_fraud", image_id="img-2")

    assert go(run_now("intake", wanted["job_id"], run=run, store=store,
                      switches=Switches(), settings=Settings())) == "done"
    assert ran == ["dh:2"]
    assert store.latest_for("intake", "dh:2")["state"] == "done"
    assert store.latest_for("intake", "dh:1")["state"] == "waiting"
    assert store.pending_for("verdict", "dh:2")["image_id"] == "img-2"


def test_run_now_leaves_the_job_waiting_when_the_step_is_off_or_capped(store):
    from app.core.queue_worker import run_now

    a = store.add("intake", subject="dh:1")
    store.claim("intake")
    store.finish(a["job_id"], cost_usd=400 / 88.0)
    wanted = store.add("intake", subject="dh:2")

    async def run(job):
        raise AssertionError("must not run")

    for switches, word in ((Switches(on=False), "off"), (Switches(cap=400.0), "capped")):
        assert go(run_now("intake", wanted["job_id"], run=run, store=store,
                          switches=switches, settings=Settings(),
                          boundary=lambda: "2000-01-01 00:00:00")) == word
    assert store.latest_for("intake", "dh:2")["state"] == "waiting"


def test_run_now_does_not_run_a_job_a_worker_already_took(store):
    from app.core.queue_worker import run_now

    wanted = store.add("intake", subject="dh:1")
    store.claim("intake")

    async def run(job):
        raise AssertionError("must not run twice")

    assert go(run_now("intake", wanted["job_id"], run=run, store=store,
                      switches=Switches(), settings=Settings())) == "taken"


def _held_behind_a_running_dealer(store):
    """A D1 job running and a D1 job waiting: the waiting one is held."""
    first = store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")
    running = store.claim("intake")
    assert running["job_id"] == first["job_id"]
    wanted = store.add("intake", subject="dh:2", dealer_id="D1", post_user="U2")
    return running, wanted


def test_run_now_waits_for_the_same_dealer_then_runs(store, monkeypatch):
    from app.core import queue_worker
    from app.core.queue_worker import run_now

    monkeypatch.setattr(queue_worker, "HOLD_RETRY_S", 0.01)
    running, wanted = _held_behind_a_running_dealer(store)
    ran = []

    async def run(job):
        ran.append(job["subject"])
        return StepResult(None, "x")

    async def main():
        async def finish_first():
            await asyncio.sleep(0.05)
            store.finish(running["job_id"], started_at=running["started_at"])

        task = asyncio.create_task(finish_first())
        word = await run_now("intake", wanted["job_id"], run=run, store=store,
                             switches=Switches(), settings=Settings(), wait_s=2.0)
        await task
        return word

    assert go(main()) == "done"
    assert ran == ["dh:2"]


def test_run_now_held_past_its_budget_leaves_the_job_waiting(store, monkeypatch):
    from app.core import queue_worker
    from app.core.queue_worker import run_now

    monkeypatch.setattr(queue_worker, "HOLD_RETRY_S", 0.01)
    _, wanted = _held_behind_a_running_dealer(store)
    ran = []

    async def run(job):
        ran.append(job["subject"])
        return StepResult(None, "x")

    assert go(run_now("intake", wanted["job_id"], run=run, store=store,
                      switches=Switches(), settings=Settings(), wait_s=0.05)) == "held"
    assert ran == []
    assert store.get(wanted["job_id"])["state"] == "waiting"


def test_run_now_answers_taken_when_a_lane_takes_the_held_job(store, monkeypatch):
    from app.core import job_store, queue_worker
    from app.core.queue_worker import run_now

    monkeypatch.setattr(queue_worker, "HOLD_RETRY_S", 0.01)
    running, wanted = _held_behind_a_running_dealer(store)
    ran = []

    async def run(job):
        ran.append(job["subject"])
        return StepResult(None, "x")

    def lane_finishes_and_takes():
        # One transaction, as a lane's finish and next claim are one moment to
        # the polling check: separately, its look could slip between them and
        # take the job itself.
        with store.db.transaction() as cursor:
            cursor.execute(job_store._CLAIM_LOCK_SQL, ("intake",))
            cursor.execute(f"UPDATE {job_store.TABLE} SET state = 'done' WHERE job_id = %s",
                           (running["job_id"],))
            now = store._now()
            cursor.execute(job_store._CLAIM_SQL, (now, "intake", now))
            assert cursor.fetchall()[0]["job_id"] == wanted["job_id"]

    async def main():
        async def lane():
            await asyncio.sleep(0.03)
            await asyncio.to_thread(lane_finishes_and_takes)

        task = asyncio.create_task(lane())
        word = await run_now("intake", wanted["job_id"], run=run, store=store,
                             switches=Switches(), settings=Settings(), wait_s=2.0)
        await task
        return word

    assert go(main()) == "taken"
    assert ran == []


def test_run_now_runs_at_most_the_cap_at_once(store, monkeypatch):
    from app.core import queue_worker
    from app.core.queue_worker import run_now

    monkeypatch.setattr(queue_worker, "HOLD_RETRY_S", 0.01)
    jobs = [store.add("intake", subject=f"dh:{n}", dealer_id=f"D{n}", post_user=f"U{n}")
            for n in (1, 2, 3)]
    state = {"now": 0, "peak": 0}

    async def run(job):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            await asyncio.sleep(0.1)
        finally:
            state["now"] -= 1
        return StepResult(None, "x")

    async def main():
        return await asyncio.gather(*(
            run_now("intake", job["job_id"], run=run, store=store, switches=Switches(),
                    settings=Settings(), wait_s=0.02)
            for job in jobs))

    assert sorted(go(main())) == ["busy", "done", "done"]
    assert state["peak"] == 2


def test_a_run_that_raises_frees_its_slot(store, monkeypatch):
    from app.core import queue_worker
    from app.core.queue_worker import run_now

    monkeypatch.setattr(queue_worker, "HOLD_RETRY_S", 0.01)

    class OneSlot(Settings):
        visit_check_concurrency = 1

    first = store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")
    second = store.add("intake", subject="dh:2", dealer_id="D2", post_user="U2")
    calls = []

    async def run(job):
        calls.append(job["subject"])
        if len(calls) == 1:
            raise RuntimeError("boom")
        return StepResult(None, "x")

    async def main():
        words = []
        for job in (first, second):
            words.append(await run_now("intake", job["job_id"], run=run, store=store,
                                       switches=Switches(), settings=OneSlot(), wait_s=0.05))
        return words

    assert go(main())[1] == "done"
    assert calls == ["dh:1", "dh:2"]


async def _until(condition, timeout_s=5.0):
    """Poll on the event loop until `condition()` holds, or fail the test."""
    for _ in range(int(timeout_s / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never held")


def test_stop_lets_the_job_in_hand_finish(store):
    """A deploy stopped the worker mid-job: the job was left `running` for 15 min
    and the re-run paid Gemini again. A job that ends inside the drain is kept."""
    a = store.add("intake", subject="dh:1")

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def run(job):
            started.set()
            await release.wait()
            return StepResult(None, "x")

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        asyncio.get_running_loop().call_later(0.1, release.set)
        await worker.stop(drain_s=2)
        return worker

    worker = go(main())
    assert store.get(a["job_id"])["state"] == "done"
    assert worker.status()["running"] is False


def test_stop_past_the_drain_hands_the_job_back_without_an_attempt(store):
    a = store.add("intake", subject="dh:1")

    async def main():
        started = asyncio.Event()

        async def run(job):
            started.set()
            await asyncio.Event().wait()  # never ends

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        await worker.stop(drain_s=0.1)

    go(main())
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 0
    assert "shutdown" in job["last_error"]


def test_stop_does_not_wait_out_a_paused_sleep(store):
    """Nothing is in hand while a switched-off worker sleeps its 30 s, so stop
    has nothing to drain and returns at once."""
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult(None, "x")

    async def main():
        worker = make("intake", run, store, Switches(on=False))
        worker.start()
        await _until(lambda: worker.status()["ticks"] >= 1)
        loop = asyncio.get_running_loop()
        began = loop.time()
        await worker.stop(drain_s=20)
        return loop.time() - began

    assert go(main()) < 2.0
    assert calls == []


def test_a_stopped_worker_claims_nothing_more(store):
    """The drain is for the job in hand: the worker does not take the next one."""
    store.add("intake", subject="dh:1")
    b = store.add("intake", subject="dh:2")

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def run(job):
            started.set()
            await release.wait()
            return StepResult(None, "x")

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        stopping = asyncio.ensure_future(worker.stop(drain_s=2))
        await asyncio.sleep(0.05)
        release.set()
        await stopping

    go(main())
    assert store.get(b["job_id"])["state"] == "waiting"


def test_a_cancelled_run_now_hands_its_job_back(store):
    """The app's out-of-turn check runs `run_now` in a task of its own; at
    shutdown that task is cancelled and must not strand the job either."""
    from app.core.queue_worker import run_now

    wanted = store.add("intake", subject="dh:1")

    async def main():
        started = asyncio.Event()

        async def forever(job):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(run_now("intake", wanted["job_id"], run=forever, store=store,
                                           switches=Switches(), settings=Settings()))
        await asyncio.wait_for(started.wait(), 5)
        assert store.get(wanted["job_id"])["state"] == "running"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    go(main())
    job = store.get(wanted["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 0


def test_a_hand_back_that_fails_is_logged_and_the_cancellation_still_goes_through(
        store, monkeypatch, caplog):
    import logging

    wanted = store.add("intake", subject="dh:1")

    def broken(job_id, reason="handed back at shutdown", **kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(store, "release", broken)

    async def main():
        started = asyncio.Event()

        async def forever(job):
            started.set()
            await asyncio.Event().wait()

        worker = make("intake", forever, store)
        task = asyncio.create_task(worker.run_one(wanted["job_id"]))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.ERROR, logger="app.core.queue_worker"):
        go(main())
    assert any("store down" in r.getMessage() or (r.exc_info and "store down" in str(r.exc_info[1]))
               for r in caplog.records)
    assert store.get(wanted["job_id"])["state"] == "running"  # left for the stale sweep


def test_shutdown_lets_the_apps_checks_finish_then_hands_the_rest_back(store):
    """The app's checks are tasks of the intake endpoint, not of a worker, so
    `stop_workers` never sees them: shutdown drains them on their own."""
    from app.api.v1.endpoints import intake
    from app.core.queue_worker import run_now

    quick = store.add("intake", subject="dh:1")
    stuck = store.add("intake", subject="dh:2")

    async def run(job):
        if job["subject"] == "dh:2":
            await asyncio.Event().wait()
        await asyncio.sleep(0.05)
        return StepResult(None, "x")

    async def main():
        for job in (quick, stuck):
            task = asyncio.create_task(run_now("intake", job["job_id"], run=run, store=store,
                                               switches=Switches(), settings=Settings()))
            intake._running_checks.add(task)
            task.add_done_callback(intake._log_failed_check)
        await _until(lambda: store.get(stuck["job_id"])["state"] == "running")
        await intake.stop_running_checks(0.5)

    go(main())
    assert store.get(quick["job_id"])["state"] == "done"
    left = store.get(stuck["job_id"])
    assert left["state"] == "waiting" and left["attempts"] == 0
    assert not intake._running_checks


def test_a_cancelled_run_keeps_the_spend_it_carries_on_the_job(store):
    """A run cancelled after it paid, before the judgement was kept, must still
    count that money, or the daily cap under-reads."""
    a = store.add("intake", subject="dh:1")

    async def main():
        started = asyncio.Event()

        async def run(job):
            started.set()
            try:
                await asyncio.Event().wait()  # never ends
            except asyncio.CancelledError as exc:
                exc.cost_usd = 0.004
                raise

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        await worker.stop(drain_s=0.1)

    go(main())
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 0
    assert job["cost_usd"] == pytest.approx(0.004)


def test_a_worker_stopped_during_its_pre_claim_calls_claims_nothing(store):
    a = store.add("intake", subject="dh:1")

    class StoppingSwitches(Switches):
        worker = None

        def enabled(self, step):
            self.worker._stopping = True  # stop lands while the switch is read
            return True

    async def run(job):
        raise AssertionError("must not run")

    switches = StoppingSwitches()
    worker = make("intake", run, store, switches)
    switches.worker = worker
    assert go(worker.tick()) == "off"
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["started_at"] is None


def test_status_says_running_while_draining(store):
    """The worker is still at work while `stop` waits for its job in hand."""
    store.add("intake", subject="dh:1")

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def run(job):
            started.set()
            await release.wait()
            return StepResult(None, "x")

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        stopping = asyncio.ensure_future(worker.stop(drain_s=2))
        await asyncio.sleep(0.05)
        during = worker.status()["running"]
        release.set()
        await stopping
        return during, worker.status()["running"]

    assert go(main()) == (True, False)


def test_a_hand_back_leaves_a_job_another_process_reclaimed(store, clock):
    """Swept as stale and claimed by another process while this one still ran
    it: this process's cancel must not flip that live run back to waiting."""
    a = store.add("intake", subject="dh:1")

    async def main():
        started = asyncio.Event()

        async def run(job):
            started.set()
            await asyncio.Event().wait()  # never ends

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        clock.advance(901)
        assert await asyncio.to_thread(store.release_stale, 900) == 1
        again = await asyncio.to_thread(store.claim, "intake")
        await worker.stop(drain_s=0.1)
        return again

    again = go(main())
    job = store.get(a["job_id"])
    assert again["job_id"] == a["job_id"]
    assert job["state"] == "running" and job["started_at"] == again["started_at"]


def _sweep_and_reclaim(store, clock, step):
    """What another process does to a job this one still runs: sweep it as stale
    and claim it. Returns the new holder's row."""
    clock.advance(901)
    assert store.release_stale(900) == 1
    again = store.claim(step)
    assert again is not None
    return again


def test_a_fenced_out_hand_back_keeps_its_cost_and_names_the_job_in_a_warning(
        store, clock, caplog):
    """A cancelled run whose job another process now holds leaves that run alone,
    but the money it spent is spent: it goes on the row, and the log says so."""
    import logging

    a = store.add("intake", subject="dh:1")

    async def main():
        started = asyncio.Event()

        async def run(job):
            started.set()
            try:
                await asyncio.Event().wait()  # never ends
            except asyncio.CancelledError as exc:
                exc.cost_usd = 0.01
                raise

        worker = make("intake", run, store)
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        again = await asyncio.to_thread(_sweep_and_reclaim, store, clock, "intake")
        await worker.stop(drain_s=0.1)
        return again

    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        again = go(main())
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]
    assert job["cost_usd"] == pytest.approx(0.01)
    warned = [r.getMessage() for r in caplog.records
              if r.levelno == logging.WARNING and f"job {a['job_id']} " in r.getMessage()
              and "intake" in r.getMessage()]
    assert warned, [r.getMessage() for r in caplog.records]


def test_a_hand_back_for_a_claim_that_is_gone_warns_with_the_step_and_job(store, clock, caplog):
    import logging

    a = store.add("verdict", subject="dh:1")
    old = store.claim("verdict")["started_at"]
    clock.advance(901)
    store.release_stale(900)
    again = store.claim("verdict")
    worker = make("verdict", None, store)
    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        go(worker._hand_back(a["job_id"], 0.01, started_at=old))
    assert store.get(a["job_id"])["cost_usd"] == pytest.approx(0.01)
    assert store.get(a["job_id"])["started_at"] == again["started_at"]
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(f"verdict job {a['job_id']} " in m for m in messages), messages


def test_a_finish_fenced_out_is_logged_and_the_worker_moves_on(store, clock, caplog):
    """The run finished, but the job was swept and claimed by another process
    meanwhile: its row is that process's. The worker keeps what its run cost and
    does not write its answer over the new holder's job."""
    import logging

    a = store.add("verdict", subject="dh:1")
    holder = {}

    async def run(job):
        holder["row"] = _sweep_and_reclaim(store, clock, "verdict")
        return StepResult(None, "cleared", cost_usd=0.01)

    worker = make("verdict", run, store)
    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        assert go(worker.tick()) == "done"
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == holder["row"]["started_at"]
    assert job["outcome"] == "" and job["cost_usd"] == pytest.approx(0.01)
    assert any(f"verdict job {a['job_id']} " in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)
    assert worker.status()["last_error"] == ""


@pytest.mark.parametrize("error", [
    StepFailure("judge down"),
    RateLimited("slow down", wait_s=120),
    RuntimeError("bug"),
])
def test_a_fail_fenced_out_leaves_the_new_holders_row_and_keeps_the_cost(
        store, clock, caplog, error):
    import logging

    a = store.add("verdict", subject="dh:1")
    holder = {}

    async def run(job):
        holder["row"] = _sweep_and_reclaim(store, clock, "verdict")
        error.cost_usd = 0.01
        raise error

    worker = make("verdict", run, store)
    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        assert go(worker.tick()) == "retry"
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == holder["row"]["started_at"]
    assert job["attempts"] == holder["row"]["attempts"] and job["not_before"] is None
    assert job["cost_usd"] == pytest.approx(0.01)
    assert any(f"verdict job {a['job_id']} " in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_the_worker_passes_the_claim_to_finish_and_fail(store, clock, monkeypatch):
    """Every write the worker makes about a job names the claim it holds."""
    seen = []
    real_finish, real_fail = store.finish, store.fail

    def finish(job_id, **kwargs):
        seen.append(("finish", kwargs.get("started_at")))
        return real_finish(job_id, **kwargs)

    def fail(job_id, error, **kwargs):
        seen.append(("fail", kwargs.get("started_at")))
        return real_fail(job_id, error, **kwargs)

    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "fail", fail)
    store.add("verdict", subject="dh:1")
    store.add("verdict", subject="dh:2")
    outcomes = [StepFailure("x"), StepResult(None, "x")]

    async def run(job):
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    worker = make("verdict", run, store)
    first = go(worker.tick())
    second = go(worker.tick())
    assert (first, second) == ("retry", "done")
    stamps = {job["subject"]: job["started_at"] for job in store.jobs("verdict")}
    assert [kind for kind, _ in seen] == ["fail", "finish"]
    assert all(stamp == stamps["dh:1"] or stamp == stamps["dh:2"] for _, stamp in seen)
    assert all(stamp for _, stamp in seen)


def test_a_job_finished_without_running_because_its_next_job_exists_is_fenced_too(
        store, clock, caplog, monkeypatch):
    import logging

    a = store.add("intake", subject="dh:3")
    store.claim("intake")
    clock.advance(901)
    store.release_stale(900)
    clock.advance(1)
    store.add("verdict", subject="dh:3")
    holder = {}
    real_next_exists = store.next_exists

    def next_exists(*args, **kwargs):
        found = real_next_exists(*args, **kwargs)
        # another process takes the job between the check and the finish
        clock.advance(901)
        store.release_stale(900)
        holder["row"] = store.claim("intake")
        return found

    monkeypatch.setattr(store, "next_exists", next_exists)

    async def run(job):
        raise AssertionError("must not run")

    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        assert go(make("intake", run, store).tick()) == "done"
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == holder["row"]["started_at"]
    assert job["outcome"] == ""


def test_a_worker_built_without_settings_reads_the_configured_ones():
    """`settings=None` raised since the fields were read straight off the object;
    a worker built on its own (a script, a test) resolves the process's settings."""
    from app.config import get_settings

    async def run(job):
        return StepResult(None, "x")

    worker = QueueWorker("intake", run, store=object(), switches=Switches())
    configured = get_settings()
    assert worker._idle_s == float(configured.queue_idle_sleep_s)
    assert worker._stale_after_s == int(configured.queue_stale_after_s)


def test_a_worker_built_without_settings_still_ticks(store):
    store.add("intake", subject="dh:1")

    async def run(job):
        return StepResult(None, "x")

    worker = QueueWorker("intake", run, store=store, switches=Switches(),
                         boundary=lambda: "2000-01-01 00:00:00")
    assert go(worker.tick()) == "done"


# --- lanes ----------------------------------------------------------------------


def _add_apart(store, step, count, start=1):
    """Jobs of different IHBs and employees, so the claim holds none back."""
    return [store.add(step, subject=f"dh:{n}", dealer_id=f"D{n}", post_user=f"U{n}")
            for n in range(start, start + count)]


def test_a_step_starts_its_lanes(store):
    """Two intake lanes run two photos at once, and each lane one at a time."""
    _add_apart(store, "intake", 6)
    in_flight, most, per_lane, lanes_seen = set(), [0], {}, set()
    first_two = set()
    pair = asyncio.Event()

    async def run(job):
        lane = asyncio.current_task().get_name()
        lanes_seen.add(lane)
        assert lane not in per_lane or per_lane[lane] == 0, "a lane ran two photos at once"
        per_lane[lane] = 1
        in_flight.add(job["job_id"])
        most[0] = max(most[0], len(in_flight))
        if len(in_flight) == 2:
            pair.set()
        # The first two wait for each other: lanes that took turns would leave the
        # first waiting alone until the timeout, and `most` would stay at 1.
        if job["job_id"] in first_two or len(first_two) < 2:
            first_two.add(job["job_id"])
            try:
                await asyncio.wait_for(pair.wait(), 5)
            except asyncio.TimeoutError:
                pass
        in_flight.discard(job["job_id"])
        per_lane[lane] = 0
        return StepResult(None, "x")

    async def main():
        worker = make("intake", run, store, lanes=2)
        worker.start()
        try:
            await _until(lambda: store.summary("intake")["waiting"] == 0
                         and store.summary("intake")["running"] == 0)
        finally:
            await worker.stop()
        return worker

    worker = go(main())
    assert most[0] == 2
    assert lanes_seen == {"queue-intake-1", "queue-intake-2"}
    assert len(store.jobs("intake", "done")) == 6
    assert [row["lane"] for row in worker.status()["lanes"]] == [1, 2]


def test_lanes_never_run_two_photos_of_one_ihb(store):
    """Three lanes, three waiting photos of one IHB: they go one after another."""
    for n in range(3):
        store.add("verdict", subject=f"dh:{n}", dealer_id="D1", post_user=f"U{n}")
    in_flight, most = set(), [0]

    async def run(job):
        in_flight.add(job["job_id"])
        most[0] = max(most[0], len(in_flight))
        # Long enough for the two idle lanes to try a claim while this one runs.
        await asyncio.sleep(0.3)
        in_flight.discard(job["job_id"])
        return StepResult(None, "x")

    async def main():
        worker = make("verdict", run, store, lanes=3)
        worker.start()
        try:
            await _until(lambda: len(store.jobs("verdict", "done")) == 3)
        finally:
            await worker.stop()

    go(main())
    assert most[0] == 1


def test_stop_hands_back_every_lane_within_the_drain(store):
    """A deploy with three verdict lanes busy: one drain for all three, not three."""
    jobs = _add_apart(store, "verdict", 3)

    async def main():
        started = set()

        async def run(job):
            started.add(job["job_id"])
            try:
                await asyncio.Event().wait()  # never ends
            except asyncio.CancelledError as exc:
                exc.cost_usd = 0.001
                raise

        worker = make("verdict", run, store, lanes=3)
        worker.start()
        await _until(lambda: len(started) == 3)
        loop = asyncio.get_running_loop()
        began = loop.time()
        await worker.stop(drain_s=0.5)
        return loop.time() - began, worker

    took, worker = go(main())
    assert took < 1.0, f"the lanes drained one after another ({took:.2f} s)"
    for job in jobs:
        row = store.get(job["job_id"])
        assert (row["state"], row["attempts"]) == ("waiting", 0)
        assert "shutdown" in row["last_error"]
        assert row["cost_usd"] == pytest.approx(0.001)
    assert worker.status()["running"] is False
    assert all(row["current"] is None for row in worker.status()["lanes"])


def test_stop_cancels_sleeping_lanes_at_once_and_drains_the_busy_one(store):
    """One lane holds a job, two sleep: the sleepers end now, the job finishes."""
    a = _add_apart(store, "verdict", 1)[0]

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def run(job):
            started.set()
            await release.wait()
            return StepResult(None, "x")

        worker = make("verdict", run, store, lanes=3)
        worker.paused_sleep_s = worker._idle_s = 30.0
        worker.start()
        await asyncio.wait_for(started.wait(), 5)
        await _until(lambda: sum(lane.napping for lane in worker._lanes) == 2)
        asyncio.get_running_loop().call_later(0.1, release.set)
        await worker.stop(drain_s=5)

    go(main())
    assert store.get(a["job_id"])["state"] == "done"


def test_the_switch_and_cap_stop_every_lane(store):
    _add_apart(store, "verdict", 3)
    calls = []

    async def run(job):
        calls.append(job)
        return StepResult(None, "x")

    async def ticks_of(switches):
        worker = make("verdict", run, store, switches, lanes=3)
        worker.start()
        try:
            await _until(lambda: all(lane.ticks >= 1 for lane in worker._lanes))
        finally:
            await worker.stop()
        return [row["last_tick"] for row in worker.status()["lanes"]]

    assert go(ticks_of(Switches(on=False))) == ["off", "off", "off"]
    spent = store.add("verdict", subject="dh:99")
    store.claim_job(spent["job_id"])
    store.finish(spent["job_id"], cost_usd=100 / 88.0)
    assert go(ticks_of(Switches(cap=100.0))) == ["capped", "capped", "capped"]
    assert calls == [] and store.summary("verdict")["waiting"] == 3


def test_lanes_below_one_mean_one(store):
    async def run(job):
        return StepResult(None, "x")

    for asked in (0, -2):
        worker = make("intake", run, store, lanes=asked)
        assert worker.lanes == 1
        assert [row["lane"] for row in worker.status()["lanes"]] == [1]


def test_start_workers_reads_the_lanes_of_each_step(monkeypatch):
    from app.core import queue_worker

    class Lanes(Settings):
        queue_lanes_intake = 2
        queue_lanes_verdict = 3
        queue_lanes_stage = 0

    started = []
    monkeypatch.setattr("app.core.queue_lease.get_queue_lease", lambda: Lease(True))
    monkeypatch.setattr(queue_worker, "_workers", {})
    monkeypatch.setattr(queue_worker, "_warmer", None)
    monkeypatch.setattr(QueueWorker, "start", lambda self: started.append(self))

    async def no_warmer(*_args, **_kwargs):
        return None

    monkeypatch.setattr(queue_worker, "keep_switches_warm", no_warmer)

    async def boot():
        queue_worker.start_workers(Lanes())

    go(boot())
    assert {worker.step: worker.lanes for worker in started} == {
        "intake": 2, "verdict": 3, "stage": 1}


def test_the_settings_carry_the_lanes_and_a_pool_for_them():
    from app.config import Settings as AppSettings

    fields = AppSettings.model_fields
    assert (fields["queue_lanes_intake"].default, fields["queue_lanes_verdict"].default,
            fields["queue_lanes_stage"].default) == (2, 3, 1)
    assert fields["record_db_pool_size"].default == 10


def test_the_lanes_are_read_from_config_manager():
    from app.core.config_manager import CONFIG_KEYS

    assert CONFIG_KEYS["QUEUE_LANES_INTAKE"] == "queueLanesIntake"
    assert CONFIG_KEYS["QUEUE_LANES_VERDICT"] == "queueLanesVerdict"
    assert CONFIG_KEYS["QUEUE_LANES_STAGE"] == "queueLanesStage"


def test_the_stale_sweep_runs_once_a_minute_for_the_step_not_once_per_lane(store):
    sweeps = []
    real = store.release_stale

    def counted(older_than_s=900):
        sweeps.append(older_than_s)
        return real(older_than_s)

    store.release_stale = counted

    async def run(job):
        return StepResult(None, "x")

    async def main():
        worker = make("verdict", run, store, lanes=3)
        worker.start()
        try:
            await _until(lambda: all(lane.ticks >= 3 for lane in worker._lanes))
        finally:
            await worker.stop()

    go(main())
    assert sweeps == [900]


def test_each_lane_keeps_its_own_error_and_job(store, clock):
    """One lane's success must not clear another lane's error."""
    store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
    store.add("verdict", subject="dh:2", dealer_id="D2", post_user="U2")

    async def run(job):
        if job["subject"] == "dh:1":
            raise StepFailure("judge down")
        return StepResult(None, "cleared")

    worker = make("verdict", run, store, lanes=2)
    assert go(worker.tick(1)) == "retry"
    assert go(worker.tick(2)) == "done"
    rows = {row["lane"]: row for row in worker.status()["lanes"]}
    assert rows[1]["last_error"] == "judge down" and rows[2]["last_error"] == ""
    assert (rows[1]["last_tick"], rows[2]["last_tick"]) == ("retry", "done")
    assert worker.status()["last_error"] == "judge down"
    assert worker.status()["ticks"] == 2


def test_status_shows_the_job_each_lane_holds(store):
    _add_apart(store, "verdict", 2)

    async def main():
        both = asyncio.Event()
        held = []

        async def run(job):
            held.append(job["subject"])
            if len(held) == 2:
                both.set()
            await both.wait()
            seen.append(worker.status())
            return StepResult(None, "x")

        seen = []
        worker = make("verdict", run, store, lanes=2)
        worker.start()
        try:
            await _until(lambda: len(seen) == 2)
        finally:
            await worker.stop()
        return seen[0], worker.status()

    during, after = go(main())
    assert during["last_tick"] == "running"
    assert sorted(row["current"]["subject"] for row in during["lanes"]) == ["dh:1", "dh:2"]
    assert during["current"]["subject"] in ("dh:1", "dh:2")
    assert all(row["current"] is None for row in after["lanes"])


def test_the_queues_screen_lists_each_lane(client, store, monkeypatch):
    workers = {"verdict": {
        "running": True, "last_tick": "running", "last_tick_at": "2026-11-03 10:00:00",
        "last_error": "", "lanes": [
            {"lane": 1, "running": True, "last_tick": "running",
             "last_tick_at": "2026-11-03 10:00:00", "last_error": "",
             "current": {"job_id": 7, "subject": "dh:7", "started": "2026-11-03 10:00:00"}},
            {"lane": 2, "running": True, "last_tick": "idle",
             "last_tick_at": "2026-11-03 10:00:01", "last_error": "", "current": None},
        ]}}

    class Peek:
        def peek(self, step):
            return {"enabled": True, "source": "config-manager", "cap_inr": None}

    monkeypatch.setattr("app.api.v1.endpoints.queues.get_job_store", lambda: store)
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_queue_switches", lambda: Peek())
    monkeypatch.setattr("app.api.v1.endpoints.queues.worker_status", lambda: workers)

    queues = client.get("/api/v1/queues").json()["queues"]
    verdict = queues["verdict"]
    assert verdict["worker"]["last_tick"] == "running"  # the old fields stay
    assert verdict["lanes"] == workers["verdict"]["lanes"]
    assert queues["intake"]["lanes"] == []  # no worker in this process


def test_a_run_whose_claim_was_swept_does_not_queue_the_next_step_again(store, clock):
    """Run A ran past 900 s and was swept; B claimed it, finished, and its verdict
    job ran. A then came back with success: queuing verdict again would pay twice."""
    a = store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")

    async def run(job):
        again = _sweep_and_reclaim(store, clock, "intake")
        store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
        store.finish(again["job_id"], started_at=again["started_at"])
        ran = store.claim("verdict")
        store.finish(ran["job_id"], started_at=ran["started_at"])
        return StepResult("verdict", "kept", image_id="img", cost_usd=0.002)

    assert go(make("intake", run, store).tick()) == "done"
    assert len(store.jobs("verdict")) == 1
    job = store.get(a["job_id"])
    assert job["state"] == "done" and job["cost_usd"] == pytest.approx(0.002)


def test_a_run_still_holding_its_claim_queues_the_next_step(store):
    store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")

    async def run(job):
        return StepResult("verdict", "kept", image_id="img")

    assert go(make("intake", run, store).tick()) == "done"
    queued = store.pending_for("verdict", "dh:1")
    assert queued is not None and queued["dealer_id"] == "D1"


# --- threads and pools for the lanes ----------------------------------------------


def test_the_app_sizes_the_default_thread_pool_for_the_lanes():
    """Python's own default is min(32, cpus + 4): five threads on the 1-vCPU task,
    shared by six lanes and every screen's `to_thread`."""
    from types import SimpleNamespace

    from app.config import Settings as AppSettings
    from app.core import background

    assert AppSettings.model_fields["worker_threads"].default == 32

    async def main():
        installed = background.use_worker_threads(SimpleNamespace(worker_threads=7))
        loop = asyncio.get_running_loop()
        await asyncio.to_thread(lambda: None)  # still works through it
        return installed, loop._default_executor

    installed, executor = go(main())
    assert executor is installed and installed._max_workers == 7
    for asked in (0, -1):
        async def tiny(asked=asked):
            return background.use_worker_threads(SimpleNamespace(worker_threads=asked))
        assert go(tiny())._max_workers == 1


def test_the_lifespan_installs_the_sized_thread_pool(monkeypatch, service):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.core import background
    from app.main import create_app

    seen = []
    real = background.use_worker_threads

    def recorded(settings):
        seen.append(real(settings))
        return seen[-1]

    monkeypatch.setattr(background, "use_worker_threads", recorded)
    with TestClient(create_app()):
        pass
    assert len(seen) == 1
    assert seen[0]._max_workers == get_settings().worker_threads


def test_a_lane_number_out_of_range_is_refused(store):
    async def run(job):
        return StepResult(None, "x")

    worker = make("verdict", run, store, lanes=3)
    for wrong in (0, 4, -1):
        with pytest.raises(ValueError):
            go(worker.tick(wrong))


def test_a_skipped_add_says_once_that_the_claim_was_lost(store, clock, caplog):
    import logging

    a = store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")

    async def run(job):
        _sweep_and_reclaim(store, clock, "intake")
        return StepResult("verdict", "kept", image_id="img")

    with caplog.at_level(logging.WARNING, logger="app.core.queue_worker"):
        assert go(make("intake", run, store).tick()) == "done"
    lost = [r.getMessage() for r in caplog.records
            if f"intake job {a['job_id']} was no longer this run's" in r.getMessage()]
    assert len(lost) == 1, lost
    assert store.pending_for("verdict", "dh:1") is None

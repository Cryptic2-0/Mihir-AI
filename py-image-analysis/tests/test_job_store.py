"""The pipeline_jobs store: arrival order, retries, one pending job per visit."""
from datetime import datetime, timedelta

import pytest

from app.core.job_store import JobStore, MAX_ATTEMPTS, RETRY_WAITS_S, visit_subject


class Clock:
    """A movable local clock, so a test never sleeps."""

    def __init__(self):
        self.now = datetime(2026, 10, 15, 12, 0, 0)

    def __call__(self):
        return self.now.strftime("%Y-%m-%d %H:%M:%S")

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(record_tables, clock):
    return JobStore(db=record_tables, clock=clock)


def test_visit_subject_is_the_visit_not_the_photo():
    assert visit_subject(42, "http://x/a.jpg") == "dh:42"
    assert visit_subject(None, "http://x/a.jpg") == "url:http://x/a.jpg"


def test_claim_takes_the_oldest_ready_job(store):
    a = store.add("verdict", subject="dh:1")
    store.add("verdict", subject="dh:2")
    claimed = store.claim("verdict")
    assert claimed["job_id"] == a["job_id"]
    assert claimed["state"] == "running" and claimed["started_at"]


def test_claim_only_takes_its_own_step(store):
    store.add("intake", subject="dh:1")
    assert store.claim("verdict") is None
    assert store.claim("intake") is not None


def test_a_job_waiting_for_its_retry_is_skipped_but_keeps_its_place(store, clock):
    a = store.add("verdict", subject="dh:1")
    b = store.add("verdict", subject="dh:2")
    store.claim("verdict")
    assert store.fail(a["job_id"], "timeout") == "waiting"
    assert store.claim("verdict")["job_id"] == b["job_id"]  # a not ready yet
    c = store.add("verdict", subject="dh:3")
    # once a's not_before has passed it is claimed before anything newer
    clock.advance(RETRY_WAITS_S[0])
    claimed = store.claim("verdict")
    assert claimed["job_id"] == a["job_id"] != c["job_id"]
    assert claimed["attempts"] == 1


def test_adding_a_pending_subject_twice_is_a_no_op(store):
    first = store.add("verdict", subject="dh:1", dealer_id="9")
    second = store.add("verdict", subject="dh:1", dealer_id="other")
    assert second == first
    assert store.summary("verdict")["waiting"] == 1
    store.claim("verdict")  # running still counts as pending
    assert store.add("verdict", subject="dh:1")["job_id"] == first["job_id"]
    assert store.summary("verdict")["waiting"] == 0


def test_the_same_subject_may_wait_in_two_steps(store):
    a = store.add("intake", subject="dh:1")
    b = store.add("verdict", subject="dh:1")
    assert a["job_id"] != b["job_id"]


def test_a_finished_subject_can_be_added_again(store):
    a = store.add("stage", subject="dh:1")
    store.claim("stage")
    assert store.finish(a["job_id"], cost_usd=0.01)
    b = store.add("stage", subject="dh:1")
    assert b["job_id"] != a["job_id"]


def test_two_visits_of_one_file_are_both_queued(store):
    store.add("verdict", subject="dh:1", image_id="img-x")
    store.add("verdict", subject="dh:2", image_id="img-x")
    assert store.summary("verdict")["waiting"] == 2


def test_meta_and_fields_round_trip(store):
    job = store.add(
        "intake", subject="dh:7", image_id="i", dh_id=7, source_url="http://u",
        dealer_id="d", post_user="p", meta={"visit_date": "2026-10-01", "n": 2},
    )
    assert job["meta"] == {"visit_date": "2026-10-01", "n": 2}
    assert (job["dh_id"], job["dealer_id"], job["post_user"]) == (7, "d", "p")
    assert store.get(job["job_id"]) == job
    assert store.pending_for("intake", "dh:7") == job
    assert store.pending_for("verdict", "dh:7") is None


def test_stale_running_job_returns_and_counts_an_attempt(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    assert store.release_stale(900) == 0
    clock.advance(901)
    assert store.release_stale(900) == 1
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 1
    assert store.claim("verdict")["job_id"] == a["job_id"]


def test_release_hands_a_running_job_back_without_an_attempt(store):
    job = store.add("intake", subject="s1"); claimed = store.claim("intake")
    assert store.release(job["job_id"]) is True
    got = store.get(job["job_id"])
    assert got["state"] == "waiting" and got["attempts"] == 0
    assert got["started_at"] == claimed["started_at"]
    assert got["not_before"] is None and "shutdown" in got["last_error"]
    assert store.claim("intake")["job_id"] == job["job_id"]


def test_release_leaves_a_job_that_is_not_running(store):
    job = store.add("intake", subject="s2")
    assert store.release(job["job_id"]) is False


def test_release_keeps_the_attempts_and_cost_already_counted(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    store.fail(a["job_id"], "timeout", cost_usd=0.5)
    clock.advance(RETRY_WAITS_S[0])
    store.claim("verdict")
    assert store.release(a["job_id"], reason="handed back at shutdown") is True
    got = store.get(a["job_id"])
    assert got["state"] == "waiting" and got["attempts"] == 1
    assert got["cost_usd"] == pytest.approx(0.5)


def test_a_handed_back_jobs_cost_still_counts_toward_the_days_spend(store, clock):
    """Clearing `started_at` dropped the job's spend out of the cap's total until
    it was claimed again, so a capped queue could overspend."""
    boundary = clock()
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    store.fail(a["job_id"], "rate limited", count_attempt=False, wait_s=0, cost_usd=0.01)
    store.claim("verdict")
    assert store.release(a["job_id"]) is True
    assert store.spent_since("verdict", boundary) == pytest.approx(0.01)


def test_remember_keeps_a_paid_answer_on_a_running_job_and_counts_its_cost(store):
    job = store.add("verdict", subject="dh:1", meta={"visit_date": "2026-10-01"})
    store.claim("verdict")
    kept = {"image_id": "i", "fraud": "fraud", "cost_usd": 0.003}
    assert store.remember(job["job_id"], "fraud_check", kept, cost_usd=0.003) is True
    got = store.get(job["job_id"])
    assert got["meta"] == {"visit_date": "2026-10-01", "fraud_check": kept}
    assert got["cost_usd"] == pytest.approx(0.003)
    # The same key again replaces the value; the money adds up.
    assert store.remember(job["job_id"], "fraud_check", {"image_id": "i"}, cost_usd=0.001)
    got = store.get(job["job_id"])
    assert got["meta"]["fraud_check"] == {"image_id": "i"}
    assert got["meta"]["visit_date"] == "2026-10-01"
    assert got["cost_usd"] == pytest.approx(0.004)


def test_remember_leaves_a_job_that_is_not_running(store):
    job = store.add("verdict", subject="dh:1", meta={"visit_date": "2026-10-01"})
    assert store.remember(job["job_id"], "fraud_check", {"image_id": "i"}, cost_usd=0.003) is False
    got = store.get(job["job_id"])
    assert got["meta"] == {"visit_date": "2026-10-01"} and got["cost_usd"] == 0.0


def test_a_stale_job_on_its_last_attempt_is_failed(store, clock):
    a = store.add("verdict", subject="dh:1")
    for _ in range(MAX_ATTEMPTS):
        store.claim("verdict")
        clock.advance(901)
        store.release_stale(900)
    assert store.get(a["job_id"])["state"] == "failed"


def test_third_failure_marks_the_job_failed(store, clock):
    a = store.add("verdict", subject="dh:1")
    states = []
    for attempt in range(MAX_ATTEMPTS):
        store.claim("verdict")
        states.append(store.fail(a["job_id"], f"boom {attempt}"))
        clock.advance(RETRY_WAITS_S[-1])
    assert states == ["waiting", "waiting", "failed"]
    job = store.get(a["job_id"])
    assert job["state"] == "failed" and job["attempts"] == 3 and "boom 2" in job["last_error"]
    assert store.summary("verdict")["failed"] == 1


def test_retry_waits_grow(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    store.fail(a["job_id"], "x")
    clock.advance(RETRY_WAITS_S[0] - 1)
    assert store.claim("verdict") is None
    clock.advance(1)
    store.claim("verdict")
    store.fail(a["job_id"], "x")
    clock.advance(RETRY_WAITS_S[1] - 1)
    assert store.claim("verdict") is None
    clock.advance(1)
    assert store.claim("verdict") is not None


def test_two_retries_after_one_and_five_minutes_and_the_third_failure_is_final(store, clock):
    """A 900 s wait was listed and never reached: the third failure is final, so only
    two waits are ever used."""
    assert (RETRY_WAITS_S, MAX_ATTEMPTS) == ((60, 300), 3)
    a = store.add("verdict", subject="dh:1")
    waits = []
    for attempt in range(MAX_ATTEMPTS):
        store.claim("verdict")
        before = datetime.strptime(clock(), "%Y-%m-%d %H:%M:%S")
        state = store.fail(a["job_id"], f"boom {attempt}")
        job = store.get(a["job_id"])
        if state == "waiting":
            waits.append((datetime.strptime(job["not_before"], "%Y-%m-%d %H:%M:%S")
                          - before).total_seconds())
            clock.advance(waits[-1])
    assert waits == [60, 300]
    assert store.get(a["job_id"])["state"] == "failed"


def test_a_rate_limit_uses_no_attempt(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    assert store.fail(a["job_id"], "429", count_attempt=False, wait_s=60) == "waiting"
    job = store.get(a["job_id"])
    assert job["attempts"] == 0 and job["state"] == "waiting"
    assert store.claim("verdict") is None
    clock.advance(60)
    assert store.claim("verdict")["job_id"] == a["job_id"]


def test_requeue_keeps_the_place_and_resets_attempts(store, clock):
    a = store.add("verdict", subject="dh:1")
    for _ in range(MAX_ATTEMPTS):
        store.claim("verdict")
        store.fail(a["job_id"], "x")
        clock.advance(RETRY_WAITS_S[-1])
    assert store.get(a["job_id"])["state"] == "failed"
    b = store.add("verdict", subject="dh:2")
    assert store.requeue(a["job_id"]) is True
    job = store.get(a["job_id"])
    assert (job["state"], job["attempts"], job["not_before"]) == ("waiting", 0, None)
    assert store.claim("verdict")["job_id"] == a["job_id"] < b["job_id"]
    assert store.requeue(b["job_id"]) is False  # only a failed job


def test_requeue_declines_a_visit_queued_again_and_raises_on_a_real_failure(store, clock):
    from app.core.record_db import RecordDatabaseError

    a = store.add("verdict", subject="dh:1")
    for _ in range(MAX_ATTEMPTS):
        store.claim("verdict")
        store.fail(a["job_id"], "boom")
        clock.advance(RETRY_WAITS_S[-1])
    store.add("verdict", subject="dh:1")  # the same visit, queued again
    assert store.requeue(a["job_id"]) is False  # one pending job per visit
    assert store.get(a["job_id"])["state"] == "failed"

    class Down:
        def select(self, *args):
            raise RecordDatabaseError("Statement failed: connection refused")

        def execute(self, *args):
            raise RecordDatabaseError("Statement failed: connection refused")

    with pytest.raises(RecordDatabaseError):
        JobStore(db=Down()).requeue(a["job_id"])


def _failed(store, step, subject):
    job = store.add(step, subject=subject)
    for _ in range(MAX_ATTEMPTS):
        store.claim(step)
        store.fail(job["job_id"], "boom", wait_s=0)
    assert store.get(job["job_id"])["state"] == "failed"
    return job


def test_requeue_failed_puts_back_every_failed_job_of_one_step(store):
    a = _failed(store, "verdict", "dh:1")
    b = _failed(store, "verdict", "dh:2")
    other = _failed(store, "intake", "dh:3")
    done = store.add("verdict", subject="dh:4")
    store.claim("verdict")
    store.finish(done["job_id"])

    assert store.requeue_failed("verdict") == {"requeued": 2, "still_failed": 0}
    for job in (a, b):
        got = store.get(job["job_id"])
        assert (got["state"], got["attempts"], got["not_before"]) == ("waiting", 0, None)
    assert store.get(other["job_id"])["state"] == "failed"
    assert store.get(done["job_id"])["state"] == "done"
    # In their old places, oldest first.
    assert store.claim("verdict")["job_id"] == a["job_id"]
    assert store.requeue_failed("verdict") == {"requeued": 0, "still_failed": 0}


def test_requeue_failed_leaves_visits_already_pending_and_takes_one_per_visit(store):
    pending = _failed(store, "verdict", "dh:1")
    older = _failed(store, "verdict", "dh:2")
    newer = _failed(store, "verdict", "dh:2")  # failed twice, as two jobs
    store.add("verdict", subject="dh:1")  # the same visit, queued again

    assert store.requeue_failed("verdict") == {"requeued": 1, "still_failed": 2}
    assert store.get(pending["job_id"])["state"] == "failed"
    assert store.get(newer["job_id"])["state"] == "waiting"
    assert store.get(older["job_id"])["state"] == "failed"


def test_requeue_failed_goes_one_by_one_when_a_visit_is_queued_meanwhile(store, record_tables, clock):
    from app.core.record_db import RecordDatabaseError

    a = _failed(store, "verdict", "dh:1")
    b = _failed(store, "verdict", "dh:2")

    class Racing:
        """The bulk update meets dh:1 queued again just before it."""

        def __getattr__(self, name):
            return getattr(record_tables, name)

        def execute(self, sql, params=()):
            if "job_id IN (SELECT DISTINCT ON" in sql:
                store.add("verdict", subject="dh:1")
                cause = Exception("duplicate key")
                cause.sqlstate = "23505"
                raise RecordDatabaseError("duplicate key") from cause
            return record_tables.execute(sql, params)

    racing = JobStore(db=Racing(), clock=clock)
    assert racing.requeue_failed("verdict") == {"requeued": 1, "still_failed": 1}
    assert store.get(a["job_id"])["state"] == "failed"
    assert store.get(b["job_id"])["state"] == "waiting"


def test_done_jobs_older_than_30_days_are_purged(store, clock):
    old = store.add("stage", subject="dh:1")
    store.claim("stage")
    store.finish(old["job_id"])
    clock.advance(31 * 86400)
    fresh = store.add("stage", subject="dh:2")
    store.claim("stage")
    store.finish(fresh["job_id"])
    waiting = store.add("stage", subject="dh:3")
    assert store.purge_done(30) == 1
    assert store.get(old["job_id"]) is None
    assert store.get(fresh["job_id"]) is not None
    assert store.get(waiting["job_id"]) is not None


def test_cost_is_added_on_finish_and_on_failure(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    store.fail(a["job_id"], "x", cost_usd=0.002)
    clock.advance(RETRY_WAITS_S[0])
    store.claim("verdict")
    store.finish(a["job_id"], cost_usd=0.003)
    assert store.get(a["job_id"])["cost_usd"] == pytest.approx(0.005)


def test_finish_and_fail_only_touch_a_running_job(store, clock):
    a = store.add("verdict", subject="dh:1")
    # waiting, never claimed
    assert store.finish(a["job_id"], cost_usd=0.5) is False
    assert store.fail(a["job_id"], "late") == "waiting"
    job = store.get(a["job_id"])
    assert (job["state"], job["attempts"], job["cost_usd"]) == ("waiting", 0, 0.0)
    # released as stale, claimed again by another worker: a late first worker changes nothing
    store.claim("verdict")
    clock.advance(901)
    store.release_stale(900)
    again = store.claim("verdict")
    assert again["job_id"] == a["job_id"]
    attempts = store.get(a["job_id"])["attempts"]
    # the late worker's finish lands on the re-claimed running row (same id): the guard is state, so
    # settle it once, and a second late call finds it done and changes nothing
    assert store.finish(a["job_id"]) is True
    assert store.finish(a["job_id"], cost_usd=1.0) is False
    assert store.fail(a["job_id"], "late") == "done"
    job = store.get(a["job_id"])
    assert (job["state"], job["attempts"], job["cost_usd"]) == ("done", attempts, 0.0)


def test_next_exists_sees_a_job_in_any_state_queued_since(store, clock):
    first = store.add("verdict", subject="dh:1")
    assert store.next_exists("verdict", "dh:1", first["queued_at"]) is True
    assert store.next_exists("stage", "dh:1", first["queued_at"]) is False
    assert store.next_exists("verdict", "dh:2", first["queued_at"]) is False
    clock.advance(10)
    assert store.next_exists("verdict", "dh:1", clock()) is False  # queued before `since`
    store.claim("verdict")
    store.finish(first["job_id"])
    assert store.next_exists("verdict", "dh:1", first["queued_at"]) is True  # done still counts


def test_spent_since_counts_a_steps_jobs_started_at_or_after(store, clock):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    store.finish(a["job_id"], cost_usd=0.01)
    since = clock()
    clock.advance(10)
    b = store.add("verdict", subject="dh:2")
    store.claim("verdict")
    store.finish(b["job_id"], cost_usd=0.02)
    other = store.add("intake", subject="dh:3")
    store.claim("intake")
    store.finish(other["job_id"], cost_usd=5.0)
    assert store.spent_since("verdict", since) == pytest.approx(0.03)
    assert store.spent_since("verdict", "2026-10-15 12:00:05") == pytest.approx(0.02)
    assert store.spent_since("stage", since) == 0.0


def test_summary_ahead_and_jobs(store, clock):
    assert store.summary("verdict") == {
        "waiting": 0, "running": 0, "failed": 0, "oldest_queued_at": None, "current": None,
    }
    a = store.add("verdict", subject="dh:1")
    clock.advance(5)
    b = store.add("verdict", subject="dh:2")
    c = store.add("verdict", subject="dh:3")
    assert store.ahead("verdict", c["job_id"]) == 2
    assert store.ahead("intake", c["job_id"]) == 0
    store.claim("verdict")
    summary = store.summary("verdict")
    assert (summary["waiting"], summary["running"]) == (2, 1)
    assert summary["current"]["job_id"] == a["job_id"]
    assert summary["oldest_queued_at"] == b["queued_at"]
    assert store.ahead("verdict", c["job_id"]) == 1
    assert [j["job_id"] for j in store.jobs("verdict", state="waiting")] == [
        b["job_id"], c["job_id"],
    ]
    assert [j["job_id"] for j in store.jobs("verdict")] == [
        c["job_id"], b["job_id"], a["job_id"],
    ]
    assert len(store.jobs("verdict", limit=1, offset=1)) == 1
    assert store.jobs("verdict", state="nonsense") == []


def test_drop_waiting_takes_only_those_subjects_waiting_jobs(store):
    store.add("intake", subject="dh:1")
    store.add("verdict", subject="dh:1")
    waiting = store.add("intake", subject="dh:2")
    store.claim("intake")  # the oldest, dh:1's intake job, is running now
    store.add("intake", subject="dh:3")  # someone else's

    assert store.drop_waiting(["dh:1", "dh:2", "", "dh:9"]) == 2  # dh:1 verdict, dh:2 intake
    left = store.db.select("SELECT step, subject, state FROM pipeline_jobs ORDER BY job_id", [])
    assert [(row["step"], row["subject"], row["state"]) for row in left] == [
        ("intake", "dh:1", "running"), ("intake", "dh:3", "waiting")]
    assert store.get(waiting["job_id"]) is None
    assert store.drop_waiting([]) == 0


def test_latest_for_is_the_newest_job_in_any_state(store):
    first = store.add("intake", subject="dh:1", meta={"latitude": 1.0})
    store.claim("intake")
    store.finish(first["job_id"])
    second = store.add("intake", subject="dh:1", meta={"latitude": 2.0})
    assert store.latest_for("intake", "dh:1")["job_id"] == second["job_id"]
    assert store.latest_for("verdict", "dh:1") is None


def test_clear_empties_the_table(store):
    store.add("intake", subject="dh:1")
    store.add("stage", subject="dh:2")
    assert store.clear() == 2
    assert store.summary("intake")["waiting"] == 0


def test_visit_subject_falls_back_to_the_image_id_and_then_refuses():
    assert visit_subject(42, "http://x/a.jpg", "img-1") == "dh:42"
    assert visit_subject(None, "http://x/a.jpg", "img-1") == "url:http://x/a.jpg"
    assert visit_subject(None, "", "img-1") == "img:img-1"
    with pytest.raises(ValueError):
        visit_subject(None, "", "")


def test_a_challenge_finds_only_the_job_it_released(store):
    """Matched on the release's own meta, so the visit's other jobs are never
    taken for it; the newest match is how far the released photo has got."""
    store.add("intake", subject="dh:7", meta={"source": "crm"})
    released = store.add("verdict", subject="dh:7",
                         meta={"released_by": "challenge", "intake_id": "a" * 64})
    store.add("verdict", subject="dh:8",
              meta={"released_by": "challenge", "intake_id": "b" * 64})

    found = store.released_by_challenge("dh:7", "a" * 64)
    assert found["job_id"] == released["job_id"]
    assert store.released_by_challenge("dh:7", "b" * 64) is None
    assert store.released_by_challenge("dh:9", "a" * 64) is None


def test_emptying_a_step_takes_only_its_waiting_jobs(store):
    store.add("intake", subject="dh:2")
    failed = store.claim("intake")  # dh:2 fails for good
    for _ in range(3):
        store.fail(failed["job_id"], "boom", wait_s=0)
        store.claim("intake")
    store.add("intake", subject="dh:1")
    store.claim("intake")  # dh:1 is running
    store.add("intake", subject="dh:3")
    store.add("verdict", subject="dh:4")

    assert store.empty_step("intake") == 1  # only dh:3 was waiting
    assert store.summary("intake")["waiting"] == 0
    assert store.summary("intake")["running"] == 1
    assert store.summary("intake")["failed"] == 1
    assert store.summary("verdict")["waiting"] == 1
    assert store.empty_step("intake") == 0


def test_dropping_a_job_takes_only_a_waiting_one(store):
    first = store.add("verdict", subject="dh:1")
    second = store.add("verdict", subject="dh:2")
    store.claim("verdict")  # the oldest, so dh:1 is running now

    assert store.drop(first["job_id"]) is False, "a running job is left to finish"
    assert store.get(first["job_id"])["state"] == "running"
    assert store.drop(second["job_id"]) is True
    assert store.get(second["job_id"]) is None


# --- what a finished job says about the photo ----------------------------------


def test_finish_keeps_the_outcome_and_fills_a_missing_image_id(store):
    """Intake jobs are queued with no image id: the photo is only known once it is
    fetched, so the row stayed blank and said nothing about what happened."""
    a = store.add("intake", subject="dh:1")
    assert a["image_id"] == "" and a["outcome"] == ""
    store.claim("intake")

    assert store.finish(a["job_id"], image_id="img-1", outcome="queued_fraud") is True

    job = store.get(a["job_id"])
    assert (job["state"], job["image_id"], job["outcome"]) == ("done", "img-1", "queued_fraud")


def test_finish_never_replaces_an_image_id_the_job_already_has(store):
    a = store.add("verdict", subject="dh:2", image_id="img-2")
    store.claim("verdict")
    store.finish(a["job_id"], image_id="something-else", outcome="cleared")
    job = store.get(a["job_id"])
    assert (job["image_id"], job["outcome"]) == ("img-2", "cleared")


def test_the_jobs_listing_carries_the_outcome(store):
    a = store.add("stage", subject="dh:3", image_id="img-3")
    store.claim("stage")
    store.finish(a["job_id"], outcome="staged")
    assert store.jobs("stage")[0]["outcome"] == "staged"


def test_latest_links_gives_each_subjects_newest_link_in_any_state(store):
    store.add("intake", subject="dh:1", source_url="http://x/a.jpg")
    old = store.add("intake", subject="dh:2", source_url="http://x/b.jpg")
    store.db.execute("UPDATE pipeline_jobs SET state = 'done' WHERE job_id = %s", (old["job_id"],))
    store.add("intake", subject="dh:2", source_url="http://x/b2.jpg")
    failed = store.add("intake", subject="dh:3", source_url="http://x/c.jpg")
    store.db.execute("UPDATE pipeline_jobs SET state = 'failed' WHERE job_id = %s", (failed["job_id"],))
    store.add("verdict", subject="dh:4", source_url="http://x/d.jpg")
    assert store.latest_links("intake", ["dh:1", "dh:2", "dh:3", "dh:4", "dh:5"]) == {
        "dh:1": "http://x/a.jpg", "dh:2": "http://x/b2.jpg", "dh:3": "http://x/c.jpg"}
    assert store.latest_links("intake", []) == {}


def test_claim_job_takes_that_waiting_job_and_only_once(store):
    first = store.add("intake", subject="dh:1")
    second = store.add("intake", subject="dh:2")
    word, taken = store.claim_job(second["job_id"])
    assert word == "claimed"
    assert taken["job_id"] == second["job_id"] and taken["state"] == "running"
    assert store.claim_job(second["job_id"]) == ("taken", None)
    assert store.latest_for("intake", "dh:1")["state"] == "waiting"
    assert store.claim("intake")["job_id"] == first["job_id"]


def test_claim_job_is_held_while_the_same_dealer_runs(store):
    store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")
    store.claim("intake")
    wanted = store.add("intake", subject="dh:2", dealer_id="D1", post_user="U2")
    assert store.claim_job(wanted["job_id"]) == ("held", None)
    assert store.latest_for("intake", "dh:2")["state"] == "waiting"


def test_claim_job_is_held_while_the_same_employee_runs(store):
    store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")
    store.claim("intake")
    wanted = store.add("intake", subject="dh:2", dealer_id="D2", post_user="U1")
    assert store.claim_job(wanted["job_id"]) == ("held", None)


def test_claim_job_blank_dealer_and_employee_hold_nothing(store):
    store.add("intake", subject="dh:1")
    store.claim("intake")
    wanted = store.add("intake", subject="dh:2")
    word, job = store.claim_job(wanted["job_id"])
    assert word == "claimed" and job["state"] == "running"


def test_claim_job_ignores_another_steps_running_job(store):
    store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
    store.claim("verdict")
    wanted = store.add("intake", subject="dh:2", dealer_id="D1", post_user="U1")
    assert store.claim_job(wanted["job_id"])[0] == "claimed"


def test_claim_job_of_a_job_no_longer_waiting_is_taken(store):
    wanted = store.add("intake", subject="dh:1", dealer_id="D1")
    store.claim("intake")
    assert store.claim_job(wanted["job_id"]) == ("taken", None)


def test_claim_job_of_no_such_job_is_taken(store):
    assert store.claim_job(987654321) == ("taken", None)


def test_release_adds_the_cost_a_stopped_run_had_spent(store):
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    assert store.release(a["job_id"], cost_usd=0.002) is True
    assert store.get(a["job_id"])["cost_usd"] == pytest.approx(0.002)


def test_release_leaves_a_job_reclaimed_by_another_run(store, clock):
    """A process whose job was swept as stale and claimed again elsewhere must
    not, when it is cancelled at last, hand the new holder's live run back."""
    a = store.add("verdict", subject="dh:1")
    old = store.claim("verdict")["started_at"]
    clock.advance(901)
    assert store.release_stale(900) == 1
    again = store.claim("verdict")
    assert again["job_id"] == a["job_id"] and again["started_at"] != old
    assert store.release(a["job_id"], started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]
    # the new holder's own hand-back still goes through
    assert store.release(a["job_id"], started_at=again["started_at"]) is True
    assert store.get(a["job_id"])["state"] == "waiting"


def _reclaimed(store, clock, step="verdict"):
    """A run's claim, then the same job swept as stale and claimed by another run.

    Returns the first run's `started_at` and the row the second run holds.
    """
    old = store.claim(step)["started_at"]
    clock.advance(901)
    assert store.release_stale(900) == 1
    again = store.claim(step)
    assert again["started_at"] != old
    return old, again


def test_a_fenced_out_release_still_adds_the_cost_the_stopped_run_spent(store, clock):
    """The stopped run's money is spent whoever holds the job now: dropping it
    let a deploy under-read the daily cap."""
    a = store.add("verdict", subject="dh:1")
    old, again = _reclaimed(store, clock)
    assert store.release(a["job_id"], cost_usd=0.01, started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]
    assert job["cost_usd"] == pytest.approx(0.01)


def test_a_release_for_a_swept_job_nobody_claimed_again_keeps_its_cost_too(store, clock):
    """The sweep keeps `started_at`, so the fence alone would let this one through;
    it is the state that turns it away, and the cost must be kept all the same."""
    a = store.add("verdict", subject="dh:1")
    old = store.claim("verdict")["started_at"]
    clock.advance(901)
    assert store.release_stale(900) == 1
    assert store.release(a["job_id"], cost_usd=0.02, started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["attempts"] == 1
    assert job["cost_usd"] == pytest.approx(0.02)


def test_a_fenced_release_that_matches_adds_its_cost_once(store):
    a = store.add("verdict", subject="dh:1")
    claimed = store.claim("verdict")
    assert store.release(a["job_id"], cost_usd=0.01, started_at=claimed["started_at"]) is True
    assert store.get(a["job_id"])["cost_usd"] == pytest.approx(0.01)


def test_finish_leaves_a_job_reclaimed_by_another_run_but_keeps_its_cost(store, clock):
    a = store.add("verdict", subject="dh:1")
    old, again = _reclaimed(store, clock)
    assert store.finish(a["job_id"], cost_usd=0.02, image_id="late", outcome="cleared",
                        started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]
    assert job["image_id"] == "" and job["outcome"] == "" and job["finished_at"] is None
    assert job["cost_usd"] == pytest.approx(0.02)
    # the new holder's own finish goes through, and its money adds to the first run's
    assert store.finish(a["job_id"], cost_usd=0.03, outcome="cleared",
                        started_at=again["started_at"]) is True
    job = store.get(a["job_id"])
    assert job["state"] == "done" and job["cost_usd"] == pytest.approx(0.05)


def test_finish_on_a_swept_job_nobody_claimed_again_is_fenced_out_too(store, clock):
    a = store.add("verdict", subject="dh:1")
    old = store.claim("verdict")["started_at"]
    clock.advance(901)
    store.release_stale(900)
    assert store.finish(a["job_id"], cost_usd=0.02, started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "waiting" and job["cost_usd"] == pytest.approx(0.02)


def test_fail_leaves_a_job_reclaimed_by_another_run_but_keeps_its_cost(store, clock):
    a = store.add("verdict", subject="dh:1")
    old, again = _reclaimed(store, clock)
    before = store.get(a["job_id"])
    assert store.fail(a["job_id"], "late", cost_usd=0.02, started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]
    assert job["attempts"] == before["attempts"] and job["last_error"] == before["last_error"]
    assert job["not_before"] is None
    assert job["cost_usd"] == pytest.approx(0.02)
    # the new holder's own failure goes through
    assert store.fail(a["job_id"], "real", started_at=again["started_at"]) == "waiting"
    job = store.get(a["job_id"])
    assert job["attempts"] == before["attempts"] + 1 and job["last_error"] == "real"


def test_the_last_failure_of_a_fenced_out_run_is_not_final(store, clock):
    """Two sweeps already counted, a third failure by a run that no longer holds
    the job must not fail it for good."""
    a = store.add("verdict", subject="dh:1")
    store.claim("verdict")
    clock.advance(901)
    store.release_stale(900)
    old, again = _reclaimed(store, clock)
    assert store.get(a["job_id"])["attempts"] == MAX_ATTEMPTS - 1
    assert store.fail(a["job_id"], "late", started_at=old) is False
    job = store.get(a["job_id"])
    assert job["state"] == "running" and job["started_at"] == again["started_at"]


def test_fail_with_the_current_claim_behaves_as_it_always_did(store, clock):
    a = store.add("verdict", subject="dh:1")
    claimed = store.claim("verdict")
    assert store.fail(a["job_id"], "boom", cost_usd=0.004,
                      started_at=claimed["started_at"]) == "waiting"
    job = store.get(a["job_id"])
    assert job["attempts"] == 1 and job["cost_usd"] == pytest.approx(0.004)
    clock.advance(RETRY_WAITS_S[0])
    claimed = store.claim("verdict")
    store.fail(a["job_id"], "again", started_at=claimed["started_at"])
    clock.advance(RETRY_WAITS_S[-1])
    claimed = store.claim("verdict")
    assert store.fail(a["job_id"], "third", started_at=claimed["started_at"]) == "failed"


def test_remember_leaves_a_job_reclaimed_by_another_run_but_keeps_its_cost(store, clock):
    a = store.add("verdict", subject="dh:1", meta={"visit_date": "2026-10-01"})
    old, again = _reclaimed(store, clock)
    assert store.remember(a["job_id"], "fraud_check", {"image_id": "i"}, cost_usd=0.003,
                          started_at=old) is False
    job = store.get(a["job_id"])
    assert job["meta"] == {"visit_date": "2026-10-01"}
    assert job["state"] == "running" and job["cost_usd"] == pytest.approx(0.003)
    # the holder's own answer lands, with its own price on top
    assert store.remember(a["job_id"], "fraud_check", {"image_id": "i"}, cost_usd=0.001,
                          started_at=again["started_at"]) is True
    job = store.get(a["job_id"])
    assert job["meta"]["fraud_check"] == {"image_id": "i"}
    assert job["cost_usd"] == pytest.approx(0.004)


def test_a_call_without_a_claim_is_not_fenced_and_a_stranger_adds_no_cost(store):
    """Only a caller that names its claim gets its spend kept on a job it lost; a
    plain `finish` or `remember` on a job that is not running changes nothing."""
    a = store.add("verdict", subject="dh:1")
    assert store.finish(a["job_id"], cost_usd=0.5) is False
    assert store.remember(a["job_id"], "k", 1, cost_usd=0.5) is False
    assert store.get(a["job_id"])["cost_usd"] == 0.0


# --- lanes: never two photos of one IHB or one employee at once ---------------
#
# Each photo would miss the other as a candidate (the account's own visits, the
# `same_user` bucket), and that miss is the reuse this service exists to catch.


def test_a_running_ihb_holds_back_its_next_photo(store):
    first = store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
    store.add("verdict", subject="dh:2", dealer_id="D1", post_user="U2")
    assert store.claim("verdict")["job_id"] == first["job_id"]
    assert store.claim("verdict") is None
    store.finish(first["job_id"])
    assert store.claim("verdict")["subject"] == "dh:2"


def test_a_running_employee_holds_back_their_next_photo(store):
    first = store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
    store.add("verdict", subject="dh:2", dealer_id="D2", post_user="U1")
    assert store.claim("verdict")["job_id"] == first["job_id"]
    assert store.claim("verdict") is None
    store.fail(first["job_id"], "x")
    assert store.claim("verdict")["subject"] == "dh:2"


def test_blank_ihb_and_employee_are_not_shared(store):
    store.add("verdict", subject="dh:1")
    store.add("verdict", subject="dh:2")
    store.add("verdict", subject="dh:3", dealer_id="D1")
    store.add("verdict", subject="dh:4", post_user="U1")
    claimed = [store.claim("verdict") for _ in range(4)]
    assert [job["subject"] for job in claimed] == ["dh:1", "dh:2", "dh:3", "dh:4"]


def test_the_hold_is_per_step(store):
    store.add("intake", subject="dh:1", dealer_id="D1", post_user="U1")
    store.add("verdict", subject="dh:2", dealer_id="D1", post_user="U1")
    assert store.claim("intake") is not None
    assert store.claim("verdict")["subject"] == "dh:2"


def test_another_ihb_is_claimed_past_a_held_one(store):
    store.add("verdict", subject="dh:1", dealer_id="D1", post_user="U1")
    store.add("verdict", subject="dh:2", dealer_id="D1", post_user="U2")
    store.add("verdict", subject="dh:3", dealer_id="D1", post_user="U3")
    other = store.add("verdict", subject="dh:4", dealer_id="D2", post_user="U4")
    store.claim("verdict")
    # dh:2 and dh:3 are older, but their IHB is at work: the next lane takes dh:4.
    assert store.claim("verdict")["job_id"] == other["job_id"]
    assert store.claim("verdict") is None


def test_concurrent_claims_never_pair_one_ihb(record_tables, clock):
    """Three lanes claim at the same instant. Without the per-step lock each
    sees "nothing running" for D1, skips the row the other locked, and two
    photos of one IHB are checked side by side."""
    import threading

    from app.core.record_db import RecordDatabase

    db = RecordDatabase(record_tables.settings.model_copy(update={"record_db_pool_size": 4}))
    try:
        store = JobStore(db=db, clock=clock)
        for round_ in range(5):
            store.clear()
            for n in range(3):
                store.add("verdict", subject=f"dh:{round_}{n}", dealer_id="D1",
                          post_user=f"U{n}")
            store.add("verdict", subject=f"dh:{round_}9", dealer_id="D2", post_user="U9")
            barrier = threading.Barrier(3)
            claimed, errors = [], []

            def lane():
                try:
                    barrier.wait(timeout=10)
                    claimed.append(store.claim("verdict"))
                except Exception as exc:  # noqa: BLE001 -- reported below
                    errors.append(exc)

            threads = [threading.Thread(target=lane) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            assert errors == []
            running = store.jobs("verdict", "running")
            assert len(running) == 2, running
            assert sorted(job["dealer_id"] for job in running) == ["D1", "D2"]
            assert sum(1 for job in claimed if job is None) == 1
    finally:
        db.close()


def test_stage_settled_names_the_filings_a_finished_stage_run_had_nothing_to_write_for(store):
    for subject, image_id, outcome in (("dh:1", "img-1", "cleared"), ("dh:2", "img-2", "staged"),
                                       ("dh:3", "img-3", "cleared")):
        store.add("stage", subject=subject, image_id=image_id)
        job = store.claim("stage")
        store.finish(job["job_id"], outcome=outcome)
    store.add("stage", subject="dh:4", image_id="img-4")  # still waiting
    asked = [("img-1", "dh:1"), ("img-2", "dh:2"), ("img-4", "dh:4"), ("img-3", "dh:9")]
    assert store.stage_settled(asked) == {("img-1", "dh:1")}
    assert store.stage_settled([]) == set()

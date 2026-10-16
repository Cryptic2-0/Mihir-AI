"""The requirement, live: a slow verdict never stops intake (about Rs 7-21).

Ten fresh CRM visits are filed as intake jobs under decoy ids, and the three
queue workers run in this process against the live `public.pipeline_jobs`.
The verdict runner is held until the test releases it. Intake must finish all
ten (passed or held) while the held verdicts have done next to nothing; then,
released, every verdict and stage job must finish.
"""
import asyncio
import time

import pytest

from app.core.job_store import get_job_store
from app.core.queue_switches import QueueSwitches
from app.core.queue_worker import QueueWorker
from app.core.step_intake import run_intake
from app.core.step_stage import run_stage
from app.core.step_verdict import run_verdict

VISITS = 10
# One intake at a time, each a fetch, a describe and an embed: ten take minutes, not seconds.
INTAKE_WITHIN_S = 300
FINISH_WITHIN_S = 900  # verdicts run one at a time, then stage; it exits early when settled
MAX_VERDICTS_WHILE_HELD = 3
POLL_S = 2.0


class AllOn(QueueSwitches):
    """Every queue on, nothing read from config-manager.

    The daily caps are out of reach, so earlier spend today can never report
    "capped" mid-test; the Rs 40 run limit is `spend.charge`'s.
    """

    def enabled(self, step):
        return True

    def cap_inr(self, step):
        return None if step == "stage" else 1_000_000.0

    def state(self, step):
        return {"enabled": True, "source": "test", "cap_inr": self.cap_inr(step)}


def _rows(subjects):
    from app.core.record_db import RecordDatabaseError, get_record_db

    sql = ("SELECT job_id, step, subject, state, cost_usd, last_error FROM pipeline_jobs "
           "WHERE subject = ANY(%s) ORDER BY job_id")
    try:
        return get_record_db().select(sql, (subjects,))
    except RecordDatabaseError:  # a pooled connection the server dropped while workers ran
        time.sleep(2.0)
        return get_record_db().select(sql, (subjects,))


@pytest.mark.live
def test_intake_keeps_flowing_while_verdict_is_slow(live_settings, spend, fresh_visits, decoy_ids):
    from app.core.record_db import get_record_db

    ids = decoy_ids(VISITS)
    subjects = [f"dh:{i}" for i in ids]

    # In-process workers claim the oldest ready job: never let them near someone else's.
    foreign = get_record_db().scalar(
        "SELECT count(*) FROM pipeline_jobs WHERE state IN ('waiting','running') "
        "AND NOT (subject = ANY(%s))", (subjects,), 0)
    if foreign:
        pytest.skip(f"{foreign} pending job(s) in pipeline_jobs belong to someone else")
    # Checked once, above; after a deploy the stage workers share this table and
    # could claim these decoy jobs mid-test. So every live switch must read off.
    live = QueueSwitches()
    states = {step: live.state(step) for step in ("intake", "verdict", "stage")}
    running = [step for step, state in states.items()
               if state["enabled"] or state["source"] == "unreachable"]
    if running:
        pytest.skip(f"the deployed queues may be working pipeline_jobs: "
                    f"{', '.join(running)} switched on or unreadable in config-manager")
    visits = fresh_visits(VISITS)
    assert len(visits) == VISITS, "not enough fresh visits"

    loop = asyncio.new_event_loop()
    settings = live_settings.model_copy(update={
        "auto_watcher_max_embeds": 0,
        "candidate_read_on_demand": 2,
        "queue_idle_sleep_s": 1.0,
    })
    release = asyncio.Event()  # created on the loop below, before any worker runs
    charged = {}

    async def slow_verdict(job, **kwargs):
        await release.wait()
        return await run_verdict(job, **kwargs)

    store = get_job_store()
    switches = AllOn()
    workers = [
        QueueWorker(step, lambda job, _run=run: _run(job, settings=settings),
                    store=store, switches=switches, settings=settings)
        for step, run in (("intake", run_intake), ("verdict", slow_verdict), ("stage", run_stage))
    ]

    def pump(seconds):
        loop.run_until_complete(asyncio.sleep(seconds))

    def charge_new():
        for row in _rows(subjects):
            new = float(row["cost_usd"] or 0.0) - charged.get(row["job_id"], 0.0)
            if new > 0:
                charged[row["job_id"]] = float(row["cost_usd"])
                spend.charge(new)

    def counts():
        rows = _rows(subjects)
        by = lambda step, *states: sum(1 for r in rows if r["step"] == step and r["state"] in states)
        return rows, by

    try:
        for visit, dh_id in zip(visits, ids):
            store.add("intake", subject=f"dh:{dh_id}", dh_id=dh_id,
                      source_url=visit["source_url"], dealer_id=visit["dealer_id"],
                      post_user=visit["post_user"],
                      meta={"visit_date": visit["visit_date"], "latitude": visit["latitude"],
                            "longitude": visit["longitude"], "source": "live_test"})

        async def start():
            for worker in workers:
                worker.start()
        loop.run_until_complete(start())
        began = time.monotonic()

        # 1. Intake finishes everything while the verdict is held.
        intake_done_at = None
        while time.monotonic() - began < INTAKE_WITHIN_S:
            pump(POLL_S)
            charge_new()
            rows, by = counts()
            print(f"  t={time.monotonic() - began:5.0f}s intake done {by('intake', 'done')}, "
                  f"verdict queued {by('verdict', 'waiting', 'running')}, "
                  f"verdict done {by('verdict', 'done')}")
            if by("intake", "done", "failed") == VISITS:
                intake_done_at = time.monotonic() - began
                break
        rows, by = counts()
        verdicts_done = by("verdict", "done")
        verdicts_queued = by("verdict", "waiting", "running", "done")
        print(f"\n  intake finished {by('intake', 'done')} of {VISITS} "
              f"({by('intake', 'failed')} failed) in "
              f"{intake_done_at if intake_done_at is not None else float('nan'):.0f}s; "
              f"verdict jobs queued {verdicts_queued}, done {verdicts_done}")
        assert intake_done_at is not None, [(r["subject"], r["state"], r["last_error"])
                                            for r in rows if r["step"] == "intake"]
        assert by("intake", "failed") == 0, [r["last_error"] for r in rows if r["state"] == "failed"]
        assert verdicts_done <= MAX_VERDICTS_WHILE_HELD
        assert verdicts_queued >= 1, "every photo was held at the door; nothing reached verdict"

        # 2. Release the verdict: everything downstream finishes.
        release.set()
        released = time.monotonic()
        finish_by = released + FINISH_WITHIN_S
        while time.monotonic() < finish_by:
            pump(POLL_S)
            charge_new()
            rows, by = counts()
            if not any(r["state"] in ("waiting", "running") for r in rows):
                break
        pump(POLL_S)
        charge_new()
        rows, by = counts()
        print(f"  settled {time.monotonic() - released:.0f}s after release: intake {by('intake', 'done')}, verdict {by('verdict', 'done')}, "
              f"stage {by('stage', 'done')}, failed "
              f"{sum(1 for r in rows if r['state'] == 'failed')}; "
              f"spent Rs {spend.total_inr():.2f}")
        pending = [(r["step"], r["subject"], r["state"]) for r in rows
                   if r["state"] in ("waiting", "running")]
        assert not pending, pending
        failed = [(r["step"], r["subject"], r["last_error"]) for r in rows if r["state"] == "failed"]
        assert not failed, failed
        assert by("verdict", "done") == verdicts_queued
        # A stage job exists only because a verdict passed its photo on, so every stage
        # job the verdicts queued must be done (the exact count the data can give).
        stage_all = by("stage", "waiting", "running", "done", "failed")
        print(f"  stage jobs done {by('stage', 'done')} of {stage_all} queued by the verdicts")
        assert by("stage", "done") == stage_all
        assert spend.total_inr() <= 40
    finally:
        release.set()

        async def stop():
            for worker in workers:
                await worker.stop()
        loop.run_until_complete(stop())
        try:
            charge_new()
        finally:
            loop.close()

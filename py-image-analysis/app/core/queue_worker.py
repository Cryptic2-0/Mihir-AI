"""One worker per pipeline step, its lanes asyncio tasks in the API process.

A worker runs its step in `lanes` (`queue_lanes_*`: intake 2, verdict 3, stage 1),
so a slow verdict never stops intake and a peak hour of verdicts is cleared side
by side. Each lane does ONE job at a time; the claim never hands two lanes photos
of one IHB or one field employee at once (`JobStore.claim`). One `tick` of a lane:

  1. the step's switch is off                      -> "off"
  2. today's spend (since midnight IST) has reached
     the step's daily cap                          -> "capped"
  3. another process holds the queue lease         -> "standby"
  4. `release_stale` (at most once a minute for the whole step, whichever lane
     comes first), then `claim`                    -> "idle" when nothing is ready
  5. run the step on the claimed job
  6. success: add the next step's job while the claim still holds, then `finish`
                                                   -> "done"
     RateLimited: wait, no attempt used            -> "retry"
     StepFailure / any other error: `fail`         -> "retry" or "failed"
     `finish`, `fail` and the hand-back are fenced on the claim's `started_at`: a
     job swept as stale and claimed by another process is left to it, the run's
     cost is kept, and the worker logs it and moves on

The cap is read before each claim, so the lanes can pass it by at most one photo
each. The lanes share the step's switch, cap and stale sweep; each keeps its own
job in hand, error, back-off and last word.

The switch decides whether the queues are worked; the lease (`queue_lease.py`)
decides which process works them, so the old task in a rolling deploy stops
claiming once the new one starts. The workers start at boot. The store, the
switches and the lease are synchronous, so every call to them goes through
`asyncio.to_thread`.
"""
import asyncio
import logging
import time
import weakref
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Callable, Dict, List, Optional

from app.config import get_settings
from app.core.job_store import STATE_FAILED, STATE_RUNNING, get_job_store
from app.core.queue_switches import get_queue_switches
from app.core.step_intake import run_intake
from app.core.step_stage import run_stage
from app.core.step_verdict import KEPT_CHECK, run_verdict
from app.core.steps import RateLimited, StepFailure

logger = logging.getLogger(__name__)

__all__ = [
    "DRAIN_S",
    "INR_PER_USD",
    "QueueWorker",
    "RUNNERS",
    "keep_switches_warm",
    "midnight_ist_local",
    "run_now",
    "start_workers",
    "stop_workers",
    "worker_status",
]

INR_PER_USD = 88.0
# A fixed offset (India has no daylight saving), as in background.py: no tz database needed.
IST = timezone(timedelta(hours=5, minutes=30))
# A switch is re-read every 30 s, so polling it faster is pointless.
PAUSED_SLEEP_S = 30.0
STALE_CHECK_EVERY_S = 60.0
# The longest wait after a tick that raised (doubling from the idle sleep).
MAX_BACKOFF_S = 60.0
# How long `stop` lets the jobs in hand finish (every lane at once) before it
# hands them back.
# Uvicorn gives open requests 5 s first (`--timeout-graceful-shutdown 5` in the
# Dockerfile) and only then runs the lifespan shutdown, so 5 + 20 stays under
# ECS's default 30 s stopTimeout, which no task definition here overrides, and
# the hand-back happens before the container is killed.
DRAIN_S = 20.0
# How long an out-of-turn check (`run_one`) waits between looks at a job that is
# held behind a running one of the same IHB or employee. The holder is a Gemini
# call of several seconds, so a faster look only costs claim statements.
HOLD_RETRY_S = 1.0

RUNNERS: Dict[str, Callable[..., Any]] = {
    "intake": run_intake,
    "verdict": run_verdict,
    "stage": run_stage,
}


NEXT_STEP: Dict[str, Optional[str]] = {"intake": "verdict", "verdict": "stage", "stage": None}

# What a step keeps on its own job for its own retry (`JobStore.remember`). The
# next step's job starts without it: a retry that reused the verdict's judgement
# claimed a meta holding it, and the stage job has no use for it.
KEPT_FOR_RETRY = (KEPT_CHECK,)

# The outcome of a job finished without running because an earlier run of it had
# already queued the next step's job.
NEXT_QUEUED = "next_queued"


def midnight_ist_local(now: Optional[datetime] = None, local: Optional[tzinfo] = None) -> str:
    """Today's 00:00 in IST as a local naive 'YYYY-MM-DD HH:MM:SS'.

    Job timestamps are local naive strings, and a stage container may run in UTC,
    so the IST boundary is converted to this process's local time.
    """
    start = (now or datetime.now(IST)).astimezone(IST).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(local).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


class _Lane:
    """One lane of a step: its task, the job in its hand, and what it last did.

    Per lane, not per worker, because each lane runs a job of its own: one
    lane's success must not clear another's error, and one lane's back-off after
    a failed tick must not slow a sibling whose ticks go through.
    """

    def __init__(self, number: int):
        self.number = number
        self.task: Optional[asyncio.Task] = None
        self.current: Optional[Dict[str, Any]] = None
        # True only while the lane sleeps between ticks, when nothing is in hand.
        self.napping = False
        self.last_tick = ""
        self.last_tick_at = ""
        self.last_error = ""
        # When `last_error` was set (monotonic), so the worker can name the newest.
        self.error_at = float("-inf")
        self.backoff_s = 0.0
        self.ticks = 0

    def set_error(self, error: str) -> str:
        self.last_error = error
        self.error_at = time.monotonic() if error else float("-inf")
        return error

    def row(self) -> Dict[str, Any]:
        return {
            "lane": self.number,
            "running": self.task is not None and not self.task.done(),
            "last_tick": self.last_tick,
            "last_tick_at": self.last_tick_at,
            "current": dict(self.current) if self.current else None,
            "last_error": self.last_error,
        }


class QueueWorker:
    def __init__(
        self,
        step: str,
        run: Callable[..., Any],
        *,
        store=None,
        switches=None,
        settings=None,
        boundary: Callable[[], str] = midnight_ist_local,
        lease=None,
        lanes: int = 1,
    ):
        self.step = step
        self._run = run
        self._store = store
        self._switches = switches
        # None works whatever other processes do: a worker built on its own (the
        # tests, a script). `start_workers` passes the process's lease.
        self._lease = lease
        self._boundary = boundary
        # The process's settings when none are handed in: a worker built on its own
        # (a script, a test) has no `Settings` of its own, and the fields below have
        # their defaults in `Settings`, not here.
        self._settings = get_settings() if settings is None else settings
        self._idle_s = float(self._settings.queue_idle_sleep_s)
        self._stale_after_s = int(self._settings.queue_stale_after_s)
        self.paused_sleep_s = PAUSED_SLEEP_S
        # A count below one would be a step nobody works: it is taken as one.
        self.lanes = max(1, int(lanes))
        self._lanes: List[_Lane] = [_Lane(number) for number in range(1, self.lanes + 1)]
        # Shared by the lanes: the sweep releases every stale job of the table, so
        # one sweep a minute for the step is enough, whichever lane comes first.
        self._last_stale_check = float("-inf")
        self._sleep = asyncio.sleep
        # Set by `stop`: no lane takes a further job.
        self._stopping = False

    @property
    def store(self):
        if self._store is None:
            self._store = get_job_store()
        return self._store

    @property
    def switches(self):
        if self._switches is None:
            self._switches = get_queue_switches()
        return self._switches

    def _lane(self, number: int) -> _Lane:
        """Lane `number`, counted from 1. Refused when out of range: running as
        the nearest lane would mix two lanes' jobs and errors."""
        if not 1 <= int(number) <= self.lanes:
            raise ValueError(f"The {self.step} worker has lanes 1 to {self.lanes}, not {number}")
        return self._lanes[int(number) - 1]

    # --- one pass -----------------------------------------------------------

    async def tick(self, lane: int = 1) -> str:
        """One pass of one lane (lane 1 unless named)."""
        one = self._lane(lane)
        result = await self._tick(one)
        self._mark_tick(one, result)
        one.ticks += 1
        return result

    @staticmethod
    def _mark_tick(lane: _Lane, word: str) -> None:
        """What the lane is doing or last did, and when (local time)."""
        lane.last_tick = word
        lane.last_tick_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    async def _paused(self) -> Optional[str]:
        """"off" or "capped" when the step may not run a job now, else None."""
        step = self.step
        if not await asyncio.to_thread(self.switches.enabled, step):
            return "off"
        cap = await asyncio.to_thread(self.switches.cap_inr, step)
        if cap is not None:
            spent = await asyncio.to_thread(self.store.spent_since, step, self._boundary())
            if spent * INR_PER_USD >= cap:
                return "capped"
        return None

    async def run_one(self, job_id: int, wait_s: float = 0.0) -> str:
        """Run this one job now, out of turn, under the same switch and daily cap.

        "off" or "capped" leave it waiting for its turn; "taken" when a worker
        claimed it first; "held" when another job of the step is running for the
        same IHB or employee, which leaves it waiting too; "busy" when every slot
        of the out-of-turn pool is in use. The lease is not asked: the claim is
        atomic, so only one process can ever run the job.

        `wait_s` is the whole budget for getting a slot and, once it has one,
        for the hold to lift (looked at again every HOLD_RETRY_S); 0 answers
        at once, as a plain claim would.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, wait_s)
        paused = await self._paused()
        if paused:
            return paused
        slots = _slots(self._settings)
        if slots.locked():
            try:
                await asyncio.wait_for(slots.acquire(), max(0.0, deadline - loop.time()))
            except asyncio.TimeoutError:
                return "busy"
        else:
            # Never `wait_for(acquire(), 0)`: it can time out on a free slot.
            await slots.acquire()
        try:
            while True:
                word, job = await asyncio.to_thread(self.store.claim_job, job_id)
                if job is not None:
                    return await self._work(job, self._lanes[0])
                if word != "held" or loop.time() + HOLD_RETRY_S > deadline:
                    return word
                await asyncio.sleep(HOLD_RETRY_S)
        finally:
            slots.release()

    async def _tick(self, lane: _Lane) -> str:
        step = self.step
        paused = await self._paused()
        if paused:
            return paused
        # Before the sweep as well as the claim: a job that looks stale from a
        # standing-by process may be one the holder is still running.
        if self._lease is not None and not await asyncio.to_thread(self._lease.holds):
            return "standby"
        if time.monotonic() - self._last_stale_check >= STALE_CHECK_EVERY_S:
            # Marked before the sweep is awaited, so a sibling lane ticking
            # meanwhile does not sweep as well.
            self._last_stale_check = time.monotonic()
            await asyncio.to_thread(self.store.release_stale, self._stale_after_s)
        if self._stopping:
            # Stop landed during the calls above: a job claimed now would be paid
            # for in the drain, handed back, and paid for again.
            return "off"
        job = await asyncio.to_thread(self.store.claim, step)
        if job is None:
            return "idle"
        lane.current = {
            "job_id": job["job_id"],
            "subject": job["subject"],
            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        # Not "idle" for the whole of a long job: the pass's own word lands when it ends.
        self._mark_tick(lane, "running")
        try:
            return await self._work(job, lane)
        finally:
            lane.current = None

    async def _work(self, job: Dict[str, Any], lane: Optional[_Lane] = None) -> str:
        lane = lane or self._lanes[0]
        job_id = job["job_id"]
        # This run's claim: every write about the job below is fenced on it, so a
        # job swept as stale and claimed by another process is left to that process.
        started_at = job.get("started_at")
        following = NEXT_STEP.get(self.step)
        if job["attempts"] > 0 and following and job["queued_at"]:
            # A retry or a stale reclaim: an earlier run may have succeeded and queued
            # the next job (it only does so after success), so do not run, or pay, again.
            already = await asyncio.to_thread(
                self.store.next_exists, following, job["subject"], job["queued_at"])
            if already:
                logger.warning("%s job %s: the %s job already exists, finishing without "
                               "re-running", self.step, job_id, following)
                skipped = await asyncio.to_thread(
                    lambda: self.store.finish(job_id, outcome=NEXT_QUEUED,
                                              started_at=started_at))
                if not skipped:
                    self._claim_gone(job_id, "was finished")
                lane.set_error("")
                return "done"
        try:
            result = await self._run(job)
        except asyncio.CancelledError as exc:
            # Stopped mid-run (a deploy, or shutdown cancelling the app's own
            # check): hand the job back now rather than leave it `running` until
            # the stale sweep, which waits 15 minutes and counts an attempt.
            await self._hand_back(job_id, getattr(exc, "cost_usd", 0.0),
                                  started_at=started_at)
            raise
        except RateLimited as exc:
            error = lane.set_error(str(exc) or "rate limited")
            logger.warning("%s job %s rate limited, waiting %ss", self.step, job_id, exc.wait_s)
            return await self._fail(
                job, error, count_attempt=False, wait_s=exc.wait_s,
                cost_usd=getattr(exc, "cost_usd", 0.0),
            )
        except StepFailure as exc:
            error = lane.set_error(str(exc) or type(exc).__name__)
            logger.warning("%s job %s failed: %s", self.step, job_id, error)
            return await self._fail(job, error, cost_usd=getattr(exc, "cost_usd", 0.0))
        except Exception as exc:  # noqa: BLE001 -- any error fails the job, never the worker
            error = lane.set_error(str(exc) or type(exc).__name__)
            logger.exception("%s job %s raised", self.step, job_id)
            return await self._fail(job, error, cost_usd=getattr(exc, "cost_usd", 0.0))

        # The next job is added BEFORE finish: add is idempotent per pending
        # (step, subject), so a re-run after a lost finish is a no-op, and a failed
        # add retries this job instead of silently losing the photograph.
        skipped_next = ""
        if result.next_step:
            try:
                held = await asyncio.to_thread(self._still_holds, job)
                if held:
                    await asyncio.to_thread(
                        lambda: self.store.add(
                            result.next_step,
                            subject=job["subject"],
                            image_id=result.image_id or job["image_id"],
                            dh_id=job["dh_id"],
                            source_url=job["source_url"],
                            dealer_id=job["dealer_id"],
                            post_user=job["post_user"],
                            meta={key: value for key, value in (job["meta"] or {}).items()
                                  if key not in KEPT_FOR_RETRY},
                        )
                    )
                else:
                    # Said once, with the finish below, which misses the row too.
                    skipped_next = result.next_step
            except Exception as exc:  # noqa: BLE001
                error = lane.set_error(f"could not queue the next step: {exc}")
                logger.exception("%s job %s could not queue %s", self.step, job_id,
                                 result.next_step)
                return await self._fail(job, error, cost_usd=result.cost_usd)
        finished = await asyncio.to_thread(
            lambda: self.store.finish(
                job_id, cost_usd=result.cost_usd, image_id=result.image_id or "",
                outcome=result.pipeline_state or "", started_at=started_at,
            ))
        if skipped_next:
            self._claim_gone(job_id, f"finished, so its {skipped_next} job was not queued")
        elif not finished:
            self._claim_gone(job_id, "finished")
        # The last error described a pass that has since gone through.
        lane.set_error("")
        return "done"

    def _still_holds(self, job: Dict[str, Any]) -> bool:
        """Is the job still `running` under this run's claim? Synchronous.

        Asked before the next step's job is added. A run swept as stale after
        900 s may find that the new holder has already finished the job and its
        next job has run; adding it again then would queue, and pay for, that
        photo a second time. The window between this read and the add is a few
        milliseconds, far shorter than a step's run, so the new holder cannot both
        claim and finish in it; at worst it finds the add already pending, and
        `add` is idempotent. A job taken without a claim's time is not fenced.
        """
        started_at = job.get("started_at")
        if not started_at:
            return True
        row = self.store.get(job["job_id"])
        return (row is not None and row["state"] == STATE_RUNNING
                and row["started_at"] == started_at)

    async def _fail(self, job: Dict[str, Any], error: str, **kwargs) -> str:
        job_id = job["job_id"]
        state = await asyncio.to_thread(
            lambda: self.store.fail(job_id, error, started_at=job.get("started_at"), **kwargs))
        if state is False:
            # Not this run's job any more; the failure is the new holder's to find
            # if it comes to it. The run's cost was kept by the store.
            self._claim_gone(job_id, "failed")
            return "retry"
        return "failed" if state == STATE_FAILED else "retry"

    def _claim_gone(self, job_id: int, what: str) -> None:
        """Say that a run's write found no row under its claim, and was left out.

        The job was swept as stale and claimed again (or already settled) while
        this run was at work, so its row is not this run's to change. The store
        has added what the run cost.
        """
        logger.warning("%s job %s was no longer this run's when it %s (swept and claimed "
                       "again, or already settled); the row is left as it is and any cost "
                       "this run spent is kept", self.step, job_id, what)

    async def _hand_back(self, job_id: int, cost_usd: float = 0.0, *,
                         started_at: Optional[str] = None) -> None:
        """Release a job whose run was cancelled. Never raises: the caller is
        re-raising the cancellation, and that must go through whatever happens here.

        Shielded, so the write still lands if the cancelled task is cancelled again.
        `cost_usd` is what the run had spent before it was cancelled. `started_at`
        is this run's claim: a job the stale sweep released and another process
        claimed again is that process's now, and is left running; the store still
        adds the cancelled run's cost to it, and a warning says so.
        """
        try:
            released = await asyncio.shield(asyncio.to_thread(
                lambda: self.store.release(job_id, cost_usd=cost_usd, started_at=started_at)))
        except Exception:  # noqa: BLE001 -- the stale sweep still reclaims it
            logger.exception("%s job %s could not be handed back; the stale sweep will "
                             "reclaim it", self.step, job_id)
            return
        if released:
            logger.warning("%s job %s stopped mid-run and handed back; it runs again "
                           "with no attempt counted", self.step, job_id)
        else:
            self._claim_gone(job_id, "was stopped")

    # --- the loop -----------------------------------------------------------

    async def _loop(self, lane: int = 1) -> None:
        one = self._lane(lane)
        tick_error = ""
        while not self._stopping:
            try:
                result = await self.tick(one.number)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- a worker that dies is worse than one that logs
                tick_error = one.set_error(str(exc) or type(exc).__name__)
                logger.exception("%s worker lane %s tick failed", self.step, one.number)
                # A store that is down fails every tick: wait twice as long each
                # time, up to a minute, rather than log a traceback every 2 s.
                one.backoff_s = min(MAX_BACKOFF_S, max(self._idle_s, one.backoff_s * 2))
                await self._nap(one, one.backoff_s)
                continue
            # A tick that went through is the store answering again, so the error a
            # failed tick left goes -- not one the tick just set about a job of its
            # own, which stays until a job goes through (`_work`).
            if tick_error and one.last_error == tick_error:
                one.set_error("")
            tick_error = ""
            one.backoff_s = 0.0
            if result in ("off", "capped", "standby"):
                await self._nap(one, self.paused_sleep_s)
            elif result == "idle":
                await self._nap(one, self._idle_s)

    async def _nap(self, lane: _Lane, seconds: float) -> None:
        """The sleep between ticks, which `stop` cuts short: nothing is in hand."""
        if self._stopping:
            return
        lane.napping = True
        try:
            await self._sleep(seconds)
        finally:
            lane.napping = False

    def start(self) -> None:
        """Start every lane that is not running. Each is an asyncio task."""
        loop = asyncio.get_running_loop()
        idle = [lane for lane in self._lanes if lane.task is None or lane.task.done()]
        if idle:
            self._stopping = False
        for lane in idle:
            lane.task = loop.create_task(
                self._loop(lane.number), name=f"queue-{self.step}-{lane.number}")

    async def stop(self, drain_s: float = DRAIN_S) -> None:
        """Stop taking jobs, let the jobs in hand finish for up to `drain_s`, then
        cancel them, which hands each back (`_work`).

        Every lane drains at once, so a step with three busy lanes still stops
        within one `drain_s`, not three. A sleeping lane is cancelled at once:
        waiting out a 30 s paused sleep would only delay the shutdown. A lane that
        is between sleeps is waited for even when it holds no job yet, because
        cancelling a claim in flight could leave the claimed job `running` with
        no one to hand it back.

        The tasks stay on their lanes until they have ended, so `status` reads
        running for the whole drain.
        """
        lanes = [lane for lane in self._lanes if lane.task is not None]
        if not lanes:
            return
        tasks = {lane: lane.task for lane in lanes}
        self._stopping = True
        try:
            busy = set()
            for lane, task in tasks.items():
                if task.done():
                    continue
                if lane.napping:
                    task.cancel()
                else:
                    busy.add(task)
            if busy:
                _, pending = await asyncio.wait(busy, timeout=max(0.0, drain_s))
                if pending:
                    logger.warning("%s worker: %d lane(s) still busy after %ss; handing "
                                   "their jobs back", self.step, len(pending), drain_s)
                    for task in pending:
                        task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        finally:
            for lane, task in tasks.items():
                if lane.task is task:
                    lane.task = None

    def status(self) -> Dict[str, Any]:
        """The step's worker as one row, as before the lanes, plus a row per lane.

        One row for a screen that reads one: "running" while any lane holds a job,
        dated by the longest-held one; otherwise the newest word of any lane. The
        error is the newest a lane still carries.
        """
        rows = [lane.row() for lane in self._lanes]
        holding = [lane for lane in self._lanes if lane.current]
        if holding:
            longest = min(holding, key=lambda lane: lane.current["started"])
            last_tick, last_tick_at = "running", longest.last_tick_at
            current = dict(longest.current)
        else:
            newest = max(self._lanes, key=lambda lane: lane.last_tick_at)
            last_tick, last_tick_at = newest.last_tick, newest.last_tick_at
            current = None
        erring = [lane for lane in self._lanes if lane.last_error]
        return {
            "step": self.step,
            "running": any(row["running"] for row in rows),
            "last_tick": last_tick,
            "last_tick_at": last_tick_at,
            "current": current,
            "last_error": max(erring, key=lambda lane: lane.error_at).last_error if erring else "",
            "ticks": sum(lane.ticks for lane in self._lanes),
            "lanes": rows,
        }


_workers: Dict[str, QueueWorker] = {}
# The out-of-turn slots: one semaphore per running event loop (there is one in
# production, so one for the process), sized at its first use. A semaphore binds
# to the loop it is first awaited on, hence the per-loop key; weak so a finished
# loop (a test's) takes its semaphore with it.
_slot_pools: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary())
_warmer: Optional[asyncio.Task] = None


def _slots(settings) -> asyncio.Semaphore:
    """The running loop's out-of-turn slots: `visit_check_concurrency` of them
    (at least 1), shared by every `run_now`, whatever the step."""
    loop = asyncio.get_running_loop()
    pool = _slot_pools.get(loop)
    if pool is None:
        pool = _slot_pools[loop] = asyncio.Semaphore(
            max(1, int(settings.visit_check_concurrency)))
    return pool


async def run_now(step: str, job_id: int, *, settings, wait_s: float = 0.0,
                  run: Optional[Callable[..., Any]] = None, store=None, switches=None,
                  boundary: Callable[[], str] = midnight_ist_local) -> str:
    """Run one queued job now: `QueueWorker.run_one` on a worker of its own, so
    the step's own worker and its status are left alone. The step's runner is
    read from RUNNERS at call time. `wait_s` is `run_one`'s budget for a hold or a slot."""
    if run is None:
        def run(job, _step=step):
            return RUNNERS[_step](job, settings=settings)
    worker = QueueWorker(step, run, store=store or get_job_store(),
                         switches=switches or get_queue_switches(), settings=settings,
                         boundary=boundary)
    return await worker.run_one(job_id, wait_s)


async def keep_switches_warm(switches=None, *, every_s: float = PAUSED_SLEEP_S,
                             sleep: Callable[[float], Any] = asyncio.sleep) -> None:
    """Re-read every step's switch and cap every 30 s, off the event loop.

    A worker re-reads its own on every tick, but not while a long job holds it;
    `/queues` only peeks at what was read, so this keeps it fresh regardless.
    """
    while True:
        target = switches or get_queue_switches()
        for step in RUNNERS:
            try:
                await asyncio.to_thread(target.state, step)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- a switch read reports, never raises
                logger.debug("Could not refresh the %s switch", step, exc_info=True)
        await sleep(every_s)


def start_workers(settings) -> None:
    """Start the three workers, each in its lanes, and the switch warmer. Idempotent."""
    global _warmer
    from app.core.queue_lease import get_queue_lease

    lease = get_queue_lease()
    lanes = {
        "intake": settings.queue_lanes_intake,
        "verdict": settings.queue_lanes_verdict,
        "stage": settings.queue_lanes_stage,
    }
    for step, run in RUNNERS.items():
        if step not in _workers:
            _workers[step] = QueueWorker(
                step, lambda job, _run=run: _run(job, settings=settings), settings=settings,
                lease=lease, lanes=lanes[step])
            logger.info("The %s queue runs in %d lane(s)", step, _workers[step].lanes)
        _workers[step].start()
    if _warmer is None or _warmer.done():
        _warmer = asyncio.get_running_loop().create_task(
            keep_switches_warm(), name="queue-switches")


async def stop_workers(drain_s: float = DRAIN_S) -> None:
    """Stop the three workers together, every lane of each at once, so the whole
    stop takes one drain, not one per lane."""
    global _warmer
    await asyncio.gather(*(worker.stop(drain_s) for worker in list(_workers.values())))
    _workers.clear()
    task, _warmer = _warmer, None
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


def worker_status() -> Dict[str, dict]:
    return {step: worker.status() for step, worker in _workers.items()}

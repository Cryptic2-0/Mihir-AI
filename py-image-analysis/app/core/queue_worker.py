"""One worker per pipeline step, each an asyncio task in the API process.

A worker does ONE job at a time, so a slow verdict never stops intake. One `tick`:

  1. the step's switch is off                      -> "off"
  2. today's spend (since midnight IST) has reached
     the step's daily cap                          -> "capped"
  3. another process holds the queue lease         -> "standby"
  4. `release_stale` (at most once a minute), then `claim` -> "idle" when nothing is ready
  5. run the step on the claimed job
  6. success: `finish` and add the next step's job -> "done"
     RateLimited: wait, no attempt used            -> "retry"
     StepFailure / any other error: `fail`         -> "retry" or "failed"
     `finish`, `fail` and the hand-back are fenced on the claim's `started_at`: a
     job swept as stale and claimed by another process is left to it, the run's
     cost is kept, and the worker logs it and moves on

The switch decides whether the queues are worked; the lease (`queue_lease.py`)
decides which process works them, so the old task in a rolling deploy stops
claiming once the new one starts. The workers start at boot. The store, the
switches and the lease are synchronous, so every call to them goes through
`asyncio.to_thread`.
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Callable, Dict, Optional

from app.config import get_settings
from app.core.job_store import STATE_FAILED, get_job_store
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
# How long `stop` lets the job in hand finish before it hands the job back.
# Uvicorn gives open requests 5 s first (`--timeout-graceful-shutdown 5` in the
# Dockerfile) and only then runs the lifespan shutdown, so 5 + 20 stays under
# ECS's default 30 s stopTimeout, which no task definition here overrides, and
# the hand-back happens before the container is killed.
DRAIN_S = 20.0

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
        self._task: Optional[asyncio.Task] = None
        self._last_stale_check = float("-inf")
        self._last_tick = ""
        self._last_tick_at = ""
        self._last_error = ""
        self._ticks = 0
        self._current: Optional[Dict[str, Any]] = None
        self._backoff_s = 0.0
        self._sleep = asyncio.sleep
        # Set by `stop`: the loop takes no further job. `_napping` is true only
        # while the loop sleeps between ticks, when nothing is in hand.
        self._stopping = False
        self._napping = False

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

    # --- one pass -----------------------------------------------------------

    async def tick(self) -> str:
        result = await self._tick()
        self._mark_tick(result)
        self._ticks += 1
        return result

    def _mark_tick(self, word: str) -> None:
        """What the worker is doing or last did, and when (local time)."""
        self._last_tick = word
        self._last_tick_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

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

    async def run_one(self, job_id: int) -> str:
        """Run this one job now, out of turn, under the same switch and daily cap.

        "off" or "capped" leave it waiting for its turn; "taken" when a worker
        claimed it first. The lease is not asked: the claim is atomic, so only
        one process can ever run the job.
        """
        paused = await self._paused()
        if paused:
            return paused
        job = await asyncio.to_thread(self.store.claim_job, job_id)
        if job is None:
            return "taken"
        return await self._work(job)

    async def _tick(self) -> str:
        step = self.step
        paused = await self._paused()
        if paused:
            return paused
        # Before the sweep as well as the claim: a job that looks stale from a
        # standing-by process may be one the holder is still running.
        if self._lease is not None and not await asyncio.to_thread(self._lease.holds):
            return "standby"
        if time.monotonic() - self._last_stale_check >= STALE_CHECK_EVERY_S:
            self._last_stale_check = time.monotonic()
            await asyncio.to_thread(self.store.release_stale, self._stale_after_s)
        if self._stopping:
            # Stop landed during the calls above: a job claimed now would be paid
            # for in the drain, handed back, and paid for again.
            return "off"
        job = await asyncio.to_thread(self.store.claim, step)
        if job is None:
            return "idle"
        self._current = {
            "job_id": job["job_id"],
            "subject": job["subject"],
            "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        # Not "idle" for the whole of a long job: the pass's own word lands when it ends.
        self._mark_tick("running")
        try:
            return await self._work(job)
        finally:
            self._current = None

    async def _work(self, job: Dict[str, Any]) -> str:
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
                self._last_error = ""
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
            self._last_error = str(exc) or "rate limited"
            logger.warning("%s job %s rate limited, waiting %ss", self.step, job_id, exc.wait_s)
            return await self._fail(
                job, self._last_error, count_attempt=False, wait_s=exc.wait_s,
                cost_usd=getattr(exc, "cost_usd", 0.0),
            )
        except StepFailure as exc:
            self._last_error = str(exc) or type(exc).__name__
            logger.warning("%s job %s failed: %s", self.step, job_id, self._last_error)
            return await self._fail(
                job, self._last_error, cost_usd=getattr(exc, "cost_usd", 0.0))
        except Exception as exc:  # noqa: BLE001 -- any error fails the job, never the worker
            self._last_error = str(exc) or type(exc).__name__
            logger.exception("%s job %s raised", self.step, job_id)
            return await self._fail(
                job, self._last_error, cost_usd=getattr(exc, "cost_usd", 0.0))

        # The next job is added BEFORE finish: add is idempotent per pending
        # (step, subject), so a re-run after a lost finish is a no-op, and a failed
        # add retries this job instead of silently losing the photograph.
        if result.next_step:
            try:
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
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"could not queue the next step: {exc}"
                logger.exception("%s job %s could not queue %s", self.step, job_id,
                                 result.next_step)
                return await self._fail(job, self._last_error, cost_usd=result.cost_usd)
        finished = await asyncio.to_thread(
            lambda: self.store.finish(
                job_id, cost_usd=result.cost_usd, image_id=result.image_id or "",
                outcome=result.pipeline_state or "", started_at=started_at,
            ))
        if not finished:
            self._claim_gone(job_id, "finished")
        # The last error described a pass that has since gone through.
        self._last_error = ""
        return "done"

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

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                result = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- a worker that dies is worse than one that logs
                self._last_error = str(exc) or type(exc).__name__
                logger.exception("%s worker tick failed", self.step)
                # A store that is down fails every tick: wait twice as long each
                # time, up to a minute, rather than log a traceback every 2 s.
                self._backoff_s = min(MAX_BACKOFF_S, max(self._idle_s, self._backoff_s * 2))
                await self._nap(self._backoff_s)
                continue
            self._backoff_s = 0.0
            if result in ("off", "capped", "standby"):
                await self._nap(self.paused_sleep_s)
            elif result == "idle":
                await self._nap(self._idle_s)

    async def _nap(self, seconds: float) -> None:
        """The sleep between ticks, which `stop` cuts short: nothing is in hand."""
        if self._stopping:
            return
        self._napping = True
        try:
            await self._sleep(seconds)
        finally:
            self._napping = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.get_running_loop().create_task(
                self._loop(), name=f"queue-{self.step}")

    async def stop(self, drain_s: float = DRAIN_S) -> None:
        """Stop taking jobs, let the one in hand finish for up to `drain_s`, then
        cancel it, which hands it back (`_work`).

        A sleeping worker is cancelled at once: waiting out a 30 s paused sleep
        would only delay the shutdown. A tick that is between sleeps is waited
        for even when it holds no job yet, because cancelling a claim in flight
        could leave the claimed job `running` with no one to hand it back.

        The task stays on the worker until it has ended, so `status` reads
        running for the whole drain.
        """
        task = self._task
        if task is None:
            return
        self._stopping = True
        try:
            if not task.done():
                if self._napping:
                    task.cancel()
                else:
                    _, pending = await asyncio.wait({task}, timeout=max(0.0, drain_s))
                    if pending:
                        logger.warning("%s worker still busy after %ss; handing its job back",
                                       self.step, drain_s)
                        task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        finally:
            if self._task is task:
                self._task = None

    def status(self) -> Dict[str, Any]:
        return {
            "step": self.step,
            "running": self._task is not None and not self._task.done(),
            "last_tick": self._last_tick,
            "last_tick_at": self._last_tick_at,
            "current": dict(self._current) if self._current else None,
            "last_error": self._last_error,
            "ticks": self._ticks,
        }


_workers: Dict[str, QueueWorker] = {}
_warmer: Optional[asyncio.Task] = None


async def run_now(step: str, job_id: int, *, settings, run: Optional[Callable[..., Any]] = None,
                  store=None, switches=None,
                  boundary: Callable[[], str] = midnight_ist_local) -> str:
    """Run one queued job now: `QueueWorker.run_one` on a worker of its own, so
    the step's own worker and its status are left alone. The step's runner is
    read from RUNNERS at call time."""
    if run is None:
        def run(job, _step=step):
            return RUNNERS[_step](job, settings=settings)
    worker = QueueWorker(step, run, store=store or get_job_store(),
                         switches=switches or get_queue_switches(), settings=settings,
                         boundary=boundary)
    return await worker.run_one(job_id)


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
    """Start the three workers and the switch warmer. Idempotent."""
    global _warmer
    from app.core.queue_lease import get_queue_lease

    lease = get_queue_lease()
    for step, run in RUNNERS.items():
        if step not in _workers:
            _workers[step] = QueueWorker(
                step, lambda job, _run=run: _run(job, settings=settings), settings=settings,
                lease=lease)
        _workers[step].start()
    if _warmer is None or _warmer.done():
        _warmer = asyncio.get_running_loop().create_task(
            keep_switches_warm(), name="queue-switches")


async def stop_workers(drain_s: float = DRAIN_S) -> None:
    """Stop the three workers together, so the whole stop takes one drain, not three."""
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

"""Work the API does on its own, beside the screens, so a screen never waits on it.

Started and stopped by `lifespan` in `app/main.py`, in the one API process --
the same process the auto watcher lives in, for the reason the stage README
gives: a second worker would run a second copy of every loop here.

    crm-fill        every CRM_FILL_EVERY_S: fetch the ids a screen met and the
                    CRM directory did not know yet (`crm_directory.drain_pending`)
    crm-refresh     daily at CRM_REFRESH_HOUR_IST: re-read every row of the
                    directory, so a rename reaches the screens; then rebuild
                    the visit location index from the CRM, which is what
                    reconciles anything a sync could not see
    visit-index     every VISIT_INDEX_SYNC_EVERY_S: add the visits filed since,
                    re-read the newest ones, and re-fill the Redis geo set if it
                    was lost (`app/core/visit_index.py`)
    stage-catchup   every STAGE_CATCHUP_EVERY_S: the safety net that adds a stage
                    job for any photo that passes the gate and has no reading
                    (`floor_stage_source.queue_missing`)
    loop-lag        every second: a WARNING when the event loop was held for
                    more than a second, with how long

Each loop logs and carries on when its work fails; none of them can take the
API down. `BACKGROUND_TASKS_ENABLED=false` turns all of them off -- the test
suite does, since `TestClient` runs the lifespan.
"""
import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, List, Optional

from starlette.concurrency import run_in_threadpool

from app.core.log_limit import RateLimitedWarning

logger = logging.getLogger(__name__)

# India has one time zone and no daylight saving, so a fixed offset is exact
# and needs no tz database on Windows.
IST = timezone(timedelta(hours=5, minutes=30))

_tasks: List[asyncio.Task] = []


def use_worker_threads(settings) -> ThreadPoolExecutor:
    """Give the running event loop a default thread pool of `worker_threads`.

    Called by the lifespan before anything starts, whether or not the loops
    below run: the screens' `to_thread` calls need it as much as the queue
    lanes do. Python's own default is sized by the CPU count, five threads on
    the 1-vCPU task (see `Settings.worker_threads`). Below one is taken as one.
    The loop shuts it down when it closes, as it would its own.
    """
    size = max(1, int(settings.worker_threads))
    executor = ThreadPoolExecutor(max_workers=size, thread_name_prefix="worker")
    asyncio.get_running_loop().set_default_executor(executor)
    logger.info("Default thread pool: %d threads", size)
    return executor


def seconds_until(hour: int, now: Optional[datetime] = None) -> float:
    """Seconds from `now` to the next `hour`:00 IST."""
    now = (now or datetime.now(IST)).astimezone(IST)
    target = now.replace(hour=int(hour) % 24, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def _every(name: str, seconds: float, work: Callable[[], object], first_after: float = 0.0) -> None:
    await asyncio.sleep(max(0.0, first_after))
    while True:
        try:
            await run_in_threadpool(work)
        except Exception:  # noqa: BLE001 -- a loop that dies is worse than one that logs
            logger.exception("Background task %s failed; trying again in %.0fs", name, seconds)
        await asyncio.sleep(max(1.0, seconds))


# The loop-lag watchdog: a 1 s sleep that wakes more than 1 s late means something
# held the event loop that long, and nothing else would record it.
LAG_TICK_S = 1.0
LAG_WARN_S = 1.0


async def _watch_loop_lag(
    tick_s: float = LAG_TICK_S,
    warn_s: float = LAG_WARN_S,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable] = asyncio.sleep,
) -> None:
    # A loop that stalls once tends to stall again: one line a minute, with a count.
    held = RateLimitedWarning(logger, clock=clock)
    while True:
        started = clock()
        await sleep(tick_s)
        lag = clock() - started - tick_s
        if lag > warn_s:
            held.warning("Event loop lag: a %.0f s sleep woke %.1f s late", tick_s, lag)


async def _daily(name: str, hour: int, work: Callable[[], object]) -> None:
    while True:
        await asyncio.sleep(seconds_until(hour))
        try:
            started = datetime.now(IST)
            result = await run_in_threadpool(work)
            logger.info("Background task %s done in %.0fs: %s", name,
                        (datetime.now(IST) - started).total_seconds(), result)
        except Exception:  # noqa: BLE001
            logger.exception("Background task %s failed; next run tomorrow", name)


def _fill() -> None:
    from app.core import crm_directory

    if any(crm_directory.pending().values()):
        written = crm_directory.drain_pending()
        if any(written.values()):
            logger.info("CRM directory filled: %s", written)


def _refresh():
    from app.core.crm_directory import get_crm_directory
    from app.core.visit_index import get_visit_index

    done = {"crm_directory": get_crm_directory().refresh_all()}
    index = get_visit_index()
    if index is not None:
        # Only an index somebody built is rebuilt: the first fill is a decision
        # (`scripts/build_visit_index.py`), not something a night job starts.
        if index.usable():
            done["visit_index"] = index.build()
    return done


def _visit_index():
    from app.core.visit_index import get_visit_index

    index = get_visit_index()
    if index is None or not index.usable():
        return
    index.sync()
    if index.heal_mirror():
        logger.info("Visit index: the Redis geo set was rebuilt from visit_points")


_last_stage_catchup = None


def _stage_catchup():
    """The hourly safety net: a stage job for every passed photo with no reading.

    It used to call `reconcile`, which writes readings itself -- past the stage
    switch and the retries, and never marking the pipeline `staged`.
    """
    global _last_stage_catchup
    from app.core import floor_stage_source

    _last_stage_catchup = floor_stage_source.queue_missing()
    return _last_stage_catchup


def last_stage_catchup():
    """What the last background reconcile reported, or None before the first."""
    return _last_stage_catchup


_warned_opencv = False


def _warn_if_opencv_missing(settings) -> None:
    """One WARNING at start when the near-copy check is on but OpenCV is absent.

    Candidate gathering records it as a gap on every verdict; saying it once
    here keeps it from reading as a per-photo failure.
    """
    global _warned_opencv
    if _warned_opencv or not bool(settings.near_copy_enabled):
        return
    _warned_opencv = True
    try:
        from app.core.near_copy import available

        if not available():
            logger.warning("NEAR_COPY_ENABLED is on but OpenCV is not installed; "
                           "no edited-copy check will run")
    except Exception:  # noqa: BLE001 -- a startup hint, never fatal
        pass


def start(settings) -> None:
    """Start every loop this deployment has the inputs for. Idempotent."""
    _warn_if_opencv_missing(settings)
    if _tasks or not bool(settings.background_tasks_enabled):
        return
    from app.core import crm_directory

    loops: List[Awaitable] = []
    if crm_directory.enabled():
        loops.append(_every("crm-fill", float(settings.crm_fill_every_s), _fill))
        loops.append(_daily("crm-refresh", int(settings.crm_refresh_hour_ist), _refresh))
        if bool(settings.visit_index_enabled):
            loops.append(_every("visit-index", float(settings.visit_index_sync_every_s),
                                _visit_index, first_after=5.0))
    if settings.stage_db_host and float(settings.stage_catchup_every_s) > 0:
        # First pass a minute after start, so a restart does not pay for the
        # reconcile while the first screens are opening.
        loops.append(_every("stage-catchup", float(settings.stage_catchup_every_s),
                            _stage_catchup, first_after=60.0))
    # The step queues: always started; each step's switch decides whether it works.
    from app.core import queue_worker

    queue_worker.start_workers(settings)
    # The feeder's loop: it reads nothing until its own switch (the console's
    # Start) is on, whatever the queue switches say.
    from app.core.feeder import get_feeder

    get_feeder().start()
    loops.append(_daily("queue-purge", 4, lambda: _purge_done(settings)))
    loops.append(_watch_loop_lag())
    for loop in loops:
        _tasks.append(asyncio.get_running_loop().create_task(loop))
    if loops:
        logger.info("Background tasks started: %d", len(loops))


def _purge_done(settings) -> int:
    from app.core.job_store import get_job_store

    return get_job_store().purge_done(int(settings.queue_purge_days))


async def stop() -> None:
    """Cancel every loop and wait for them to finish cancelling."""
    from app.core import queue_worker

    from app.core.feeder import get_feeder

    await get_feeder().stop()
    # The workers and the app's own checks drain side by side, so a deploy waits
    # one DRAIN_S for the jobs in hand rather than one after the other.
    from app.api.v1.endpoints.intake import stop_running_checks

    await asyncio.gather(queue_worker.stop_workers(queue_worker.DRAIN_S),
                         stop_running_checks(queue_worker.DRAIN_S))
    while _tasks:
        task = _tasks.pop()
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


def running() -> int:
    return sum(1 for task in _tasks if not task.done())

"""The auto watcher's old routes, now answered from the step queues.

    POST /auto/start    409: the queues are switched in config-manager
    POST /auto/stop     409: the same
    GET  /auto/status   the queues, in the shape the console already reads
    GET  /auto/runs     what became of each upload the old watcher picked up

The three switch keys are `py-image-analysis.v1.queueIntakeEnabled`,
`queueVerdictEnabled` and `queueStageEnabled`. Starting and stopping used to run
the inline watcher; it no longer starts from here, so it cannot run beside the
feeder. `GET /queues` is the full queue status and the job lists live there too,
as do requeue and drain of failed jobs (the old `/auto/queue` routes are gone).

`GET /auto/runs` is history and is unchanged: every verdict the old watcher
reached is a row of `image_comparisons` and comes back through `GET /compare`.
"""
import logging
import threading
import time
from typing import Dict, Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.queues import queues_snapshot
from app.config import get_settings
from app.core.auto_watch import get_watcher
from app.core.auto_watch_record import get_auto_run_store
from app.core.judgement import judge_enabled
from app.core.queue_worker import INR_PER_USD, worker_status
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import get_visit_db
from app.models.schemas import (
    WatcherRun,
    WatcherRunsResponse,
    WatcherStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter()

def _worker():
    """The one drainer, or None when there is not one to talk to.

    **Imported lazily and on purpose.** The worker starts and stops inside
    `app/core/auto_watch.py`, and this module is imported at boot by the router
    -- so a hard top-level import would mean that a deployment where the drainer
    is not present cannot serve `/auto/status` either. The three queue routes
    below degrade to "nothing is draining" instead, which is exactly what they
    exist to make visible, and the two older routes are untouched by it.

    Never raises. A drainer that cannot be reached is reported as absent, which
    is the same fact a screen needs either way: `running` false with a non-zero
    `depth` is rows arriving and nothing taking them.
    """
    try:
        from app.core.ingest_worker import get_ingest_worker
    except ImportError as exc:
        logger.debug("No ingest drainer in this build: %s", exc)
        return None
    try:
        return get_ingest_worker()
    except Exception as exc:  # noqa: BLE001 -- a missing drainer is not a 500
        logger.warning("Could not reach the ingest drainer: %s", exc)
        return None


def _worker_running() -> Optional[bool]:
    """Whether the drainer is alive in this process. None when there is no drainer.

    A property read and nothing else, which is the whole reason this is not
    `worker.snapshot()`. **`IngestQueueWorker.snapshot` reads the queue's depth
    and its oldest row out of the record database on every call** -- deliberately,
    because those are facts about the table and not about the process -- and
    `current_status` below is built on every poll of `GET /auto/status`, which is
    documented as free and is polled by a screen every few seconds. Hanging two
    counts off it would put them on the record database thirty times a minute for
    a number nobody is looking at.

    So the depth lives on `GET /auto/queue`, which somebody asks for when they
    open the queue, and this says only the thing that costs nothing.

    None rather than False where the drainer is absent from the build: "there is
    nothing to drain with" and "the drainer is stopped" are different facts and
    the first one is not something to report as a state the button can change.
    """
    worker = _worker()
    if worker is None:
        return None
    try:
        return bool(worker.running)
    except Exception as exc:  # noqa: BLE001 -- a status must not fail on a flag
        logger.warning("Could not read the ingest drainer's state: %s", exc)
        return None


def _queue_note() -> str:
    """The drainer as a clause on the watcher's sentence. Free, and no depth in it.

    The depth is the number a person actually wants and it is not here on
    purpose -- see `_worker_running`. What is here is the fact that changed with
    this build: the drainer now goes on and off with the watcher, so a watcher
    that is running while the queue's worker is not is a half-started pipeline,
    and that is worth a sentence on the one screen somebody has open. The
    quantity is one route away and this says which.
    """
    running = _worker_running()
    if running is None:
        return ""
    if running:
        return "The ingest drainer is running; GET /auto/queue is what it has left to do."
    return ("The ingest drainer is not running, so anything queued is waiting. "
            "GET /auto/queue says how much.")


def current_status(message: str = "") -> WatcherStatus:
    """The live state plus the settings it is running under.

    The two together, because a screen showing "running" without the ceilings is
    showing half of what a person needs to decide whether to leave it running.
    """
    settings = get_settings()
    watcher = get_watcher()
    snapshot = watcher.state.snapshot()
    radius = getattr(watcher, "_radius", float(settings.auto_watcher_radius_m))
    # The buckets come off the running watcher's own copy, which is the
    # deployment's until a start laid this session's over it. Stopped, they are
    # the deployment's again -- what the next start would use if it sent none,
    # rather than what the last session happened to be started with.
    running_with = (watcher.settings or settings) if watcher.running else settings
    return WatcherStatus(
        **snapshot,
        radius_m=float(radius),
        candidate_same_dealer=int(running_with.candidate_same_dealer),
        candidate_nearest_date=int(running_with.candidate_nearest_date),
        candidate_nearest_place=int(running_with.candidate_nearest_place),
        candidate_nearest_match=int(running_with.candidate_nearest_match),
        candidate_max=int(running_with.candidate_max),
        poll_interval_s=float(settings.auto_watcher_poll_interval_s),
        max_neighbours=int(settings.auto_watcher_max_neighbours),
        max_embeds=int(settings.auto_watcher_max_embeds),
        max_cost_per_upload=float(settings.auto_watcher_max_cost_per_upload),
        max_session_usd=float(
            watcher.max_session_usd if watcher.running and watcher.max_session_usd is not None
            else settings.auto_watcher_max_session_usd
        ),
        account_type_id=watcher._account_kind(),
        account_type_title=_kind_title(settings),
        judging=bool(settings.auto_watcher_judge) and judge_enabled(settings),
        saving=record_db_enabled(settings),
        # The queue clause goes on whatever sentence was built -- the described
        # one and the ones the start and stop routes hand in -- because the
        # drainer now starts and stops with the watcher and "it is on" is only
        # half an answer if the second phase has a backlog behind it. It is
        # empty whenever knowing would cost a query; see `_queue_note`.
        message=_with_queue(message or _describe(snapshot, settings)),
    )


def _with_queue(sentence: str) -> str:
    """One sentence about the watcher, plus one about the queue if there is one."""
    note = _queue_note()
    return f"{sentence} {note}".strip() if note else sentence


# The account kinds, read once. `account_type_tbl` holds twelve rows and they do
# not change; re-reading them on every poll of a free status endpoint would put a
# join on somebody else's production MySQL thirty times a minute for a label.
_KIND_TITLES: Optional[Dict[int, str]] = None

# When the read below was last STARTED, and how long before it may start again.
# A failure is remembered exactly as a success is -- see `_kind_title`.
_KIND_TITLES_ASKED_AT: Optional[float] = None
KIND_TITLES_RETRY_S = 60.0


def _read_kind_titles() -> None:
    """Fill `_KIND_TITLES` off the visit database. Runs on a thread of its own.

    Never raises: the thread has nobody to raise to. A warning rather than the
    debug line this used to be, because it now happens once a minute at most and
    it is the only trace a deployment leaves of a visit database it cannot reach.
    """
    global _KIND_TITLES
    try:
        _KIND_TITLES = {
            kind.account_type_id: kind.account_title
            for kind in get_visit_db().dealer_types()
        }
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a status
        logger.warning("Could not read the account kinds: %s", exc)


def _kind_title(settings) -> Optional[str]:
    """The configured account kind in words, or None if it is not known yet.

    None rather than the id repeated as a string: a screen that cannot say
    "IHB OWNER" should say nothing rather than invent a name, and it already has
    the id beside it.

    Read off `dealer_types()`, which is itself narrowed to the configured kind --
    so the one row it returns is the one being asked about.

    **Never read here.** `current_status` is built inside `async def` routes, so
    whatever this function waits for the event loop waits for too -- and this
    used to open a connection to the visit database. With that database
    unreachable the connect held the loop for the whole DB_CONNECT_TIMEOUT,
    twenty seconds in which nothing was answered, `/v1/health` included; a
    failure was not remembered, so the next poll did it again; and the rail
    light polls every three seconds from every open tab. Measured on a container
    that could not reach the CRM: one `GET /auto/status` silenced `/v1/health`
    for twenty seconds, and one open console tab failed three health checks in a
    row -- which on ECS is a task being replaced, every six minutes, for a label.

    So the read goes to a thread and this answers from what is already known.
    The first status after a boot carries no title and the next one, two or
    three seconds later, does. Stamped BEFORE the thread starts and whether or
    not it succeeds, for the reason `AutoWatcher.refresh_source` is: one
    attempt per KIND_TITLES_RETRY_S, whatever the attempt returned.
    """
    global _KIND_TITLES_ASKED_AT
    wanted = get_watcher()._account_kind()
    if wanted <= 0:
        return None
    if _KIND_TITLES is None:
        now = time.monotonic()
        if _KIND_TITLES_ASKED_AT is None or now - _KIND_TITLES_ASKED_AT >= KIND_TITLES_RETRY_S:
            _KIND_TITLES_ASKED_AT = now
            threading.Thread(
                target=_read_kind_titles, name="account-kinds", daemon=True
            ).start()
        return None
    return _KIND_TITLES.get(wanted)


def _describe(snapshot: dict, settings) -> str:
    """One sentence about the state, in the words a reviewer would use.

    The running case says whether the source is quiet, and that is the whole
    reason this function is not two lines. A watcher that has found nothing
    because nothing has been filed and a watcher that has found nothing because
    it is broken produce the identical counters, and only the first is fine --
    so the sentence names the last time the CRM filed anything rather than
    leaving a reviewer to infer it from an unmoving zero.
    """
    if not snapshot["running"]:
        if snapshot["error"]:
            return f"Not watching. {snapshot['error']}"
        if snapshot["started_at"]:
            return (
                f"Stopped. It went through {snapshot['processed']} upload(s) this session and "
                f"spent ${snapshot['spent_usd']:.4f}."
            )
        return (
            "Not watching. Pressing start begins polling for new uploads and processing each one "
            "as it arrives; nothing is spent until one turns up."
        )

    decoy = snapshot.get("source") == "decoy"
    every = (
        f"the decoy table every {float(settings.auto_watcher_poll_interval_s):.0f}s"
        if decoy
        else f"every {float(settings.auto_watcher_poll_interval_s):.0f}s"
    )
    if snapshot.get("behind"):
        return (
            f"Working through a backlog: {count_behind(snapshot['behind'])} still to go. "
            f"{snapshot['processed']} done, {snapshot['flagged']} flagged, "
            f"${snapshot['spent_usd']:.4f} spent."
        )
    if snapshot["detected"]:
        return (
            f"Watching {every}. {snapshot['detected']} upload(s) picked up, "
            f"{snapshot['flagged']} flagged, ${snapshot['spent_usd']:.4f} spent."
        )
    # Nothing found yet, and this is where the two indistinguishable states get
    # told apart.
    if snapshot.get("source_newest_at"):
        if decoy:
            return (
                f"Watching {every}, and everything filed there has already been gone through. "
                f"The last decoy was filed {snapshot['source_newest_at']} — file another and it "
                f"is picked up on the next poll."
            )
        return (
            f"Watching {every}, and nothing has been filed yet. The last visit photograph the "
            f"CRM received was {snapshot['source_newest_at']} — until it receives another "
            f"there is nothing for this to do."
        )
    return f"Watching {every}. Nothing has come in yet."


def count_behind(behind: int) -> str:
    """A backlog as a number of uploads, or as "more than" past the batch.

    `behind` is a difference between two `dh_id`s and not a row count -- the
    rows between them include calls and account-created rows carrying no
    photograph -- so it is an upper bound and is worded as one.
    """
    return f"up to {int(behind):,} upload(s)"


SWITCH_KEYS = (
    "py-image-analysis.v1.queueIntakeEnabled",
    "py-image-analysis.v1.queueVerdictEnabled",
    "py-image-analysis.v1.queueStageEnabled",
)


def _switches_in_config_manager() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            "The watcher is no longer started or stopped from here. The three step queues "
            "are switched in config-manager: " + ", ".join(SWITCH_KEYS) + ". "
            "Set a key to true to run that queue and anything else to stop it; "
            "GET /api/v1/queues says where each one stands."
        ),
    )


@router.post("/start", status_code=status.HTTP_409_CONFLICT, tags=["Auto watch"])
async def start_watching():
    """Refused. The queues are switched in config-manager; the old watcher is gone.

    Answers 409 naming the three switch keys. It no longer starts anything, so the
    old inline watcher cannot run beside the feeder.
    """
    raise _switches_in_config_manager()


@router.post("/stop", status_code=status.HTTP_409_CONFLICT, tags=["Auto watch"])
async def stop_watching():
    """Refused for the same reason as `/start`: the switches live in config-manager."""
    raise _switches_in_config_manager()


def _queue_watcher_status() -> WatcherStatus:
    """`WatcherStatus` filled from the queues. Synchronous: call it from a thread.

    The console still reads this shape, so it is kept and mapped from the job
    store, the feeder and the workers. The mapping:

    * `running`         any queue switch is on
    * `source`          always `live`
    * `watermark`       the live feeder's position (`dh_id`)
    * `polls`           ticks summed over the three workers
    * `detected`        jobs outstanding: waiting + running + failed
    * `behind`          jobs waiting
    * `failed`          failed jobs
    * `spent_usd`       spent today (IST) across the three queues
    * `current_dh_id`   the `dh_id` of the job in hand, first queue that has one
    * `last_poll_at`    the feeder's latest poll
    * `error`           the first feeder or worker error, else empty
    * `doing`/`message` one line saying which queues are on and how deep they are
    * `processed`, `flagged`, `skipped`, `step*`, `started_at`, `stopped_at`,
      `last_upload_at`, `source_*`  neutral (0, null or empty): they have no meaning now

    The settings fields (radius, ceilings, buckets) keep the deployment's values.
    """
    base = current_status()
    snapshot = queues_snapshot()
    queues = snapshot["queues"]
    feeder = snapshot["feeder"]
    workers = worker_status()

    enabled = [step for step, one in queues.items() if one["switch"]["enabled"]]
    waiting = sum(one["waiting"] for one in queues.values())
    running = sum(one["running"] for one in queues.values())
    failed = sum(one["failed"] for one in queues.values())
    spent = sum(one["spent_today_inr"] for one in queues.values()) / INR_PER_USD
    current = next((one["current"] for one in queues.values() if one["current"]), None)

    live = feeder.get("live") or next(iter(feeder.values()), {})
    polls = [one.get("last_poll_at") for one in feeder.values() if one.get("last_poll_at")]
    errors = [one.get("last_error") for one in feeder.values() if one.get("last_error")]
    errors += [one.get("last_error") for one in workers.values() if one.get("last_error")]

    if enabled:
        doing = (
            f"Queues on: {', '.join(enabled)}. {waiting} waiting, {running} running, "
            f"{failed} failed."
        )
    else:
        doing = "All three queues are off. Switch them on in config-manager."
    return base.model_copy(update={
        "running": bool(enabled),
        "source": "live",
        "watermark": live.get("position"),
        "polls": sum(int(one.get("ticks") or 0) for one in workers.values()),
        "detected": waiting + running + failed,
        "processed": 0,
        "flagged": 0,
        "skipped": 0,
        "failed": failed,
        "behind": waiting,
        "spent_usd": round(spent, 4),
        "doing": doing,
        "step": "",
        "step_done": 0,
        "step_total": 0,
        "step_share": None,
        "current_dh_id": (current or {}).get("dh_id"),
        "last_poll_at": max(polls) if polls else None,
        "error": str(errors[0]) if errors else "",
        "message": doing,
    })


def safe_queue_status() -> WatcherStatus:
    """`_queue_watcher_status`, but never raises: the console polls this continuously.

    Any failure (record database, config-manager, a worker) is logged and answered
    as an idle status whose `error` carries a short message. This is what every
    `watcher` field in the API is built with, so the retired watcher's state never
    reaches a screen.
    """
    try:
        return _queue_watcher_status()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the queue status: %s", exc, exc_info=True)
        message = f"Queue status unavailable: {type(exc).__name__}"
        return WatcherStatus(running=False, doing=message, message=message, error=message)


@router.get(
    "/status",
    response_model=WatcherStatus,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def watcher_status():
    """The queues in the shape the console already reads. Free to poll.

    See `_queue_watcher_status` for what each field now means. Never fails: an unreadable
    queue answers 200 with an idle status and `error` set.
    """
    return await run_in_threadpool(safe_queue_status)


@router.get(
    "/runs",
    response_model=WatcherRunsResponse,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def watcher_runs(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    since: Optional[str] = Query(
        default=None,
        description="Only uploads detected at or after this timestamp -- which is how a screen "
                    "scopes itself to one watching session. The watcher is continuous, so "
                    "'this session's results' is a time span, and the span starts at the "
                    "`started_at` a start returned.",
    ),
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="done, no_circle, stopped or failed",
    ),
    fraud: Optional[str] = Query(
        default=None,
        description="The strongest fraud call found for the upload: fraud, suspected, "
                    "no_evidence or indeterminate. This is the worklist filter.",
    ),
    dealer_id: Optional[str] = Query(default=None),
):
    """What became of each upload, newest first.

    One row per upload rather than per verdict, because that is the unit anybody
    asks about: *what happened to the photograph that just came in*. The verdicts
    are in `image_comparisons` and `comparison_ids` is the join to them -- a row
    here carries the strongest of them as a summary so a worklist can be ordered
    and filtered without reading every verdict of every upload back first.

    A `no_circle` row is not a failure and not a finding: the visit had no GPS
    fix, or nothing else is filed near it. It is on the list because an upload
    that was looked at and could not be checked must be distinguishable from one
    that was never seen at all.

    With no record database configured this answers `saving: false` and an empty
    list rather than a 503 -- the watcher still works, it simply keeps nothing.
    """
    settings = get_settings()
    if not record_db_enabled(settings):
        return WatcherRunsResponse(
            limit=limit, offset=offset, status=status_filter, fraud=fraud,
            dealer_id=dealer_id, since=since, saving=False,
            watcher=await run_in_threadpool(safe_queue_status),
        )

    try:
        store = get_auto_run_store()
        rows = await run_in_threadpool(
            store.all, limit, offset, status_filter, fraud, dealer_id, since
        )
        total = await run_in_threadpool(
            store.count, status_filter, fraud, dealer_id, since
        )
        fraud_mix = await run_in_threadpool(store.fraud_mix, since)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    return WatcherRunsResponse(
        runs=[WatcherRun(**row) for row in rows],
        total=total,
        fraud_mix=fraud_mix,
        limit=limit,
        offset=offset,
        status=status_filter,
        fraud=fraud,
        dealer_id=dealer_id,
        since=since,
        saving=True,
        watcher=await run_in_threadpool(safe_queue_status),
    )

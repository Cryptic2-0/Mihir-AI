"""The auto watcher, started and stopped by request -- and the ingest drainer with it.

    POST /auto/start    begin watching `dealerhistory` for new uploads
    POST /auto/stop     stop, letting the upload in flight finish
    GET  /auto/status   what it is doing right now
    GET  /auto/runs     what became of each upload it picked up

    GET  /auto/queue                    the ingest queue: the page, the depth,
                                        and whether anything is draining it
    POST /auto/queue/drain              work a bounded number of rows off by
                                        hand, for when the watcher is off
    POST /auto/queue/{image_id}/requeue one errored row back into the line

**The last three are here because the drainer's lifetime is the watcher's.**
`POST /main/ingest` now answers as soon as the intake gate has decided and leaves
the embed and the fifty-eight-field probe to `image_ingest_queue`, drained by one
sequential background worker -- and that worker starts and stops with this
watcher rather than on a switch of its own. Two independent start buttons over
one rate-limited Gemini account is two ways to have half a pipeline running while
a screen says it is on, so there is one button and its controls sit together. See
INGEST_DEFER and INGEST_QUEUE_ENABLED in `app/config.py` for the split, and
`app/core/ingest_queue.py` for the table.

This is the one part of the service that spends money with nobody watching, and
the whole design of these routes follows from that:

* **It is never started at boot.** There is no `AUTO_WATCHER_ENABLED` that comes
  up running -- a deployment restarting itself into an unattended spend is
  exactly the failure this shape avoids. It runs because somebody pressed a
  button, and it stops when they press it again or when the process ends.
* **`GET /auto/status` is free and says the price.** The ceilings, the circle,
  and whether the model is being asked at all are all on the status, so a screen
  can show what a session will cost before it starts one.
* **The verdicts are not here.** Every pair the watcher judges is written to
  `image_comparisons` -- the same table, through the same function, that a
  reviewer pressing the button on Side by side writes to -- and comes back
  through `GET /compare`. What `GET /auto/runs` returns is the account of each
  *upload*: the circle round it, what filling that circle cost, and the
  `comparison_id`s to fetch its verdicts by.

See app/core/auto_watch.py for what one upload actually goes through, and
app/core/ingest_queue.py for what the drainer takes off the queue.
"""
import inspect
import logging
import threading
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.auto_watch import get_watcher
from app.core.auto_watch_record import get_auto_run_store
from app.core.ingest_queue import (
    STATE_RUNNING,
    STATE_WAITING,
    get_ingest_queue_store,
)
from app.core.judgement import judge_enabled
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import VisitDatabaseError, get_visit_db
from app.models.schemas import (
    IngestQueueDrained,
    IngestQueueItem,
    IngestQueueResponse,
    WatcherRun,
    WatcherRunsResponse,
    WatcherStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# What one queued photograph costs when the drainer gets to it: the embed plus
# the fifty-eight-field probe, measured at $0.002828 an image on live traffic,
# of which the vision output is about two thirds. Quoted in the drain route's
# description because that is where somebody reads a number before pressing a
# button, and a drain of 100 is therefore about $0.28 rather than free.
COST_PER_IMAGE_USD = 0.002828

# The most rows one hand-driven drain will take, however large a number is sent.
# 200 is about $0.57 at the figure above, and it is capped in the route for the
# same reason `start_watching` caps `backlog` at 500: an unbounded number in a
# form field is an unbounded bill, and a person who wants more can press it
# again and watch what the first one cost.
MAX_DRAIN = 200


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


@router.post(
    "/start",
    response_model=WatcherStatus,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def start_watching(
    radius_m: Optional[float] = Form(
        default=None,
        gt=0,
        description="The circle drawn round each new upload, in metres. Defaults to "
                    "AUTO_WATCHER_RADIUS_M (300). It is fixed for the whole session: a circle "
                    "that changed size halfway through would make two rows of one table mean "
                    "different things.",
    ),
    backlog: int = Form(
        default=0,
        ge=0,
        le=500,
        description="Start this many uploads BEHIND the newest one, so the watcher has work in "
                    "hand immediately instead of waiting for the next photograph to be filed. "
                    "This is what to send when the table has been quiet -- watching from now on "
                    "a silent table looks identical to a watcher that does not work. It is also "
                    "how a watcher restarted after an outage picks up what was filed while it "
                    "was off. **Each of these is a full upload at up to "
                    "`max_cost_per_upload`**, so 500 is not a small request; the ceiling is per "
                    "upload, not per session.",
    ),
    source: str = Form(
        default="live",
        description="Which table to poll for new uploads. `live` is the CRM's `dealerhistory`. "
                    "`decoy` is `decoy_uploads` -- the table this service owns and a person can "
                    "file a photograph into, which is the only way to make an upload arrive on "
                    "demand and therefore the only way to see this working on a quiet day. It "
                    "changes the poll and nothing else: the circle, the neighbours and every "
                    "visit row read for them still come from the real table.",
    ),
    candidate_same_dealer: Optional[int] = Form(
        default=None,
        ge=0,
        le=50,
        description="How many of this dealer's own recent visits one upload is judged against. "
                    "Defaults to CANDIDATE_SAME_DEALER (10).",
    ),
    candidate_nearest_date: Optional[int] = Form(
        default=None,
        ge=0,
        le=50,
        description="How many photographs filed closest in time to the upload it is judged "
                    "against. Defaults to CANDIDATE_NEAREST_DATE (10).",
    ),
    candidate_nearest_place: Optional[int] = Form(
        default=None,
        ge=0,
        le=50,
        description="How many of the circle's nearest photographs it is judged against. "
                    "Defaults to CANDIDATE_NEAREST_PLACE (10).",
    ),
    candidate_nearest_match: Optional[int] = Form(
        default=None,
        ge=0,
        le=50,
        description="How many photographs that merely LOOK like it -- nearest by vector, "
                    "wherever they were filed -- it is judged against. This is the bucket "
                    "that catches a reuse no geofence can see. Defaults to "
                    "CANDIDATE_NEAREST_MATCH (5).",
    ),
    max_session_usd: Optional[float] = Form(
        default=None,
        gt=0,
        description="The most this session may spend, in dollars, start to stop. Defaults to "
                    "AUTO_WATCHER_MAX_SESSION_USD (5). Capped at "
                    "AUTO_WATCHER_MAX_SESSION_USD_LIMIT (999). Each upload runs under whatever "
                    "is left of it, so the session cannot pass it; once nothing is left the "
                    "watcher stops itself, ingest drainer included, before the next upload.",
    ),
    from_start: bool = Form(
        default=False,
        description="Walk the whole table from the beginning instead of watching from now on. "
                    "**Consider what this asks for before sending it true:** `dealerhistory` "
                    "holds millions of rows and every one carrying a link is a circle to fill "
                    "in and judge. It overrides `backlog`. Watching from now on is the normal "
                    "use, and `backlog` is the answer to a quiet table.",
    ),
):
    """Begin watching, and start the ingest drainer with it. Idempotent.

    Starting a running watcher changes nothing.

    From the moment this returns, every visit selfie filed in `dealerhistory` is
    detected within one poll interval and run through the same four steps a
    reviewer runs by hand on Side by side: the circle round the photograph, an
    ingest of whatever the corpus is missing from it, a comparison against each
    neighbour, and a model judgement on each pair.

    **It also starts the one worker that drains `image_ingest_queue`**, which is
    the second half of every deferred `POST /main/ingest` -- the embed and the
    fifty-eight-field probe for photographs whose caller has already been
    answered and gone. That is a deliberate coupling and not a convenience:
    both loops spend money in the background against one rate-limited Gemini
    account, and two start switches would be two ways to have half the pipeline
    running while a screen says it is on. So this button turns both on, and the
    queue's own numbers are on `GET /auto/queue`.

    **This spends money without further confirmation**, which is why the ceilings
    are on the response: `max_cost_per_upload` bounds one upload's whole
    pipeline, and `max_neighbours` bounds how many judgements one upload can
    turn into. Nothing is spent on the watching until an upload actually arrives
    -- but the drainer starting with a backlog behind it spends about $0.002828 a
    photograph working through it, and that spending begins immediately. `depth`
    on `GET /auto/queue` is what to look at before pressing this after an outage.

    The watermark is taken here rather than inside the loop, so "from now on"
    means the moment of the request and not the moment the first poll happened
    to run.
    """
    watcher = get_watcher()
    if watcher.running:
        return current_status("Already watching; nothing changed.")

    settings = get_settings()
    limit = float(settings.auto_watcher_max_session_usd_limit)
    if max_session_usd is not None and max_session_usd > limit:
        raise HTTPException(
            status_code=400,
            detail=f"max_session_usd is at most ${limit:,.0f}; got ${max_session_usd:,.2f}.",
        )
    # Both sources need it. `decoy` only replaces the *poll*: the circle, the
    # candidates and the visit row behind each of them still come from
    # `dealerhistory`, so a watcher started on the decoy with no DB_HOST would
    # pick uploads up and record `no_circle` for every one of them.
    if not settings.db_host:
        raise HTTPException(
            status_code=400,
            detail="DB_HOST is not set, so there is no visit database to watch. "
                   "Set DB_HOST/DB_USER/DB_PASSWORD/DB_NAME in .env.",
        )
    wanted = (source or "live").strip().lower()
    if wanted == "decoy" and not record_db_enabled(settings):
        raise HTTPException(
            status_code=400,
            detail="RECORD_DB_HOST is not set, so there is no decoy table to watch. "
                   "It lives in uzi_image_analysis alongside the other records.",
        )

    try:
        await watcher.start(
            from_start=from_start,
            radius_m=radius_m,
            backlog=backlog,
            source=wanted,
            max_session_usd=max_session_usd,
            # Omitted fields are absent rather than zero, so a start that sends
            # none of them runs on the deployment's own numbers.
            candidates={
                "candidate_same_dealer": candidate_same_dealer,
                "candidate_nearest_date": candidate_nearest_date,
                "candidate_nearest_place": candidate_nearest_place,
                "candidate_nearest_match": candidate_nearest_match,
            },
        )
    except (VisitDatabaseError, RecordDatabaseError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    if from_start:
        where = "the beginning of the table"
    elif backlog:
        where = f"{backlog} upload(s) back"
    else:
        where = "now"
    table = "the decoy table" if wanted == "decoy" else "the visit table"
    return current_status(
        f"Watching {table} from {where}. Each new upload is compared against everything the "
        f"corpus holds within {get_watcher()._radius:.0f} m of it, and it stops itself at "
        f"${get_watcher().max_session_usd:,.2f} spent."
    )


@router.post(
    "/stop",
    response_model=WatcherStatus,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def stop_watching():
    """Stop watching, and stop the ingest drainer, letting both finish what they hold.

    Not a cancel. An upload halfway through has already paid for its embeddings,
    and stopping between those and the judgements would spend money and record
    nothing -- the one outcome worse than either finishing or never starting. So
    this waits for the current upload, up to two minutes, and only then gives up
    on it.

    **The drainer stops here too, and the queue does not go anywhere.** A row
    already claimed is left to finish, and every row still `waiting` stays
    exactly where it is, in `queued_at` order, until something drains it -- the
    next start, or `POST /auto/queue/drain` by hand. Nothing in the queue is lost
    or reset by stopping, which is the whole reason the work lives in a table
    rather than in a list in memory. A row whose worker was killed mid-photograph
    rather than stopped politely is a `running` row with nobody holding it, and
    the drainer releases those on its next start once they are older than
    INGEST_QUEUE_STALE_AFTER_S.

    Stopping does not undo anything. Every verdict reached is saved, and starting
    again picks up from the upload after the last one accounted for.
    """
    watcher = get_watcher()
    if not watcher.running:
        return current_status("It was not watching.")
    await watcher.stop()
    return current_status("Stopped. Everything it found is saved.")


@router.get(
    "/status",
    response_model=WatcherStatus,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def watcher_status():
    """What the watcher is doing right now, and what it would cost to leave it on.

    Free, and safe to poll. While a watcher is running this is process state and
    settings only. While one is stopped it also reads, at most every thirty
    seconds, when the CRM last filed a photograph -- one row off the primary key
    -- because that is the fact somebody needs *before* starting: on a table
    that has been quiet all day, watching from now on will sit and find nothing,
    and there is no way to tell that from a broken watcher by looking at zeroes.

    The ingest queue gets a clause on `message` when the drainer already knows
    its depth, and no query is added here to find out otherwise: `GET
    /auto/queue` is the route that counts the table, and it is asked for when
    somebody opens the queue rather than on every poll of this one.
    """
    await get_watcher().refresh_source()
    return current_status()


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
    await get_watcher().refresh_source()
    settings = get_settings()
    if not record_db_enabled(settings):
        return WatcherRunsResponse(
            limit=limit, offset=offset, status=status_filter, fraud=fraud,
            dealer_id=dealer_id, since=since, saving=False, watcher=current_status(),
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
        watcher=current_status(),
    )
# --- the ingest queue ---------------------------------------------------------
#
# **Declaration order is load-bearing below.** FastAPI matches routes in the
# order they are declared, so `/queue/drain` must be declared BEFORE
# `/queue/{image_id}/requeue` -- they are both two-segment POSTs under `/queue`
# and a path parameter declared first would swallow the literal, leaving a drain
# request trying to requeue a photograph called "drain". Nothing else in this
# module takes a path parameter, so the four older routes are unaffected either
# way; do not reorder these three.


@router.get(
    "/queue",
    response_model=IngestQueueResponse,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def ingest_queue(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    state: Optional[str] = Query(
        default=None,
        description="`waiting` for the line as the drainer will take it, oldest first. "
                    "`running`, `done` and `error` are a log and come back newest first -- "
                    "`error` being the one worth opening, since those are the photographs "
                    "nothing could ingest. Omit it for everything, newest first.",
    ),
):
    """The second phase of an ingest: what is waiting, and whether anything is draining it.

    `POST /main/ingest` answers as soon as the intake gate has decided -- one
    small model call, $0.000776 -- and the embed and the fifty-eight-field probe
    happen afterwards off this table. So this is the list of photographs whose
    caller has already been told `queued` and gone, and it is the only place the
    difference between "answered" and "in the corpus" is visible.

    **Read `depth`, `oldest` and `running` before the page.** The page is
    fifty rows of detail; those three are whether the thing is working. `depth`
    is waiting plus running across the WHOLE table, so no filter or small limit
    can make a backlog look shallow. `oldest` is when the longest-waiting
    photograph joined the line -- a depth of two hundred is fine if the oldest
    arrived ninety seconds ago and is a broken service if it arrived on Tuesday.
    And `running` false with a non-zero depth is the failure these numbers exist
    for: rows arriving and nothing taking them, which from the table alone is
    indistinguishable from a queue that is merely busy. The drainer starts and
    stops with the watcher, so that is usually the answer.

    With no record database configured this answers `saving: false` and an empty
    list rather than a 503 -- there is no queue table at all, which is a
    different fact from a queue with nothing in it, and INGEST_DEFER has nowhere
    to defer to.
    """
    settings = get_settings()
    # Process state, not a query: safe to read whether or not the record
    # database is there, and the honest answer on the empty response below.
    # False covers both "stopped" and "no drainer in this build", because the
    # field means "is anything draining this" and the answer to both is no.
    running = bool(_worker_running())
    if not record_db_enabled(settings):
        return IngestQueueResponse(
            limit=limit, offset=offset, state=state, running=running, saving=False,
        )

    try:
        store = get_ingest_queue_store()
        rows = await run_in_threadpool(store.all, limit, offset, state)
        counted = await run_in_threadpool(store.counts)
        oldest = await run_in_threadpool(store.oldest)
        total = await run_in_threadpool(store.count, state)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    # Waiting PLUS running, which is not what `store.depth()` returns -- that
    # counts only `waiting`, because it is a health number and a row being worked
    # on is not a backlog. Here the question is "how much is still to do", and a
    # photograph in the drainer's hands has not been done yet. Taken off `counts`
    # rather than asked for separately: it is the same two numbers one query has
    # already brought back.
    depth = int(counted.get(STATE_WAITING, 0)) + int(counted.get(STATE_RUNNING, 0))
    return IngestQueueResponse(
        items=[IngestQueueItem(**row) for row in rows],
        total=total,
        counts=counted,
        depth=depth,
        oldest=oldest,
        limit=limit,
        offset=offset,
        state=state,
        running=running,
        saving=True,
    )


@router.post(
    "/queue/drain",
    response_model=IngestQueueDrained,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def drain_queue(
    limit: int = Form(
        default=10,
        ge=1,
        le=MAX_DRAIN,
        description="How many photographs to work off, at most. **Each one is a full ingest "
                    "at about $0.002828** -- an embed plus the fifty-eight-field probe -- so "
                    "10 is about $0.03, 100 is about $0.28 and the ceiling of 200 is about "
                    "$0.57. Sequential, one image at a time, 20 to 60 seconds each on the "
                    "signage this corpus is full of, so a drain of 100 is also twenty minutes "
                    "of request. Press it again rather than sending a larger number.",
    ),
):
    """Work a bounded number of queued photographs off by hand.

    The drainer normally does this on its own and nobody asks. This is the answer
    when somebody asks anyway: after a restart left rows behind, or to watch one
    photograph go all the way through while the watcher is off, or because the
    queue has a backlog and starting the whole watcher is more than is wanted.

    **It spends money in the same request, and the number is on `limit` above.**
    About $0.002828 a photograph, so this is the one route here where the caller
    is billed for the wait as well as waiting for it. Nothing else in this
    service charges by the form field, which is why the cost is repeated in the
    field's own description rather than only here.

    Sequential and one at a time, like everything else: the drainer claims the
    oldest waiting row, fetches the bytes from its link or from the original kept
    in `image_intake_photos`, ingests them with the intake gate SKIPPED -- asking
    the door again would refuse a challenge-released photograph the moment it
    arrived -- and marks the row done or errored before claiming the next.

    **Meant for a drainer that is stopped.** It is safe to press while one is
    running -- `claim_next` locks the row it takes, so the two cannot be handed
    the same photograph -- but it is not sequential WITH it, and two ingests in
    flight against one rate-limited Gemini account is the thing the whole module
    exists not to do. `running` on `GET /auto/queue` is what to look at first; a
    429 is what it costs to ignore.

    `skipped` is not a failure and nothing was spent on it: a row past
    INGEST_QUEUE_MAX_ATTEMPTS, or one with neither a link nor a kept original to
    read bytes from. `failed` rows that have attempts left are still claimable,
    so a failure now is not necessarily a failure for good.
    """
    settings = get_settings()
    if not record_db_enabled(settings):
        raise HTTPException(
            status_code=400,
            detail="RECORD_DB_HOST is not set, so there is no ingest queue to drain. "
                   "It lives in uzi_image_analysis alongside the other records.",
        )
    if not settings.ingest_queue_enabled:
        # Said plainly rather than answered with a mysterious zero. Rows can be
        # sitting in the table from before the switch was turned off, and this is
        # the one route that could work them off -- but a deployment that has
        # said the second phase does not exist should not have it half running
        # from a button, and turning the switch back on is the honest fix.
        raise HTTPException(
            status_code=400,
            detail="INGEST_QUEUE_ENABLED is off, so the second phase of an ingest is switched "
                   "off entirely. Turn it on to drain what is queued.",
        )

    worker = _worker()
    drain = getattr(worker, "drain", None) if worker is not None else None
    if not callable(drain):
        raise HTTPException(
            status_code=503,
            detail="There is no ingest drainer in this build, so nothing can work the queue "
                   "off. GET /auto/queue still shows what is waiting.",
        )

    try:
        # `IngestQueueWorker.drain` is `async def` today and this awaits it. The
        # other branch is not decoration: a drain of 200 is twenty minutes of
        # sequential embedding, and if that method ever becomes a blocking one it
        # must go to the threadpool rather than onto the event loop, where it
        # would hold every other request in the process for the duration. The
        # branch costs one `iscoroutinefunction` and removes the way this fails.
        if inspect.iscoroutinefunction(drain):
            drained = await drain(limit)
        else:
            drained = await run_in_threadpool(drain, limit)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    return _as_drained(drained, limit)


def _as_drained(result: Any, limit: int) -> IngestQueueDrained:
    """Whatever the drainer returned, as the five counters and a sentence.

    A dict of the counters, or an object carrying them as attributes, or an
    `IngestQueueDrained` already -- all three are read the same way. The
    alternative is this route knowing the drainer's exact return type, which
    would make a change in that module a 500 here rather than a missing number.

    A drainer that returns nothing at all is reported as a drain of nothing with
    a message saying so, which is true and is better than a response full of
    zeroes that reads like a queue with nothing in it.
    """
    if isinstance(result, IngestQueueDrained):
        return result
    if result is None:
        return IngestQueueDrained(
            message="The drainer answered nothing, so what it did is not known. "
                    "GET /auto/queue is the table itself.",
        )

    def _read(field: str) -> Any:
        if isinstance(result, dict):
            return result.get(field)
        return getattr(result, field, None)

    counters = {}
    for field in ("drained", "succeeded", "failed", "skipped", "remaining"):
        value = _read(field)
        try:
            counters[field] = max(0, int(value))
        except (TypeError, ValueError):
            counters[field] = 0
    message = str(_read("message") or "").strip()
    if not message:
        spent = counters["succeeded"] * COST_PER_IMAGE_USD
        message = (
            f"Worked {counters['drained']} of up to {limit} photograph(s) off the queue: "
            f"{counters['succeeded']} ingested for about ${spent:.4f}, "
            f"{counters['failed']} failed, {counters['skipped']} passed over. "
            f"{counters['remaining']} still to do."
        )
    return IngestQueueDrained(message=message, **counters)


@router.post(
    "/queue/{image_id}/requeue",
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def requeue_one(image_id: str):
    """One finished row back into the line, at the back of it.

    For the two cases a person asks for by hand: a photograph whose ingest
    errored and is worth another go now that whatever broke has been fixed, and
    one marked `done` whose vector has since gone -- an emptied `image_vectors`, a
    wiped local mirror.

    **The back of the line and not the front.** `queued_at` moves to now, so a
    retry cannot jump the photographs that arrived while it was failing; those
    have a caller who was told `queued` and is still waiting to be right.
    `attempts` is deliberately kept, so the count of tries survives the retry and
    a drain can still give up on a photograph that will never work.

    A `waiting` row is already in the line and a `running` one is being worked on
    right now, so both are declined rather than reset under whoever holds them --
    the answer says `requeued: false` and `state` says which it found. Requeueing
    costs nothing by itself; the $0.002828 is spent when the drainer reaches it.
    """
    settings = get_settings()
    if not record_db_enabled(settings):
        raise HTTPException(
            status_code=400,
            detail="RECORD_DB_HOST is not set, so there is no ingest queue.",
        )
    key = str(image_id or "").strip()
    try:
        store = get_ingest_queue_store()
        before = await run_in_threadpool(store.get, key)
        if before is None:
            raise HTTPException(
                status_code=404, detail="Nothing is queued under that image_id."
            )
        requeued = await run_in_threadpool(store.requeue, key)
        after = await run_in_threadpool(store.get, key)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    found = (before or {}).get("state")
    if requeued:
        message = ("Back in the line, at the back of it. It was "
                   f"{found} and is waiting again.")
    elif found == STATE_RUNNING:
        message = "It is being ingested right now, so it was left alone."
    elif found == STATE_WAITING:
        message = "It is already waiting in the line, so nothing was changed."
    else:
        message = f"Nothing was changed; it is {found}."
    return {
        "requeued": bool(requeued),
        "image_id": key,
        "was": found,
        "state": (after or {}).get("state"),
        "attempts": (after or {}).get("attempts"),
        "message": message,
    }

"""The auto watcher, started and stopped by request.

    POST /auto/start    begin watching `dealerhistory` for new uploads
    POST /auto/stop     stop, letting the upload in flight finish
    GET  /auto/status   what it is doing right now
    GET  /auto/runs     what became of each upload it picked up

This is the one part of the service that spends money with nobody watching, and
the whole design of these four routes follows from that:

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

See app/core/auto_watch.py for what one upload actually goes through.
"""
import logging
from typing import Dict, Optional

from fastapi import APIRouter, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.auto_watch import get_watcher
from app.core.auto_watch_record import get_auto_run_store
from app.core.judgement import judge_enabled
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import VisitDatabaseError, get_visit_db
from app.models.schemas import WatcherRun, WatcherRunsResponse, WatcherStatus

logger = logging.getLogger(__name__)

router = APIRouter()


def current_status(message: str = "") -> WatcherStatus:
    """The live state plus the settings it is running under.

    The two together, because a screen showing "running" without the ceilings is
    showing half of what a person needs to decide whether to leave it running.
    """
    settings = get_settings()
    watcher = get_watcher()
    snapshot = watcher.state.snapshot()
    radius = getattr(watcher, "_radius", float(settings.auto_watcher_radius_m))
    return WatcherStatus(
        **snapshot,
        radius_m=float(radius),
        poll_interval_s=float(settings.auto_watcher_poll_interval_s),
        max_neighbours=int(settings.auto_watcher_max_neighbours),
        max_embeds=int(settings.auto_watcher_max_embeds),
        max_cost_per_upload=float(settings.auto_watcher_max_cost_per_upload),
        account_type_id=watcher._account_kind(),
        account_type_title=_kind_title(settings),
        judging=bool(settings.auto_watcher_judge) and judge_enabled(settings),
        saving=record_db_enabled(settings),
        message=message or _describe(snapshot, settings),
    )


# The account kinds, read once. `account_type_tbl` holds twelve rows and they do
# not change; re-reading them on every poll of a free status endpoint would put a
# join on somebody else's production MySQL thirty times a minute for a label.
_KIND_TITLES: Optional[Dict[int, str]] = None


def _kind_title(settings) -> Optional[str]:
    """The configured account kind in words, or None if it cannot be read.

    None rather than the id repeated as a string: a screen that cannot say
    "IHB OWNER" should say nothing rather than invent a name, and it already has
    the id beside it.

    Read off `dealer_types()`, which is itself narrowed to the configured kind --
    so the one row it returns is the one being asked about.
    """
    global _KIND_TITLES
    wanted = get_watcher()._account_kind()
    if wanted <= 0:
        return None
    if _KIND_TITLES is None:
        try:
            _KIND_TITLES = {
                kind.account_type_id: kind.account_title
                for kind in get_visit_db().dealer_types()
            }
        except Exception as exc:
            logger.debug("Could not read the account kinds: %s", exc)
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
    from_start: bool = Form(
        default=False,
        description="Walk the whole table from the beginning instead of watching from now on. "
                    "**Consider what this asks for before sending it true:** `dealerhistory` "
                    "holds millions of rows and every one carrying a link is a circle to fill "
                    "in and judge. It overrides `backlog`. Watching from now on is the normal "
                    "use, and `backlog` is the answer to a quiet table.",
    ),
):
    """Begin watching. Idempotent -- starting a running watcher changes nothing.

    From the moment this returns, every visit selfie filed in `dealerhistory` is
    detected within one poll interval and run through the same four steps a
    reviewer runs by hand on Side by side: the circle round the photograph, an
    ingest of whatever the corpus is missing from it, a comparison against each
    neighbour, and a model judgement on each pair.

    **This spends money without further confirmation**, which is why the ceilings
    are on the response: `max_cost_per_upload` bounds one upload's whole
    pipeline, and `max_neighbours` bounds how many judgements one upload can
    turn into. Nothing is spent until an upload actually arrives.

    The watermark is taken here rather than inside the loop, so "from now on"
    means the moment of the request and not the moment the first poll happened
    to run.
    """
    watcher = get_watcher()
    if watcher.running:
        return current_status("Already watching; nothing changed.")

    settings = get_settings()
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
            from_start=from_start, radius_m=radius_m, backlog=backlog, source=wanted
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
        f"corpus holds within {get_watcher()._radius:.0f} m of it."
    )


@router.post(
    "/stop",
    response_model=WatcherStatus,
    status_code=status.HTTP_200_OK,
    tags=["Auto watch"],
)
async def stop_watching():
    """Stop watching, letting the upload in flight finish first.

    Not a cancel. An upload halfway through has already paid for its embeddings,
    and stopping between those and the judgements would spend money and record
    nothing -- the one outcome worse than either finishing or never starting. So
    this waits for the current upload, up to two minutes, and only then gives up
    on it.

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

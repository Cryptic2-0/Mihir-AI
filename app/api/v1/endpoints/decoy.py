"""The decoy visit table: file an upload by hand, and the watcher picks it up.

    POST   /decoy/uploads        file one photograph link as if the CRM had
    GET    /decoy/uploads        every decoy filed, and what became of each
    DELETE /decoy/uploads/{id}   take one off the list
    DELETE /decoy/uploads        clear the table

**Why this exists.** The watcher is the one part of this service nobody can
demonstrate on demand. It polls `dealerhistory` for new visit photographs, and
`dealerhistory` belongs to the CRM -- this service holds `SELECT` on it and
nothing else, so there is no way to make an upload happen. On a quiet afternoon
the Auto watch screen sits on "waiting for the first upload", and from outside,
a watcher working perfectly and a watcher that is broken produce the identical
screen.

So: a table this service owns, shaped like `dealerhistory`'s, and a
`source=decoy` mode on the watcher that polls it instead. Filing a link here is
the closest thing to a field user logging a visit.

**Only the poll is decoyed.** The circle drawn round the photograph, the
neighbours picked to compare it against, the visit row behind each of them --
all of that still goes to the real MySQL. Which is the whole point: file a
**real** `selfieimage_s3` link and what follows is a real finding about a real
visit, reached by the same pipeline, saved to the same `image_comparisons` and
`auto_watcher_runs` as an upload the CRM filed itself. A decoy corpus would find
decoy neighbours and prove nothing.

**Filing one spends money.** Not at the moment of filing -- at the moment the
watcher reaches it, under the same per-upload ceiling every other upload runs
under. That is why `start` is a parameter and not an assumption: filing without
starting leaves the row waiting, and `GET /decoy/uploads` reports how many are.
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.auto import current_status
from app.config import get_settings
from app.core.auto_watch import get_watcher
from app.core.auto_watch_record import get_auto_run_store
from app.core.decoy_db import get_decoy_store
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import VisitDatabaseError, get_visit_db
from app.models.schemas import (
    DecoyFiled,
    DecoyUpload,
    DecoyUploadsResponse,
    WatcherRun,
)

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "Auto watch"

# The most decoys one page draws, and the most ids asked about in one go. This
# table is filed into by hand, a row at a time -- it holds dozens, not millions.
MAX_PAGE = 200


def _require_enabled(settings) -> None:
    """Both switches, with the reason each is off.

    Two separate 503s rather than one: `DECOY_ENABLED=false` is a deployment
    saying nobody may make the watcher spend on an upload of their choosing, and
    a missing `RECORD_DB_HOST` is a database that was never configured. They are
    fixed in different places.
    """
    if not getattr(settings, "decoy_enabled", True):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The decoy visit table is disabled. Set DECOY_ENABLED=true to turn it on.",
        )
    if not record_db_enabled(settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RECORD_DB_HOST is not set, so there is nowhere to file a decoy upload. "
                   "The table lives in uzi_image_analysis alongside the other records.",
        )


async def _lookup(url: str) -> Dict[str, Any]:
    """The `dealerhistory` row this link belongs to, as far as it can be read.

    A link on its own is not an upload. The watcher needs a dealer number to
    search around and a GPS fix to centre the circle on, and both are on the
    visit row the link came from -- so filing one reads that row rather than
    asking a person to copy seven fields out of a database by hand.

    Never raises. A link the CRM holds no row for is a real case (a photograph
    from somewhere else, a link typed with a typo), and so is a visit database
    that is unreachable; both leave the fields to whatever was typed, and the
    answer says which happened so the screen can be honest about it.
    """
    settings = get_settings()
    if not settings.db_host:
        return {"lookup": "skipped: DB_HOST is not set, so the visit table cannot be read"}
    try:
        found = await run_in_threadpool(get_visit_db().details_for_urls, [url])
    except VisitDatabaseError as exc:
        return {"lookup": f"failed: {exc}"}

    detail = found.get(url)
    if detail is None:
        return {"lookup": "missing"}
    return {
        "lookup": "found",
        "dealer_id": detail.dealer_id,
        "post_user": detail.post_user,
        "visit_date": detail.visit_date,
        "entry_timestamp": detail.entry_timestamp,
        "latitude": detail.latitude,
        "longitude": detail.longitude,
        "location": detail.location,
    }


def _with_runs(rows: List[Dict[str, Any]]) -> List[DecoyUpload]:
    """Each filed upload joined to what the watcher made of it.

    One query for the page rather than one per row. A row with no run has not
    been reached yet, and `run: null` says exactly that -- it is not the same as
    a run that concluded nothing.
    """
    try:
        runs = get_auto_run_store().many([row.get("dh_id") for row in rows])
    except RecordDatabaseError as exc:
        # The decoys themselves read fine; only the outcomes are missing. A page
        # of uploads with no verdicts on it is worth more than a 502.
        logger.warning("Could not read what became of the decoy uploads: %s", exc)
        runs = {}

    uploads: List[DecoyUpload] = []
    for row in rows:
        found = runs.get(row.get("dh_id"))
        uploads.append(DecoyUpload(**row, run=WatcherRun(**found) if found else None))
    return uploads


def _pending(store) -> tuple:
    """How many filed uploads have no run row, and the id of the last that has.

    Both come off the same read, because they are two halves of one question:
    what has the watcher not done yet, and where should it start to do it without
    re-running -- and re-paying for -- anything already accounted for.

    The watermark is the highest *processed* id, not a count backwards from the
    newest. Counting would be wrong the moment one upload was filed, run, and
    another filed behind it out of order.
    """
    ids = store.ids(MAX_PAGE)
    if not ids:
        return 0, None
    try:
        runs = get_auto_run_store().many(ids)
    except RecordDatabaseError:
        # Unknown rather than zero: reporting "nothing pending" because the run
        # table could not be read would tell somebody their upload was handled.
        return len(ids), None
    done = [number for number in ids if number in runs]
    return len(ids) - len(done), (max(done) if done else None)


@router.post("/uploads", response_model=DecoyFiled, status_code=status.HTTP_200_OK, tags=[TAG])
async def file_upload(
    url: str = Form(
        ...,
        description="The photograph. Use a real `dealerhistory.selfieimage_s3` link: the "
                    "pipeline looks it up, draws the circle where it was actually taken and "
                    "compares it against what is actually filed nearby. A link from anywhere "
                    "else is filable and will simply have no neighbours.",
    ),
    dealer_id: str = Form(
        "", description="Overrides what the lookup found. The number the circle is searched "
                        "around; without one there is nothing to search and the run is recorded "
                        "`no_circle`."
    ),
    latitude: Optional[float] = Form(
        None, description="Overrides the looked-up fix. The circle is centred here."
    ),
    longitude: Optional[float] = Form(None),
    visit_date: str = Form(""),
    post_user: str = Form(""),
    location: str = Form(""),
    note: str = Form("", description="Free text for whoever reads the list later"),
    lookup: bool = Form(
        True,
        description="Read the `dealerhistory` row this link belongs to and fill the visit "
                    "fields from it. One unindexed scan of 3.3M rows -- about four seconds, "
                    "cached afterwards. Anything typed above wins over what it finds.",
    ),
    start: bool = Form(
        True,
        description="Start the watcher on the decoy table if it is not already running, from "
                    "the last upload that was accounted for -- so everything filed and not yet "
                    "run is picked up and nothing is re-run. **This is what makes the request "
                    "spend money**, at up to `max_cost_per_upload` for this upload.",
    ),
    radius_m: Optional[float] = Form(
        None, gt=0, description="The circle, in metres, if this request starts the session. "
                                "Ignored when one is already running -- it is fixed for the "
                                "whole session."
    ),
):
    """File one photograph into the decoy table, as if the CRM had received it.

    Within one poll interval the watcher picks it up and runs the four steps of
    `app/core/auto_watch.py` against it: the circle centred on where the
    photograph was taken, an ingest of whatever the corpus is missing from that
    circle, a free cosine against every candidate, and one model verdict over the
    lot. The verdicts land in `image_comparisons` beside the hand-made ones and
    the account of the upload lands in `auto_watcher_runs`, exactly as a real
    upload's would -- the only thing that marks it as a decoy is the `dh_id`,
    which is at or above 900,000,000.

    **Filing does not spend; being watched does.** With `start=false` the row
    sits waiting and costs nothing until a watching session reaches it.

    Starting is skipped, with a message saying so, when the watcher is already
    running on the live table -- stopping the live watcher to run a decoy is a
    decision for the person, not for this route.
    """
    settings = get_settings()
    _require_enabled(settings)

    link = (url or "").strip()
    if not link:
        raise HTTPException(status_code=400, detail="Supply the link to the photograph")

    found: Dict[str, Any] = {"lookup": "skipped"}
    if lookup:
        found = await _lookup(link)

    def _pick(typed, looked_up):
        """Typed wins. A blank field is not an answer; it is an unanswered field."""
        if isinstance(typed, str):
            return typed.strip() or (looked_up or "")
        return typed if typed is not None else looked_up

    record = {
        "source_url": link,
        "dealer_id": _pick(dealer_id, found.get("dealer_id")),
        "post_user": _pick(post_user, found.get("post_user")),
        "visit_date": _pick(visit_date, found.get("visit_date")),
        "entry_timestamp": _pick("", found.get("entry_timestamp")),
        "latitude": _pick(latitude, found.get("latitude")),
        "longitude": _pick(longitude, found.get("longitude")),
        "location": _pick(location, found.get("location")),
        "note": note,
        # What the row is a demonstration *of*. `dealerhistory` only when the
        # lookup actually returned a row -- a link the CRM has no row for was
        # filled in by hand however the fields got there.
        "filled_from": "dealerhistory" if found.get("lookup") == "found" else "typed",
    }

    store = get_decoy_store()
    try:
        row = await run_in_threadpool(store.file, record)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    pending, watermark = await run_in_threadpool(_pending, store)

    # --- start it, if it is not already going -------------------------------
    watcher = get_watcher()
    started = False
    notes: List[str] = []
    if row.get("latitude") is None or row.get("longitude") is None:
        notes.append(
            "This upload carries no GPS fix, so there is no place to draw a circle around it "
            "and the watcher will record it as `no_circle`. Type a latitude and longitude, or "
            "file a link whose visit was logged with one."
        )
    if not (row.get("dealer_id") or "").strip():
        notes.append(
            "No dealer number, so no area can be searched. The lookup found no `dealerhistory` "
            "row for this link -- type the number if you know it."
        )

    if start:
        if watcher.running and watcher.state.source == "decoy":
            notes.append(
                f"Already watching the decoy table; this will be picked up within "
                f"{float(settings.auto_watcher_poll_interval_s):.0f}s."
            )
        elif watcher.running:
            notes.append(
                "The watcher is running on the live CRM table, so this was filed but nothing "
                "will pick it up. Stop it first, then file again or press start on the decoy."
            )
        else:
            try:
                await watcher.start(
                    source="decoy",
                    radius_m=radius_m,
                    # Everything filed and not yet accounted for, and nothing
                    # else. See `_pending` on why an id rather than a count.
                    start_at=watermark or 0,
                )
                started = True
                notes.append(
                    f"Watching the decoy table from upload {watermark or 0}. "
                    f"{pending} upload(s) to go through, at up to "
                    f"${float(settings.auto_watcher_max_cost_per_upload):.2f} each."
                )
            except (VisitDatabaseError, RecordDatabaseError) as exc:
                notes.append(f"Filed, but the watcher would not start: {exc}")
    else:
        notes.append(
            f"Filed and left waiting -- nothing is spent until a watching session reaches it. "
            f"{pending} upload(s) pending."
        )

    lookup_said = {
        "found": "The visit fields were read off the real `dealerhistory` row.",
        "missing": "The CRM holds no row for this link, so only what was typed was filed.",
        "skipped": "The lookup was skipped; only what was typed was filed.",
    }.get(found.get("lookup", ""), f"The lookup could not run: {found.get('lookup')}")

    return DecoyFiled(
        upload=DecoyUpload(**row),
        started=started,
        pending=pending,
        lookup=str(found.get("lookup") or ""),
        message=" ".join([f"Filed as upload {row['dh_id']}.", lookup_said] + notes),
        watcher=current_status(),
    )


@router.get("/uploads", response_model=DecoyUploadsResponse, tags=[TAG])
async def list_uploads(
    limit: int = Query(50, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
):
    """Every decoy filed, newest first, each joined to what became of it.

    `run` is null while an upload is still waiting for the watcher to reach it,
    and that is a state worth showing: it is the difference between "not looked
    at yet" and "looked at and found nothing", which are the same blank cell on
    a screen that does not distinguish them.
    """
    settings = get_settings()
    if not getattr(settings, "decoy_enabled", True):
        return DecoyUploadsResponse(
            enabled=False, limit=limit, offset=offset, watcher=current_status(),
            message="The decoy visit table is disabled. Set DECOY_ENABLED=true to turn it on.",
        )
    if not record_db_enabled(settings):
        return DecoyUploadsResponse(
            enabled=True, saving=False, limit=limit, offset=offset, watcher=current_status(),
            message="RECORD_DB_HOST is not set, so there is nowhere to file a decoy upload.",
        )

    store = get_decoy_store()
    try:
        rows = await run_in_threadpool(store.all, limit, offset)
        total = await run_in_threadpool(store.count)
        uploads = await run_in_threadpool(_with_runs, rows)
        pending, _ = await run_in_threadpool(_pending, store)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    return DecoyUploadsResponse(
        uploads=uploads,
        total=total,
        pending=pending,
        limit=limit,
        offset=offset,
        watcher=current_status(),
    )


@router.delete("/uploads/{dh_id}", response_model=DecoyUploadsResponse, tags=[TAG])
async def remove_upload(dh_id: int):
    """Take one decoy off the list.

    It does not undo anything. An upload the watcher already went through keeps
    its `auto_watcher_runs` row and its verdicts in `image_comparisons` -- those
    are findings about a real photograph, reached the same way as any other, and
    removing the decoy that prompted them would not make them less true.
    """
    settings = get_settings()
    _require_enabled(settings)
    try:
        removed = await run_in_threadpool(get_decoy_store().remove, dh_id)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not removed:
        raise HTTPException(status_code=404, detail=f"No decoy upload {dh_id}")
    return await list_uploads(limit=50, offset=0)


@router.delete("/uploads", response_model=DecoyUploadsResponse, tags=[TAG])
async def clear_uploads():
    """Empty the decoy table. The verdicts it produced stay where they are.

    Ids do not restart afterwards -- see `DecoyStore.clear`. A cleared table that
    numbered from the floor again would hand a fresh decoy the id of one whose
    run row is still there, and the new run would silently replace the old
    account of an upload nobody had finished reading.
    """
    settings = get_settings()
    _require_enabled(settings)
    try:
        await run_in_threadpool(get_decoy_store().clear)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return await list_uploads(limit=50, offset=0)

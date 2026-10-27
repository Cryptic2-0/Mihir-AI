"""The decoy visit table: file an upload by hand, and the step queues pick it up.

    POST   /decoy/crm            file a photograph INTO THE CRM as a real visit --
                                 what the Decoy screen does (app/core/decoy_crm.py)
    GET    /decoy/crm            those, newest first, with what the queues made of each
    GET    /decoy/crm/{id}/photo the photograph: the link the CRM row carries
    DELETE /decoy/crm/{id}       take one back out of the CRM

    POST   /decoy/uploads        file one photograph link as if the CRM had
    GET    /decoy/uploads        every decoy filed, and what became of each
    DELETE /decoy/uploads/{id}   take one off the list
    DELETE /decoy/uploads        clear the table
    GET    /decoy/ihbs           the ten decoy IHBs (account and place)
    GET    /decoy/employees      the ten decoy employees
    POST   /decoy/{ihbs|employees}         save one; DELETE .../{id} removes it
    GET    /decoy/{ihbs|employees}/suggest/{key}  fill one in from the CRM
    GET    /decoy/real/{ihbs|employees}?q=        a real IHB or field employee
                                                   to file as, from the visit index

**Why this exists.** The feeder is the one part of this service nobody can
demonstrate on demand. It polls `dealerhistory` for new visit photographs, and
`dealerhistory` belongs to the CRM -- this service holds `SELECT` on it and
nothing else, so there is no way to make an upload happen. On a quiet afternoon
the queues sit empty, and from outside, a pipeline working perfectly and one
that is broken look the same.

So: a table this service owns, shaped like `dealerhistory`'s, which the feeder
reads beside the CRM's (`app/core/feeder.py`) and turns into intake jobs.
Filing a link here is the closest thing to a field user logging a visit.

**Only the arrival is decoyed.** The circle drawn round the photograph, the
neighbours picked to compare it against, the visit row behind each of them --
all of that still goes to the real MySQL. Which is the whole point: file a
**real** `selfieimage_s3` link and what follows is a real finding about a real
visit, reached by the same pipeline and saved to the same `image_comparisons`
and `image_verdicts` as an upload the CRM filed itself. A decoy corpus would
find decoy neighbours and prove nothing.

**Filing spends nothing; the queues do.** Each step queue spends as it reaches
the job, under its own daily cap, and only while its switch in config-manager
is on. There is nothing to start: the `start` field is accepted and ignored.
"""
import logging
from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.auto import safe_queue_status
from app.config import get_settings
from app.core.auto_watch_record import get_auto_run_store
from app.core.decoy_crm import DecoyCrmError, get_decoy_crm_store
from app.core.decoy_db import get_decoy_store, photo_url
from app.core.decoy_presets import (
    MAX_FOUND,
    MAX_PRESETS,
    DecoyEmployeeStore,
    DecoyIhbStore,
    DecoyPresetsFull,
    search_real_employees,
    search_real_ihbs,
    suggest_employee,
    suggest_ihb,
)
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import VisitDatabaseError, get_visit_db
from app.models.schemas import (
    DecoyCrmFiled,
    DecoyCrmOutcome,
    DecoyCrmUpload,
    DecoyCrmUploadsResponse,
    DecoyEmployee,
    DecoyEmployeeIn,
    DecoyEmployeesResponse,
    DecoyFiled,
    DecoyIhb,
    DecoyIhbIn,
    DecoyIhbsResponse,
    DecoyRealEmployee,
    DecoyRealEmployeesResponse,
    DecoyRealIhb,
    DecoyRealIhbsResponse,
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


# What a forced upload borrows when it was filed without a place of its own.
# Derived once per process: finding it reads the CRM's visit table, which is the
# ~4s unindexed scan every other lookup here pays, and the answer does not change
# between one filing and the next.
_STAND_IN: Dict[str, Any] = {}


def _stand_in() -> Dict[str, Any]:
    """A real dealer and a real fix for an upload that arrived without either.

    **A photograph off a phone has no visit behind it.** It carries no dealer
    number and no GPS, and the watcher needs both -- a number to search around
    and a fix to centre the circle on -- or it records `no_circle` and stops
    before anything is compared. Asking somebody to paste a dealer number and two
    coordinates before they can try a photograph is the friction that made this
    feature unusable.

    So a forced upload borrows them, and it borrows REAL ones: the account of the
    most recently compared pair, and the coordinates of the visit its photograph
    came from. That matters more than it sounds. A made-up fix in the middle of
    the sea draws a circle round nothing, every candidate list comes back empty,
    and the run says `done` having compared the photograph against absolutely
    nothing -- which looks like a working pipeline and proves less than a failure
    would. Borrowing a place where visits actually are is what makes the check
    real: the photograph is set against what is genuinely filed nearby.

    Empty when the corpus holds nothing to borrow from, and the caller says so on
    the row rather than inventing a coordinate.

    **Three sources, and the order is the whole point.** Forced uploads all go to
    ONE place, so that a sequence of them is evidence about one site rather than a
    series of unrelated demonstrations -- the same circle, the same real
    neighbours, and each new one set against the ones already filed there.

      `settings`  DECOY_HOME_DEALER_ID + the two coordinates. An explicit choice,
                  and it wins outright.
      `decoy`     the place the earliest forced upload was filed at, read back
                  off the table. This is what makes the set self-establishing:
                  nothing to configure, and it survives a restart because the row
                  does.
      `borrowed`  a real dealer with a real fix off the most recent comparisons.
                  Only when neither of the above has an answer -- and that first
                  borrow becomes the `decoy` answer above from then on, which is
                  what stops the drift.

    The memo is still per-process, but it no longer decides anything: every source
    above is stable, so re-reading them would give the same answer.
    """
    if _STAND_IN:
        return _STAND_IN

    settings = get_settings()
    number = str(getattr(settings, "decoy_home_dealer_id", "") or "").strip()
    latitude = getattr(settings, "decoy_home_latitude", None)
    longitude = getattr(settings, "decoy_home_longitude", None)
    # Both halves or neither: a number without a fix draws a circle round nothing,
    # and a fix without a number has no account to search.
    if number and latitude is not None and longitude is not None:
        _STAND_IN.update({
            "dealer_id": number,
            "latitude": float(latitude),
            "longitude": float(longitude),
            "location": str(getattr(settings, "decoy_home_location", "") or ""),
            "source": "settings",
        })
        logger.info(
            "Forced decoy uploads are pinned by DECOY_HOME_* to dealer %s at %.5f, %.5f",
            number, float(latitude), float(longitude),
        )
        return _STAND_IN

    # The place the set already established for itself.
    try:
        established = get_decoy_store().home()
    except Exception as exc:  # noqa: BLE001 -- a default must not fail a filing
        logger.warning("Could not read the established decoy home: %s", exc)
        established = {}
    if established:
        _STAND_IN.update({**established, "source": "decoy"})
        logger.info(
            "Forced decoy uploads join the set at dealer %s (from decoy %s)",
            established.get("dealer_id"), established.get("from_dh_id"),
        )
        return _STAND_IN

    try:
        from app.core.comparison_record import get_comparison_record_store

        rows = get_comparison_record_store().db.select(
            "SELECT dealer_id, left_url FROM image_comparisons "
            "WHERE dealer_id IS NOT NULL AND TRIM(dealer_id) <> '' "
            "ORDER BY compared_at DESC LIMIT 25"
        )
    except Exception as exc:  # noqa: BLE001 -- a default must not fail a filing
        logger.warning("Could not choose a stand-in dealer for forced uploads: %s", exc)
        return {}

    for row in rows:
        link = str(row.get("left_url") or "").strip()
        number = str(row.get("dealer_id") or "").strip()
        if not link or not number:
            continue
        try:
            detail = get_visit_db().details_for_urls([link]).get(link)
        except VisitDatabaseError as exc:
            logger.warning("Could not read the stand-in visit: %s", exc)
            return {}
        # Only one with a fix will do: the fix is the whole reason for borrowing.
        if detail is not None and detail.has_fix:
            _STAND_IN.update({
                "dealer_id": number,
                "latitude": detail.latitude,
                "longitude": detail.longitude,
                "post_user": detail.post_user,
                "visit_date": detail.visit_date,
                "location": detail.location,
                # The first forced upload filed here fixes the place for every
                # later one, through `DecoyStore.home`. So this branch runs once
                # in the life of an install and never again.
                "source": "borrowed",
            })
            logger.info(
                "Forced decoy uploads will stand in dealer %s at %.5f, %.5f",
                number, float(detail.latitude), float(detail.longitude),
            )
            return _STAND_IN
    return {}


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
        "",
        description="The photograph. Use a real `dealerhistory.selfieimage_s3` link: the "
                    "pipeline looks it up, draws the circle where it was actually taken and "
                    "compares it against what is actually filed nearby. A link from anywhere "
                    "else is filable and will simply have no neighbours.",
    ),
    dealer_id: str = Form(
        "", description="Overrides what the lookup found. The number the circle is searched "
                        "around; without one there is nothing to search and no circle is drawn."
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
        description="Accepted and ignored. The step queues are switched in config-manager; "
                    "filing only writes the row, and the queues spend when they reach it.",
    ),
    radius_m: Optional[float] = Form(
        None, gt=0, description="The circle, in metres, if this request starts the session. "
                                "Ignored when one is already running -- it is fixed for the "
                                "whole session."
    ),
    force: bool = Form(
        False,
        description="Run this upload whatever account it is on. The watcher narrows the CRM's "
                    "uploads to one kind of account before it spends anything; a row filed by "
                    "hand is not that flood, and this says so for this upload and its "
                    "neighbours. Without it an upload on an account of another kind -- or on "
                    "one `dealer_master` has no row for at all -- is skipped in silence.",
    ),
    file: Optional[UploadFile] = File(
        None,
        description="The photograph itself, instead of a link. Use this for an image that is "
                    "not in the CRM's S3 bucket -- one off a phone, or a test shot. It is "
                    "stored on the row and the pipeline reads it from there, so nothing has to "
                    "be publicly reachable. A file with no `dealer_id` and no coordinates has "
                    "no circle to draw, so give both if you want it compared against anything.",
    ),
):
    """File one photograph into the decoy table, as if the CRM had received it.

    Within one poll interval the feeder adds an intake job for it, and the step
    queues take it from there: the door and the description, then the verdict --
    the circle centred on where the photograph was taken, the candidates, the
    copy checks and one model verdict -- then the stage reading. The verdicts land
    in `image_comparisons` beside the hand-made ones, exactly as a real upload's
    would; the only thing that marks it as a decoy is the `dh_id`, which is at or
    above 900,000,000.

    **Filing does not spend; the queues do**, each under its own daily cap and
    only while its switch in config-manager is on. `start` is ignored.
    """
    settings = get_settings()
    _require_enabled(settings)

    link = (url or "").strip()
    photo: Optional[bytes] = None
    photo_mime = ""
    if file is not None and (file.filename or "").strip():
        try:
            photo = await read_upload(file)
            validate_image(photo)
        except UploadValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        photo_mime = (file.content_type or "").split(";")[0].strip() or "image/jpeg"
    if not link and photo is None:
        raise HTTPException(
            status_code=400,
            detail="Supply the link to the photograph, or the photograph itself",
        )

    # Only a link can be looked up. A file has no row in `dealerhistory` to read
    # a dealer and a fix off, which is why both are worth typing beside it.
    found: Dict[str, Any] = {"lookup": "skipped"}
    if lookup and link:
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
        "force": force,
        "photo": photo,
        "photo_mime": photo_mime,
    }

    # --- a forced upload is filed at the set's own place ---------------------
    #
    # **Typed beats the home, and the home beats the lookup.** That middle step is
    # the point of forcing: without it a forced upload whose link HAS a real
    # `dealerhistory` row keeps that row's place, and forced uploads scatter
    # across the country again -- which is exactly what stops a sequence of them
    # being evidence about one site.
    #
    # A value somebody TYPED still wins, because overriding an answer a person
    # gave would quietly check a different site from the one they asked about. So
    # the pin is a default for forced uploads, not a cage.
    typed = {
        "dealer_id": (dealer_id or "").strip(),
        "latitude": latitude,
        "longitude": longitude,
        "post_user": (post_user or "").strip(),
        "visit_date": (visit_date or "").strip(),
        "location": (location or "").strip(),
    }
    borrowed: List[str] = []
    if force:
        stand_in = await run_in_threadpool(_stand_in)
        # **The place is borrowed; the date is not.** `visit_date` used to be in
        # this list, and the home's date is the date of the one visit the place
        # was first borrowed from -- so every forced upload since was stamped
        # 2026-08-31, including the ones filed in October. Two forced uploads
        # then never had two dates between them, which is what the progress
        # reading subtracts over, and each sat a fixed two days after the
        # dealer's own last visit however long ago that had become.
        for field in ("dealer_id", "latitude", "longitude", "post_user", "location"):
            if stand_in.get(field) in (None, ""):
                continue
            if typed.get(field) not in (None, ""):
                continue  # somebody said otherwise, and they win
            if record.get(field) == stand_in[field]:
                continue  # already there; nothing was overridden
            record[field] = stand_in[field]
            borrowed.append(field)
        if borrowed:
            # Said on the row, not only in the reply. `filled_from` is what the
            # screen reads to know whether a demonstration was against a real
            # visit; a borrowed place is a third answer and reading it as either
            # of the other two would overstate what the run proves.
            record["filled_from"] = "decoy"
        # A photograph off a phone has no visit behind it, so it is a visit
        # logged now -- which is what the CRM would have written had it received
        # this upload itself. A date somebody typed, or one read off the link's
        # own `dealerhistory` row, is a fact about the photograph and stands.
        if not record["visit_date"]:
            record["visit_date"] = date.today().isoformat()

    store = get_decoy_store()
    try:
        row = await run_in_threadpool(store.file, record)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    pending, watermark = await run_in_threadpool(_pending, store)

    # --- what the filing means, said on the answer -----------------------------
    started = False
    notes: List[str] = []
    if row.get("latitude") is None or row.get("longitude") is None:
        notes.append(
            "This upload carries no GPS fix, so there is no place to draw a circle around it: "
            "the verdict compares it only against what the other searches find, and says "
            "so. Type a latitude and longitude, or file a link whose visit was logged with one."
        )
    if not (row.get("dealer_id") or "").strip():
        notes.append(
            "No dealer number, so no area can be searched. The lookup found no `dealerhistory` "
            "row for this link -- type the number if you know it."
        )
    if photo is not None:
        notes.append(
            f"Filed as a file, not a link, so it is stored on the row and read from there "
            f"as {row['source_url']}."
        )
    if force:
        notes.append("Forced: the account filter is waived for this upload and its neighbours.")
    if borrowed:
        where = {
            "settings": "the place DECOY_HOME_* pins forced uploads to",
            "decoy": "the place this set of forced uploads was established at",
            "borrowed": "a real account with real visits nearby, borrowed for the first time",
        }.get(stand_in.get("source", ""), "a real account with real visits nearby")
        notes.append(
            f"Filed at dealer {record['dealer_id']}'s place -- {where}. Every forced upload "
            f"goes to the same spot, so this photograph is compared against the same real "
            f"neighbours as the ones filed before it, and against those uploads themselves. "
            f"Set from the lookup or by hand: {', '.join(borrowed[:4])}."
        )
    elif force and not (row.get("dealer_id") or "").strip():
        notes.append(
            "Forced, but nothing could be borrowed: no saved comparison carries a dealer with "
            "a GPS fix, so there is still no circle to draw. Type a dealer number and a fix."
        )

    # The old inline watcher is retired: filing writes the row and nothing else.
    # The feeder polls the decoy table and adds intake jobs, so the photograph is
    # processed once the queue switches are on. `start` is accepted and ignored.
    notes.append(
        f"Filed. The step queues pick it up and process it when their switches are on "
        f"(config-manager); {pending} upload(s) pending."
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
        watcher=await run_in_threadpool(safe_queue_status),
    )


@router.get("/uploads/{dh_id}/photo", tags=[TAG])
async def upload_photo(dh_id: int):
    """The photograph of a decoy filed as a file.

    For the screen. The pipeline does not come through here -- it reads the same
    bytes straight out of the row, because fetching them over HTTP would mean
    this service calling itself on loopback, which `image_fetch` refuses on
    purpose. See `app/core/decoy_db.py`.
    """
    settings = get_settings()
    _require_enabled(settings)
    try:
        data, mime = await run_in_threadpool(get_decoy_store().photo, dh_id)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not data:
        raise HTTPException(
            status_code=404,
            detail=f"Decoy upload {dh_id} has no stored photograph -- it was filed as a link.",
        )
    # Immutable: a decoy row's photograph is written once when it is filed and
    # never rewritten, so the browser may keep it for as long as it likes.
    return Response(
        content=data,
        media_type=mime or "image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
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
            enabled=False, limit=limit, offset=offset, watcher=await run_in_threadpool(safe_queue_status),
            message="The decoy visit table is disabled. Set DECOY_ENABLED=true to turn it on.",
        )
    if not record_db_enabled(settings):
        return DecoyUploadsResponse(
            enabled=True, saving=False, limit=limit, offset=offset, watcher=await run_in_threadpool(safe_queue_status),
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
        watcher=await run_in_threadpool(safe_queue_status),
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



# --- the ten decoy employees and the ten decoy IHBs ---------------------------------
#
# What a decoy is filed by and under (app/core/decoy_presets.py). The screen sends
# the chosen ones with the upload as typed values, so they beat both the link's
# visit row and the home site.


def _presets_call(fn, *args):
    """Run a preset store call off the loop, as the HTTP answer it deserves."""
    try:
        return fn(*args)
    except (DecoyPresetsFull, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.get("/ihbs", response_model=DecoyIhbsResponse, tags=[TAG])
async def list_ihbs():
    _require_enabled(get_settings())
    rows = await run_in_threadpool(_presets_call, DecoyIhbStore().all)
    return DecoyIhbsResponse(ihbs=[DecoyIhb(**row) for row in rows], max=MAX_PRESETS)


@router.post("/ihbs", response_model=DecoyIhb, tags=[TAG])
async def add_ihb(ihb: DecoyIhbIn):
    _require_enabled(get_settings())
    saved = await run_in_threadpool(_presets_call, DecoyIhbStore().add, ihb.dealer_id, ihb.name,
                                    ihb.latitude, ihb.longitude, ihb.location)
    return DecoyIhb(**saved)


@router.delete("/ihbs/{ihb_id}", response_model=DecoyIhbsResponse, tags=[TAG])
async def remove_ihb(ihb_id: int):
    _require_enabled(get_settings())
    store = DecoyIhbStore()
    if not await run_in_threadpool(_presets_call, store.remove, ihb_id):
        raise HTTPException(status_code=404, detail="No decoy IHB with that id.")
    rows = await run_in_threadpool(_presets_call, store.all)
    return DecoyIhbsResponse(ihbs=[DecoyIhb(**row) for row in rows], max=MAX_PRESETS)


@router.get("/ihbs/suggest/{dealer_id}", response_model=DecoyIhbIn, tags=[TAG])
async def suggest_one_ihb(dealer_id: str):
    """A real IHB's place from its latest visit, and its name, to fill the form."""
    _require_enabled(get_settings())
    found = await run_in_threadpool(_presets_call, suggest_ihb, dealer_id)
    if found is None:
        raise HTTPException(status_code=404,
                            detail="No visit of that IHB since the date floor; type its place.")
    return DecoyIhbIn(**found)


@router.get("/employees", response_model=DecoyEmployeesResponse, tags=[TAG])
async def list_employees():
    _require_enabled(get_settings())
    rows = await run_in_threadpool(_presets_call, DecoyEmployeeStore().all)
    return DecoyEmployeesResponse(employees=[DecoyEmployee(**row) for row in rows], max=MAX_PRESETS)


@router.post("/employees", response_model=DecoyEmployee, tags=[TAG])
async def add_employee(employee: DecoyEmployeeIn):
    _require_enabled(get_settings())
    saved = await run_in_threadpool(_presets_call, DecoyEmployeeStore().add,
                                    employee.post_user, employee.name)
    return DecoyEmployee(**saved)


@router.delete("/employees/{employee_id}", response_model=DecoyEmployeesResponse, tags=[TAG])
async def remove_employee(employee_id: int):
    _require_enabled(get_settings())
    store = DecoyEmployeeStore()
    if not await run_in_threadpool(_presets_call, store.remove, employee_id):
        raise HTTPException(status_code=404, detail="No decoy employee with that id.")
    rows = await run_in_threadpool(_presets_call, store.all)
    return DecoyEmployeesResponse(employees=[DecoyEmployee(**row) for row in rows], max=MAX_PRESETS)


@router.get("/employees/suggest/{post_user}", response_model=DecoyEmployeeIn, tags=[TAG])
async def suggest_one_employee(post_user: str):
    """A real employee's name from the CRM directory, to fill the form."""
    _require_enabled(get_settings())
    found = await run_in_threadpool(_presets_call, suggest_employee, post_user)
    if found is None:
        raise HTTPException(status_code=404, detail="No employee of that id in the CRM directory.")
    return DecoyEmployeeIn(**found)


# --- or a real one ------------------------------------------------------------------
#
# Not saved anywhere: the screen sends the chosen account or employee with the upload
# as typed values, exactly as it does a decoy one, and the decoy is then filed as one
# of theirs -- compared against their real history.

_REAL_Q = Query(..., min_length=1, max_length=120,
                description="All digits: a number matched as a prefix. Otherwise part of a name.")


@router.get("/real/ihbs", response_model=DecoyRealIhbsResponse, tags=[TAG])
async def find_real_ihbs(q: str = _REAL_Q, limit: int = Query(20, ge=1, le=MAX_FOUND)):
    """Real IHB accounts with a visit since the date floor, busiest first, each at
    the place of its latest visit."""
    _require_enabled(get_settings())
    found = await run_in_threadpool(_presets_call, search_real_ihbs, q, limit)
    return DecoyRealIhbsResponse(
        query=q,
        ihbs=[DecoyRealIhb(**row) for row in found],
        message="" if found else f"No IHB with a visit since the date floor matches {q!r}.",
    )


@router.get("/real/employees", response_model=DecoyRealEmployeesResponse, tags=[TAG])
async def find_real_employees(q: str = _REAL_Q, limit: int = Query(20, ge=1, le=MAX_FOUND)):
    """Real field employees who file IHB visits, busiest first."""
    _require_enabled(get_settings())
    found = await run_in_threadpool(_presets_call, search_real_employees, q, limit)
    return DecoyRealEmployeesResponse(
        query=q,
        employees=[DecoyRealEmployee(**row) for row in found],
        message="" if found else f"No field employee with an IHB visit since the date floor matches {q!r}.",
    )


# --- filing into the CRM itself -----------------------------------------------------
#
# What the Decoy screen does (app/core/decoy_crm.py): the photograph becomes a real
# `dealerhistory` visit, and the feeder takes it from the CRM like any upload. The
# /uploads routes above, which file into the decoy table, are kept for the API.


def _public_base(request: Request, settings) -> str:
    """Where the CRM's screens reach this service: PUBLIC_BASE_URL, else the host
    the request came in on."""
    configured = str(getattr(settings, "public_base_url", "") or "").strip().rstrip("/")
    if configured:
        return configured
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto.split(',')[0].strip()}://{host.split(',')[0].strip()}"


def _crm_call(fn, *args, **kwargs):
    """Run a CRM decoy store call off the loop, as the HTTP answer it deserves."""
    try:
        return fn(*args, **kwargs)
    except DecoyCrmError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except (RecordDatabaseError, VisitDatabaseError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


def _require_crm(settings) -> None:
    _require_enabled(settings)
    if not settings.db_host:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="DB_HOST is not set, so there is no CRM to file a visit into.")


def _with_outcomes(rows: List[Dict[str, Any]]) -> List[DecoyCrmUpload]:
    found = get_decoy_crm_store().outcomes([row.get("crm_dh_id") for row in rows])
    return [
        DecoyCrmUpload(**row, queue=DecoyCrmOutcome(**found[row["crm_dh_id"]])
                       if row.get("crm_dh_id") in found else None)
        for row in rows
    ]


@router.post("/crm", response_model=DecoyCrmFiled, tags=[TAG])
async def file_into_crm(
    request: Request,
    file: UploadFile = File(..., description="The photograph, as the field employee took it"),
    dealer_id: str = Form(..., description="A real IHB account: the feeder takes IHB visits only"),
    post_user: str = Form(..., description="A real field employee"),
    visit_date: str = Form("", description="YYYY-MM-DD, not before the date floor; blank is today"),
    latitude: Optional[float] = Form(None, description="Blank: the IHB's latest visit's place"),
    longitude: Optional[float] = Form(None),
    location: str = Form(""),
    note: str = Form("", description="Shown in the visit's remarks after \"Decoy test\""),
):
    """File a photograph into the CRM as a real visit of a real IHB, by a real employee.

    The row is the one the Retail CRM app would have written, so the feeder picks
    it up off the CRM within seconds and the queues check it exactly as they check
    any upload. Its photo link is this service's photo route; the photograph is
    kept here.
    """
    settings = get_settings()
    _require_crm(settings)
    try:
        photo = await read_upload(file)
        validate_image(photo)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    row = await run_in_threadpool(
        _crm_call, get_decoy_crm_store().file,
        photo=photo, photo_mime=(file.content_type or "").split(";")[0].strip() or "image/jpeg",
        dealer_id=dealer_id, post_user=post_user, visit_date=visit_date, latitude=latitude,
        longitude=longitude, location=location, note=note,
        base_url=_public_base(request, settings),
    )
    return DecoyCrmFiled(
        upload=DecoyCrmUpload(**row),
        message=(f"Filed into the CRM as visit {row['crm_dh_id']} -- IHB {row['dealer_id']}, "
                 f"employee {row['post_user']}, {row['visit_date']}. The feeder picks it up within "
                 f"seconds and the queues check it like any other upload."),
    )


@router.get("/crm", response_model=DecoyCrmUploadsResponse, tags=[TAG])
async def list_crm_uploads(limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0)):
    """Every decoy filed into the CRM, newest first, with its latest job and verdict."""
    settings = get_settings()
    if not getattr(settings, "decoy_enabled", True) or not record_db_enabled(settings):
        return DecoyCrmUploadsResponse(
            enabled=False, message="Decoys are off: DECOY_ENABLED and RECORD_DB_HOST are both needed.")
    store = get_decoy_crm_store()
    rows = await run_in_threadpool(_crm_call, store.all, limit, offset)
    return DecoyCrmUploadsResponse(
        uploads=await run_in_threadpool(_with_outcomes, rows),
        total=await run_in_threadpool(_crm_call, store.count),
    )


@router.get("/crm/{upload_id}/photo", tags=[TAG])
async def crm_upload_photo(upload_id: int):
    """The photograph: the link the CRM row carries, for the CRM's own screens."""
    _require_enabled(get_settings())
    data, mime = await run_in_threadpool(_crm_call, get_decoy_crm_store().photo, upload_id)
    if not data:
        raise HTTPException(status_code=404, detail=f"No decoy {upload_id} filed into the CRM.")
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.delete("/crm/{upload_id}", response_model=DecoyCrmUploadsResponse, tags=[TAG])
async def remove_crm_upload(upload_id: int):
    """Take one back out of the CRM: the visit row, its visit-index copy, its waiting
    jobs and our record. Verdicts already reached stay."""
    _require_crm(get_settings())
    if not await run_in_threadpool(_crm_call, get_decoy_crm_store().remove, upload_id):
        raise HTTPException(status_code=404, detail=f"No decoy {upload_id} filed into the CRM.")
    return await list_crm_uploads(limit=50, offset=0)

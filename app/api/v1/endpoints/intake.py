"""The front door of the second pipeline: may this photograph come in at all.

Three routes and one decision behind them:

    POST /api/v1/intake        an uploaded file
    POST /api/v1/intake/url    a link, downloaded through the same SSRF guards
                               every other link in this service goes through
    GET  /api/v1/intake/rules  the rule table, so a caller renders the refusals
                               without holding its own copy of the wording

**Nothing is embedded, indexed or ingested.** The check runs before a
photograph is worth any of that, which is the whole reason it is first: an image
sent back costs one small call and never enters the corpus. The `image_id` on
the response is the content hash of the bytes as they were checked, so a verdict
can be joined to the ingest that happens later if the photograph is accepted.

**One row is written, to `image_intake`.** Accepts included -- see
`app/core/intake_record.py` for why the passes are the part that matters. The
write is never fatal: a database that is down produces a logged warning and a
verdict that still reaches the caller. `dh_id`, `dealer_id` and `post_user` are
optional and are what a later reupload flow is addressed to; this service cannot
look them up, because the check runs before the image is ingested.

**A refusal is a 200, not a 4xx.** `reupload` is a successful check with an
answer, and the answer is that the photograph should be taken again. Returning
422 for it would make an ordinary outcome indistinguishable from a malformed
request in every log and every client that branches on the status code. The
status codes here describe the REQUEST: 400 for bytes that are not an image,
502 for a link that could not be fetched, 503 when the check is switched off.

**The reupload flow itself is not here.** This route reports
`reupload_required` and the reasons for it. Notifying the field officer,
holding the visit open, counting the retries -- all of that belongs to whatever
owns the upload, and none of it is in this service yet. What exists is the
question answered and the answer in a shape that flow can be built on.
"""
import logging
from typing import List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.image_fetch import ImageFetchError, fetch_image
from app.core.image_id import content_id
from app.core.intake_gate import IntakeResult, check_intake
from app.core.intake_model import rule_catalogue
from app.core.intake_record import get_intake_record_store, to_row
from app.core.intake_photo import get_intake_photo_store
from app.core.dealer_search import (
    dealers_in_states,
    names_for,
    places_for,
    resolve as resolve_dealer,
    states_present,
)
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.models.schemas import (
    IntakeAnswerModel,
    IntakeCheck,
    IntakeChecksResponse,
    IntakeReason,
    IntakeResponse,
    IntakeRule,
    IntakeRulesResponse,
)
from app.services.embedding_service import usage_report

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "0. Intake"

# What a later reupload is addressed to. Optional on every route: the check runs
# before the image is ingested, so this service has no way to look any of it up
# -- it arrives from the caller or the row records the verdict without it.
DH_ID = Form(None, description="dealerhistory row id this photograph was submitted against")
DEALER_ID = Form("", description="The dealer the visit was filed against")
POST_USER = Form("", description="The field user who took the photograph")


def _require_enabled(settings) -> None:
    if not settings.intake_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The intake check is disabled. Set INTAKE_ENABLED=true to turn it on.",
        )


def _record(result: IntakeResult, *, image_id: str, source_url: str,
            identity: dict, settings, image_bytes: Optional[bytes] = None,
            mime_type: str = "") -> Optional[str]:
    """Write the check to `image_intake`, and never let that fail the request.

    The store already swallows a failed insert; this catches the layer above it
    -- a record database that is unreachable raises on connect, before any
    insert is attempted, and that must not turn an answered check into a 500.

    `image_bytes` are kept as a thumbnail when `INTAKE_PHOTO_ENABLED` is on,
    so the Turned away screen can show the photograph a refusal is about. A
    refused upload has no link and its bytes are dropped here, so this is the
    only chance to keep anything at all -- see app/core/intake_thumb.py.
    """
    if not settings.intake_log_enabled:
        return None
    try:
        row = to_row(result, image_id=image_id, source_url=source_url,
                     identity=identity, settings=settings)
        key = get_intake_record_store().put(row)
    except Exception as exc:  # noqa: BLE001 -- a log must not fail the request
        logger.warning("Could not record the intake check: %s", exc)
        return None

    # After the row, and only if the row was written: a thumbnail keyed on an
    # `intake_id` that does not exist is an orphan nothing can ever show.
    if key and image_bytes and getattr(settings, "intake_photo_enabled", False):
        try:
            get_intake_photo_store().put(
                key, image_bytes, image_id=image_id, mime_type=mime_type,
                longest_edge=int(getattr(settings, "intake_photo_px", 320) or 320),
                keep_original=bool(getattr(settings, "intake_keep_original", False)),
            )
        except Exception as exc:  # noqa: BLE001 -- a picture must not fail the check
            logger.warning("Could not store the intake thumbnail: %s", exc)
    return key


def _to_response(result: IntakeResult, *, image_id: Optional[str] = None,
                 source_url: Optional[str] = None, settings=None) -> IntakeResponse:
    """One IntakeResult as the API reports it."""
    return IntakeResponse(
        status=result.status,
        verdict=result.verdict,
        reupload_required=result.reupload_required,
        reasons=[IntakeReason(**reason) for reason in result.reasons],
        primary_reason=result.primary_reason,
        stage=result.stage,
        answer=IntakeAnswerModel(**result.fields) if result.fields else None,
        note=result.note,
        confidence=result.confidence,
        quality=result.quality,
        model=result.model,
        truncated=result.truncated,
        schema_problems=result.schema_problems,
        message=result.message,
        image_id=image_id,
        source_url=source_url,
        usage=usage_report(result.usage, settings),
    )


@router.post("", response_model=IntakeResponse, status_code=status.HTTP_200_OK, tags=[TAG])
async def check_upload(
    file: UploadFile = File(..., description="The photograph to check"),
    dh_id: Optional[int] = DH_ID,
    dealer_id: str = DEALER_ID,
    post_user: str = POST_USER,
):
    """Decide whether an uploaded photograph may enter the pipeline.

    Four questions, asked in one model call for about $0.0003:

    * **Can anything be read off it** -- blurred, dark, an empty frame.
    * **Is it construction** -- a building being built, extended or renovated,
      or the site it stands on. A dealer shop, a godown, a stack of material on
      its own, an office or a road is not.
    * **Is it a selfie** -- judged by whether the person or the site is the
      subject. Workers, engineers and bystanders in a site photograph are
      normal and are accepted; a face at arm's length with the site as a
      backdrop is not.
    * **Is the whole building in the frame** -- complete from where it meets
      the ground to its topmost point, with neither cut off by the edge.

    A free local look at the bytes runs first and costs nothing, so a frame with
    no detail in it is refused without a call being made -- `stage` says which
    layer decided.

    `verdict` is `accept` or `reupload`. A `reupload` is a normal, successful
    outcome: `reasons` carries every rule tripped, each with a stable `rule`
    name to branch on and a sentence written for the person who has to take the
    photograph again.

    When the check itself fails -- a block, an outage, an answer nothing could
    be salvaged from -- `status` is `error`, `verdict` is null and
    `reupload_required` is false. Whether a failed check blocks the upload is
    the caller's policy: refusing on error would make an outage look like a
    corpus of bad photography.
    """
    settings = get_settings()
    _require_enabled(settings)

    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Invalid file type: {file.content_type}")
    try:
        image_bytes = await read_upload(file)
        validate_image(image_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    image_id = content_id(image_bytes)
    result = await check_intake(image_bytes, file.content_type, settings)
    _record(result, image_id=image_id, source_url="", settings=settings,
            image_bytes=image_bytes, mime_type=file.content_type or "",
            identity={"dh_id": dh_id, "dealer_id": dealer_id, "post_user": post_user})
    return _to_response(result, image_id=image_id, settings=settings)


@router.post("/url", response_model=IntakeResponse, status_code=status.HTTP_200_OK, tags=[TAG])
async def check_url(
    url: str = Form(..., description="Link to the photograph to check"),
    dh_id: Optional[int] = DH_ID,
    dealer_id: str = DEALER_ID,
    post_user: str = POST_USER,
):
    """The same check, on a link rather than an upload.

    The link is downloaded through `app/core/image_fetch.py`, so it passes the
    same SSRF guards -- on every hop of every redirect -- that ingestion uses.
    Nothing is stored: the bytes are read, judged and dropped.
    """
    settings = get_settings()
    _require_enabled(settings)

    try:
        image_bytes, mime_type = await fetch_image(url)
        validate_image(image_bytes)
    except ImageFetchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    image_id = content_id(image_bytes)
    result = await check_intake(image_bytes, mime_type, settings)
    _record(result, image_id=image_id, source_url=url, settings=settings,
            image_bytes=image_bytes, mime_type=mime_type,
            identity={"dh_id": dh_id, "dealer_id": dealer_id, "post_user": post_user})
    return _to_response(result, image_id=image_id, source_url=url, settings=settings)


@router.get("", response_model=IntakeChecksResponse, tags=[TAG])
async def list_checks(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    verdict: Optional[str] = Query(
        default=None,
        description="`reupload` for the photographs that were sent back -- the ones this "
                    "screen exists for -- or `accept` for the ones that came through.",
    ),
    status_filter: Optional[str] = Query(
        default=None, alias="status", description="`ok` or `error`"
    ),
    reason: Optional[str] = Query(
        default=None,
        description="The rule that carried the refusal, by its stable name. "
                    "`GET /intake/rules` lists them.",
    ),
    dealer_id: Optional[str] = Query(
        default=None,
        description="A dealer NUMBER or a dealer NAME. Digits are matched as a prefix on the "
                    "number; anything else is resolved against `dealer_master` and filtered by "
                    "the numbers it returns. Never both at once -- see app/core/dealer_search.py.",
    ),
    state: Optional[List[int]] = Query(
        default=None,
        description="One or more `dealer_master.state_id` values -- repeat the parameter to "
                    "give several, and a check matches if its dealer is in ANY of them. The "
                    "states worth offering, with a count each, come back as `state_mix` on "
                    "this same response. ANDs with `dealer_id`.",
    ),
    since: Optional[str] = Query(default=None, description="Checked at or after this timestamp"),
):
    """Every photograph the front door looked at, and what it decided.

    **This is the record of what never entered the corpus.** A refusal costs one
    small model call and leaves nothing else behind -- no vector, no
    questionnaire, no row in `image_scenes` -- so without this table a photograph
    that was sent back is indistinguishable from one that was never submitted.

    Accepts are on the list too, and deliberately: three of the five rules are
    policy rather than fact, and `reason_mix` over the refusals is only half of
    what says whether a rule is set right. The other half is the answers behind
    the photographs that passed.

    `verdict=reupload` is the filter this screen opens on.

    With no record database configured this answers `saving: false` and an empty
    list rather than a 503 -- the check still runs, it simply keeps nothing.
    """
    settings = get_settings()
    if not record_db_enabled(settings):
        return IntakeChecksResponse(
            limit=limit, offset=offset, verdict=verdict, status=status_filter,
            reason=reason, dealer_id=dealer_id, since=since, state=state or None,
            enabled=bool(settings.intake_enabled), saving=False,
            message="RECORD_DB_HOST is not set, so no intake check is kept.",
        )
    if not settings.intake_log_enabled:
        return IntakeChecksResponse(
            limit=limit, offset=offset, verdict=verdict, status=status_filter,
            reason=reason, dealer_id=dealer_id, since=since, state=state or None,
            enabled=bool(settings.intake_enabled), saving=False,
            message="INTAKE_LOG_ENABLED is off, so no intake check is kept.",
        )

    try:
        store = get_intake_record_store()
        number, ids = await run_in_threadpool(resolve_dealer, dealer_id)

        # The states on offer, read off the accounts that actually appear on a
        # check rather than off all 566,934 in the master.
        checked_dealers = await run_in_threadpool(store.dealer_ids)
        state_mix = await run_in_threadpool(states_present, checked_dealers)

        # What the dealer box offers before anything is typed, with names: a list
        # of bare account numbers is not something anybody can choose from.
        latest = await run_in_threadpool(store.recent_dealers, 10)
        latest_names = await run_in_threadpool(names_for, [{"dealer_id": one} for one in latest])
        recent_dealers = [
            {"dealer_id": one, "dealer_name": latest_names.get(one) or None} for one in latest
        ]

        # A state narrows to a set of numbers exactly as a name does, so the two
        # INTERSECT. Asking for a dealer AND a state they are not in is correctly
        # empty; without this it would silently answer only one of the two.
        if state:
            in_states = await run_in_threadpool(dealers_in_states, checked_dealers, state)
            if ids is not None:
                ids = sorted(set(ids) & set(in_states))
            elif number:
                ids = sorted(one for one in in_states if one.startswith(number))
                number = None
            else:
                ids = in_states

        rows = await run_in_threadpool(
            store.all, limit, offset, verdict, status_filter, reason, number, since, ids
        )
        total = await run_in_threadpool(
            store.matching, verdict, status_filter, reason, number, since, ids
        )
        verdicts = await run_in_threadpool(store.verdict_mix, since)
        reasons = await run_in_threadpool(store.reason_mix, since)
        # One query for the page, not one per row: the screen has to know which
        # rows will answer with a picture before it draws a frame for them.
        with_photo = await run_in_threadpool(
            get_intake_photo_store().have, [row["intake_id"] for row in rows]
        )
        names = await run_in_threadpool(names_for, rows)
        places = await run_in_threadpool(places_for, rows)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    return IntakeChecksResponse(
        checks=[
            IntakeCheck(**row, has_photo=row["intake_id"] in with_photo,
                        dealer_name=names.get(row.get("dealer_id") or ""),
                        dealer_place=places.get(row.get("dealer_id") or ""))
            for row in rows
        ],
        total=total,
        verdict_mix=verdicts,
        reason_mix=reasons,
        state_mix=state_mix,
        recent_dealers=recent_dealers,
        limit=limit,
        offset=offset,
        verdict=verdict,
        status=status_filter,
        reason=reason,
        dealer_id=dealer_id,
        state=state or None,
        since=since,
        enabled=bool(settings.intake_enabled),
        saving=True,
    )


@router.get("/{intake_id}/photo", tags=[TAG], responses={
    200: {"content": {"image/jpeg": {}}, "description": "The thumbnail"},
    404: {"description": "No thumbnail was kept for this check"},
})
async def check_photo(
    intake_id: str,
    original: bool = Query(
        default=False,
        description="The bytes exactly as the checker received them, rather than the 320px "
                    "thumbnail. Falls back to the thumbnail when no original was kept, so a "
                    "caller asking for the biggest copy there is always gets one.",
    ),
):
    """The photograph one check was about, as a small JPEG.

    **A thumbnail, not the original.** The bytes a check was given are dropped as
    soon as it answers -- that is what makes a refusal cost $0.0006 and leave
    nothing behind -- so what this serves is the small copy
    `INTAKE_PHOTO_ENABLED` keeps for the purpose. `image_id` on the row is
    still the hash of the original.

    404 is the ordinary answer for a check taken before thumbnails were kept, or
    with the setting off, or for bytes that would not decode. It is not an error
    worth surfacing as one: the row is still a complete record of the verdict,
    and the screen draws the frame empty and says so.

    Cached hard and marked private. The bytes for one `intake_id` never change --
    the id is a hash of the photograph, the instant and the link together -- but
    it is somebody's photograph, so no shared cache should hold it.
    """
    settings = get_settings()
    if not record_db_enabled(settings):
        raise HTTPException(status_code=404, detail="No photograph is kept for this check.")
    try:
        found = await run_in_threadpool(
            lambda: get_intake_photo_store().get(intake_id, original=original)
        )
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not found or not found.get("content"):
        raise HTTPException(status_code=404, detail="No photograph is kept for this check.")

    return Response(
        content=found["content"],
        media_type=found.get("content_type") or "image/jpeg",
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            # Which copy this actually is, so a caller that asked for the original
            # and got the thumbnail is not misled about what it is looking at.
            "X-Intake-Photo": found.get("served") or "thumbnail",
        },
    )


@router.get("/rules", response_model=IntakeRulesResponse, tags=[TAG])
async def list_rules():
    """Every reason a photograph can be sent back, and whether it is enforced here.

    `app/core/intake_model.REUPLOAD_RULES` is the only definition of a refusal;
    this route is a read of it. A caller rendering the refusal messages should
    take them from here rather than copying them, and `enabled` says which rules
    this deployment actually applies -- three of the five are policy and can be
    switched off in settings without a code change.
    """
    settings = get_settings()
    return IntakeRulesResponse(
        rules=[IntakeRule(**row) for row in rule_catalogue(settings)],
        enabled=settings.intake_enabled,
        model=settings.gemini_intake_model or settings.gemini_vision_model,
    )

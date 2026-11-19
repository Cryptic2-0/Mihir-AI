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

**The first half of the reupload flow is here now.** These routes report
`reupload_required` and the reasons for it, and
`POST /api/v1/intake/{intake_id}/challenge` records a field executive saying the
refusal is wrong -- the only way a person enters a decision that is otherwise
made entirely by arithmetic and a third of a cent of model time.

**An objection now releases the photograph, and the verdict still stands.**
Those are two facts and the row keeps both, which is the whole shape of this and
not a hedge. The `image_intake` row is never rewritten: it is the evidence the
rules get re-fitted against, and a log recording what people wanted rather than
what happened would be worth nothing to fit anything to. So the refusal stays
exactly as the gate reached it, and the photograph goes onto the step queues
anyway -- `released` and `released_at` on `image_intake_challenges` are a
separate pair of columns saying so, and `released_by='challenge'` in the job's
meta says which door it came through. It is judged with the gate SKIPPED, because asking the door a second time would refuse
the very image the person just won the argument about and then mark the row done
with nothing to show for it. `INTAKE_CHALLENGE_RELEASES` turns that half off and
leaves the objection precisely what it used to be. This reverses the policy the
table shipped with; see `app/core/intake_challenge.py` for the reversal argued at
length.

**With `INGEST_PROBE_BEFORE_GATE` on there is nothing left to re-ingest, and that
is the payoff of the reorder.** Gate 1 -- the embedding and the fifty-eight-field
questionnaire, $0.002828 of it -- now runs BEFORE this door rather than after it,
so a photograph this gate REFUSED has already been described: it has a vector and
a questionnaire sitting in the corpus by the time anybody objects to the refusal.
The queue row a release writes therefore defers the FRAUD CHECK and not the
embed, which is $0.0009 to $0.0045 of judgement on a photograph that is already
described rather than the full $0.002828 the same row used to mean. The old
release had to find the bytes again before it could queue anything -- a link to
refetch, or the copy `INTAKE_KEEP_ORIGINAL` had kept -- and that whole
byte-refetch path is gone, because there is nothing to fetch and nothing to
embed. All that survives of it is one question about whether the bytes exist at
all, asked now for the judge rather than for the embed; `_release_challenged`
argues why it is still asked.

The exception is a photograph refused at GATE 0, the free local check on the
bytes themselves. That one fires before a rupee is spent and leaves no vector and
no questionnaire behind, so a challenge to it is recorded and NOT released --
argued at length in `_release_challenged`, because the alternative is a fraud
check on a photograph with nothing to compare, which reports `not_comparable` and
reads on every screen as a clean result.

**A released photograph is bound for head office whatever the fraud check
concludes.** `REVIEW_REQUIRED_FOR_CHALLENGE` says so and this route is where the
row gets written: a release opens `image_reviews` on the ground `challenge`, and
`app/core/floor_stage_source.py` will not give the photograph a floor reading
until a person has ruled on it. The full reasoning is in `app/config.py` and one
sentence of it belongs here -- a challenge is the one place in this service where
the party being checked overrules the check, it is deliberately cheap to file,
and letting that sentence carry a photograph all the way into `floor_readings`
unread would make the gate optional for anybody willing to type.

**And the pipeline row moves.** `image_pipeline` carries one state per
photograph, in the vocabulary defined once in `app/core/pipeline_record.py`, and
with the reorder on it is the thing that answers "is this photograph past the
door" -- a question the vector store can no longer answer, now that a refused
photograph has a vector too. A release moves the row to `released`; a withdrawal
moves it back to `held`. `review_state` and `review_reason` on every row of
`GET /api/v1/intake` are that state and the head office ground beside it.

`GET /api/v1/intake/challenges` is the queue of objections that comes out of it,
and the list the rules should be re-fitted against. `GET /api/v1/queues` is the
other queue -- the work the release creates, one job per released photograph.

What is still not here: notifying the field officer, holding the visit open, and
counting the retries. All of that belongs to whatever owns the upload.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.api.errors import checked_dates
from app.config import get_settings
from app.core import cache
from app.core.image_fetch import ImageFetchError, fetch_image
from app.core.image_id import content_id
from app.core.ingest_queue import get_ingest_queue_store
from app.core.intake_challenge import get_intake_challenge_store
from app.core.intake_gate import STAGE_LOCAL, IntakeResult, check_intake
from app.core.intake_model import REUPLOAD_RULES, rule_catalogue
from app.core.intake_record import get_intake_record_store, normalise, to_row
from app.core.intake_photo import get_intake_photo_store
from app.core.job_store import (
    STATE_DONE as JOB_DONE,
    STATE_FAILED as JOB_FAILED,
    STATE_RUNNING as JOB_RUNNING,
    STATE_WAITING as JOB_WAITING,
    get_job_store,
    visit_subject,
)
from app.core.my_photos import list_for_user
from app.core.reupload import reupload_state
from app.core.visit_check import visit_status
from app.core.floor_stage_source import reading_for_photo
from app.core.pipeline_record import STATE_HELD, STATE_RELEASED, get_pipeline_store
from app.core.scene_record import get_scene_record_store
from app.core.review_record import REASON_CHALLENGE, REASON_FRAUD, get_review_store
from app.core.url_record import get_url_record_store
from app.core.dealer_search import (
    dealers_in_states,
    names_for,
    places_for,
    resolve as resolve_dealer,
    states_present,
    users_for,
)
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.core.visit_db import VisitDatabaseError
from app.models.schemas import (
    EmployeeCountsResponse,
    IntakeAnswerModel,
    IntakeChallenge,
    IntakeChallengesResponse,
    IntakeCheck,
    IntakeChecksResponse,
    IntakeReason,
    IntakeResponse,
    IntakeRule,
    IntakeRulesResponse,
    MyPhotosResponse,
    PreviousAttempt,
    ReuploadInfo,
    VisitPhotoCheck,
    VisitPhotoSaved,
    VisitStageReading,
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
    if key and image_bytes and settings.intake_photo_enabled:
        try:
            get_intake_photo_store().put(
                key, image_bytes, image_id=image_id, mime_type=mime_type,
                longest_edge=int(settings.intake_photo_px),
                keep_original=bool(settings.intake_keep_original),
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
    pipeline_state: Optional[str] = Query(None, pattern="^(held|released)$", description="Current pipeline status"),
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
    image_id: Optional[str] = Query(
        default=None,
        description="Narrow to one PHOTOGRAPH. Prefer this over `url` when following an "
                    "upload: a check belongs to the image, and a photograph filed twice has "
                    "two links but one check -- the front door runs at ingest, and an image "
                    "the corpus already holds is not ingested again.",
    ),
    url: Optional[str] = Query(
        default=None,
        description="Narrow to ONE link. What a screen following a single upload through the "
                    "pipeline asks with, so it reports what the front door made of THAT "
                    "photograph rather than of whichever was checked most recently.",
    ),
    dh_id: Optional[int] = Query(default=None, description="Narrow to one CRM visit (`dealerhistory.dh_id`)."),
    post_user: Optional[str] = Query(
        default=None,
        description="Narrow to one field officer's checks, by employee id. What the Retail CRM "
                    "app's Photo checks list asks with.",
    ),
    challenged: Optional[bool] = Query(
        default=None,
        description="True: only the refusals somebody objected to, whatever head office made "
                    "of it -- the console's Challenged view. False: the rest.",
    ),
    date_from: Optional[str] = Query(
        None, description="First day of a window, YYYY-MM-DD, inclusive. See `date_on`."),
    date_to: Optional[str] = Query(
        None, description="Last day of a window, YYYY-MM-DD, inclusive. See `date_on`."),
    date_on: str = Query(
        "visit", pattern="^(visit|checked)$",
        description="What the window is on: `visit`, the visit's own date (a check without "
                    "one is outside any window), or `checked`, when the front door checked it."),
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

    **`released` and `queue_state` are what became of a refusal that was objected
    to.** An objection puts the photograph onto the step queues in spite of the
    refusal, and `released` says the objection did it. `queue_state` still reads
    the retired `image_ingest_queue`, so it only describes releases made before
    the step queues; for a newer one it is null, and `GET /api/v1/queues` shows
    the job. Null must not draw as `waiting` either way. `verdict` beside them is
    untouched in every case and still says what the gate decided; that is the
    point of keeping them apart.

    With no record database configured this answers `saving: false` and an empty
    list rather than a 503 -- the check still runs, it simply keeps nothing.
    """
    checked_dates(date_from, date_to)
    window = {"date_from": date_from or None, "date_to": date_to or None, "date_on": date_on}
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

    store = get_intake_record_store()
    number, ids = await _dealers_for(store, dealer_id, state)

    # The states on offer and the dealer box's first suggestions, which no
    # filter moves. Cached, and cleared by every write to the intake tables.
    pickers = await run_in_threadpool(
        cache.cached, "intake:pickers", None, lambda: _pickers(store)
    )
    state_mix = pickers["state_mix"]
    recent_dealers = pickers["recent_dealers"]

    rows = await run_in_threadpool(
        lambda: store.all(limit, offset, verdict, status_filter, reason, number, since, ids, url,
                          image_id, pipeline_state, dh_id=dh_id, post_user=post_user,
                          challenged=challenged, **window)
    )
    total = await run_in_threadpool(
        cache.cached,
        f"intake:total:{cache.key([verdict, status_filter, reason, number, since, ids, url, image_id, pipeline_state, dh_id, post_user, challenged, window])}",
        None,
        lambda: store.matching(verdict, status_filter, reason, number, since, ids, url, image_id,
                               pipeline_state, dh_id=dh_id, post_user=post_user,
                               challenged=challenged, **window),
    )
    mixes = await run_in_threadpool(
        cache.cached, f"intake:mixes:{cache.key([since])}", None,
        lambda: {"verdicts": store.verdict_mix(since), "reasons": store.reason_mix(since)},
    )
    verdicts = mixes["verdicts"]
    reasons = mixes["reasons"]
    # One query for the page, not one per row: the screen has to know which
    # rows will answer with a picture before it draws a frame for them.
    with_photo = await run_in_threadpool(
        get_intake_photo_store().have, [row["intake_id"] for row in rows]
    )
    names = await run_in_threadpool(names_for, rows)
    places = await run_in_threadpool(places_for, rows)
    # Who logged the visit. Filled on the row for the ingest paths that had
    # a visit in hand, and recovered from the CRM by link for the rest --
    # see `users_for`, which explains what that costs and why it is one call.
    users = await run_in_threadpool(users_for, rows)
    # One query for the page's objections rather than one per row -- the same
    # shape `ApprovalRecordStore.for_ids` serves the Verdict screen with.
    challenges = await run_in_threadpool(
        get_intake_challenge_store().for_ids, [row["intake_id"] for row in rows]
    )
    # And one for the page's queue rows, the same way. Keyed on `image_id`
    # and not on `intake_id`, because the queue holds one row per PHOTOGRAPH
    # ever -- so two checks of the same bytes join to the same row and
    # correctly report the same state, there being one piece of work
    # outstanding between them.
    queued = await run_in_threadpool(
        _queue_states, [row.get("image_id") or "" for row in rows]
    )
    aheads = await run_in_threadpool(_verdict_aheads, rows, challenges)
    described = await run_in_threadpool(_descriptions, [row.get("image_id") or "" for row in rows])

    return IntakeChecksResponse(
        checks=[
            IntakeCheck(**{**row, "post_user": users.get(row["intake_id"], row.get("post_user") or "")},
                        has_photo=row["intake_id"] in with_photo,
                        photo_description=described.get(row.get("image_id") or "", ""),
                        dealer_name=names.get(row.get("dealer_id") or ""),
                        dealer_place=places.get(row.get("dealer_id") or ""),
                        queue_state=queued.get(row.get("image_id") or ""),
                        verdict_ahead=aheads.get(row["intake_id"]),
                        **_challenge_fields(challenges.get(row["intake_id"])))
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


def _visit_link(dh_id: int) -> Optional[str]:
    """The visit's photo link in the CRM now, or None when it cannot be read.

    Imported here, at call time, so a test's patch of `app.core.visit_db` holds.
    A CRM that cannot be read leaves the answer to the records alone.
    """
    try:
        from app.core.visit_db import get_visit_db

        return get_visit_db().link_of(dh_id)
    except Exception as exc:  # noqa: BLE001 -- the comparison is a refinement, not the answer
        logger.warning("Could not read visit %s's photo link from the CRM: %s", dh_id, exc)
        return None


async def _answer_visit(dh_id: int, current_link: Optional[str]) -> VisitPhotoCheck:
    """The visit's answer as the app reads it, from the records alone."""
    answer = await run_in_threadpool(
        visit_status, dh_id, get_job_store(), get_intake_record_store(), current_link
    )
    row = answer["row"]
    check = None
    if row is not None:
        challenges = await run_in_threadpool(
            get_intake_challenge_store().for_ids, [row["intake_id"]]
        )
        described = await run_in_threadpool(_descriptions, [row.get("image_id") or ""])
        check = IntakeCheck(**row, photo_description=described.get(row.get("image_id") or "", ""),
                            **_challenge_fields(challenges.get(row["intake_id"])))
    worded = {rule.name: rule.message for rule in REUPLOAD_RULES}
    reasons = [
        IntakeReason(rule=name, message=worded.get(name, ""))
        for name in (check.reasons if check is not None and answer["state"] == "refused" else [])
    ]
    return VisitPhotoCheck(dh_id=dh_id, state=answer["state"], ahead=answer["ahead"],
                           message=answer["message"], reasons=reasons, check=check)


@router.get("/visit/{dh_id}", response_model=VisitPhotoCheck, tags=[TAG])
async def visit_check(dh_id: int):
    """What became of one CRM visit's photograph, for the Retail CRM app.

    The app files an IHB OWNER visit through the CRM and keeps its `dh_id`. The
    photograph reaches `dealerhistory` with the follow-up, the feeder queues the
    visit, and the intake step checks it there -- so the app asks here instead of
    being sent an answer. `app/core/visit_check.py` says how the answer is read.

    `state` is `not_seen`, `checking` (with `ahead`), `accepted`, `refused` or
    `failed`. On a refusal `reasons` carries the sentence for the field officer
    and `check.intake_id` is what `POST /intake/{intake_id}/challenge` is
    addressed to; `check.challenged` says whether that has happened. Free, and
    writes nothing.
    """
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail="RECORD_DB_HOST is not set, so no check is kept.")
    current_link = await run_in_threadpool(_visit_link, dh_id)
    return await _answer_visit(dh_id, current_link)


def _photo_position(image_id: str):
    """`(latitude, longitude)` of the photo's visit from our own record of it, else
    `(None, None)`: with it the reading does not scan the CRM by link. Never raises."""
    try:
        from app.core.vector_store import get_vector_store

        meta = get_vector_store().get(image_id) or {}
        latitude, longitude = meta.get("latitude"), meta.get("longitude")
        if latitude in (None, "") or longitude in (None, ""):
            return None, None
        return float(latitude), float(longitude)
    except Exception as exc:  # noqa: BLE001 -- without it the project is chosen by date
        logger.warning("Could not read where photo %s was taken: %s", image_id, exc)
        return None, None


def _reading_tmt(row: Dict[str, Any]):
    """The TMT still needed for a reading's site, as the Stage detection screen works
    it out. None when it cannot be: the stage stands without it."""
    try:
        from app.api.v1.endpoints.stage_detection import _with_tmt

        return (_with_tmt([dict(row)]) or [{}])[0].get("tmt")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not work out the TMT for a visit's reading: %s", exc)
        return None


@router.get("/visit/{dh_id}/stage", response_model=VisitStageReading, tags=[TAG])
async def visit_stage(dh_id: int):
    """The stage of a visit's photo, floor by floor, for the Retail CRM app.

    **Shown whatever the fraud check finds.** The stage is read from the answers
    taken at intake, before any verdict, without asking the gate, and nothing is
    stored: a reading that came for a clean photo and never for a suspected one
    would tell the officer which theirs is. So the answer is the same for both,
    ready as soon as the photo is accepted, and carries only the stage -- no gate,
    verdict, comparison or reviewer. The Stage detection screen reads
    `/progress/floor-readings`, which keeps to the gate's photographs, so a
    suspected photo is never on it.

    `state` is `ready`, `not_seen`/`checking` (ask again), `not_accepted` (refused
    or failed: no stage to show) or `no_reading`. Free, and writes nothing.
    """
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail="RECORD_DB_HOST is not set, so no check is kept.")
    current_link = await run_in_threadpool(_visit_link, dh_id)
    answer = await run_in_threadpool(
        visit_status, dh_id, get_job_store(), get_intake_record_store(), current_link
    )
    state, row = answer["state"], answer["row"]
    if state in ("not_seen", "checking"):
        return VisitStageReading(dh_id=dh_id, state=state)
    if state != "accepted" or row is None:
        return VisitStageReading(dh_id=dh_id, state="not_accepted")
    image_id = str(row.get("image_id") or "")
    latitude, longitude = await run_in_threadpool(_photo_position, image_id)
    reading = await run_in_threadpool(lambda: reading_for_photo(
        image_id, subject=f"dh:{dh_id}", source_url=str(row.get("source_url") or ""),
        dealer_id=str(row.get("dealer_id") or ""), visit_date=row.get("visit_date") or None,
        latitude=latitude, longitude=longitude,
    ))
    if reading is None:
        return VisitStageReading(dh_id=dh_id, state="no_reading")
    tmt = await run_in_threadpool(_reading_tmt, reading)
    return VisitStageReading(
        dh_id=dh_id, state="ready",
        headline_stage=str(reading.get("headline_stage") or ""),
        headline_floor=reading.get("headline_floor"),
        floors_observed=reading.get("floors_observed"),
        floors_estimated=reading.get("floors_estimated"),
        whole_building_stage=str(reading.get("whole_building_stage") or ""),
        floor_stages=reading.get("floor_stages") or [],
        tmt=tmt,
        read_at=str(reading["read_at"]) if reading.get("read_at") else None,
    )


# How often the app's call re-reads the answer while a queue worker runs its check.
VISIT_CHECK_POLL_S = 1.0
# The checks the app's call started, held so none is collected while it runs.
_running_checks: set = set()


def _saved_visit(dh_id: int, settings):
    """The visit as the CRM has it now: `(visit, None)`, or `(None, (status, detail))`
    when there is nothing this route should check. Raises when the CRM cannot be read."""
    from app.core.feeder import account_kind
    from app.core.visit_db import get_visit_db

    db = get_visit_db()
    link = db.link_of(dh_id)
    if link is None:
        return None, (404, f"The CRM has no visit {dh_id}.")
    if not link:
        return None, (409, f"Visit {dh_id} has no photo yet: send this once createFollowUp_v4 "
                           "has saved it.")
    rows = db.filed_between(dh_id - 1, dh_id, 1)
    if not rows:
        return None, (422, f"Visit {dh_id} is older than the data floor, so it is not checked.")
    visit = rows[0]
    kind = account_kind(settings)
    if kind > 0 and (not visit.dealer_id
                     or visit.dealer_id not in db.dealers_of_kind([visit.dealer_id], kind)):
        return None, (422, f"Visit {dh_id} is not on an IHB account, so it is not checked.")
    if settings.pipeline_skip_office_visits:
        try:
            office = visit.dh_id in db.office_visits([visit])
        except Exception as exc:  # noqa: BLE001 -- as the feeder: check it rather than drop it
            logger.warning("Could not read whether visit %s is an office visit: %s", dh_id, exc)
            office = False
        if office:
            return None, (422, f"Visit {dh_id} is an office visit, so it is not checked.")
    return visit, None


def _log_failed_check(task: "asyncio.Task") -> None:
    _running_checks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("The app's visit check could not run: %s", task.exception())


async def stop_running_checks(timeout_s: float) -> None:
    """At shutdown: let the app's checks still running finish for up to `timeout_s`,
    then cancel the rest. A cancelled check hands its job back itself (the queue
    worker's `_work`), so it waits its turn again with no attempt counted."""
    tasks = set(_running_checks)
    if not tasks:
        return
    _, pending = await asyncio.wait(tasks, timeout=max(0.0, timeout_s))
    if not pending:
        return
    logger.warning("Cancelling %d visit check(s) still running at shutdown", len(pending))
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


@router.post("/visit/{dh_id}", response_model=VisitPhotoCheck, tags=[TAG])
async def visit_photo_saved(dh_id: int, body: VisitPhotoSaved):
    """The Retail CRM app saying a visit's photograph is saved: check it now and answer.

    The caller is the node service inside `createFollowUp_v4`, with the app as a
    fallback. The visit is read from the CRM, queued for intake as the feeder
    would queue it, and its job is run at once -- out of turn, under the intake
    queue's switch and daily cap -- so the answer comes back in this call: about
    7 s on stage. The fraud check carries on behind it, as for any visit, and
    the feeder does not queue the visit a second time.

    The check waits up to `VISIT_CHECK_WAIT_S` (12 s) before answering `checking`;
    that wait starts after the CRM read and queueing, so the call can take longer.
    A check held by the same IHB or employee, or waiting for a free slot, waits
    within that budget.

    The answer is the same `VisitPhotoCheck` as `GET /intake/visit/{dh_id}`.
    `checking` comes back when the check is not done within the budget, or the
    intake queue is switched off or capped (the visit then waits its turn); the
    caller asks `GET` for the answer later. Sending it again does not check the
    photo again: a photo already answered is answered from the record.

    400 without `photo_saved`; 404 for a visit the CRM does not have; 409 when
    the visit has no photo yet; 422 for a visit on another kind of account or
    older than the data floor; 502 when the CRM or the record cannot be read.
    """
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail="RECORD_DB_HOST is not set, so no check is kept.")
    if not body.photo_saved:
        raise HTTPException(status_code=400, detail="Send this once the visit's photo is saved.")
    settings = get_settings()
    try:
        visit, refusal = await run_in_threadpool(_saved_visit, dh_id, settings)
    except (RecordDatabaseError, VisitDatabaseError):
        # The shared handler says which database it was, without the driver's text.
        raise
    except Exception as exc:  # noqa: BLE001 -- any other CRM failure is the same answer to the app
        raise HTTPException(status_code=502, detail=f"The CRM could not be read: {exc}") from None
    if refusal is not None:
        raise HTTPException(status_code=refusal[0], detail=refusal[1])

    from app.core.feeder import queue_visit
    from app.core.queue_worker import run_now

    jobs = get_job_store()
    state = (await run_in_threadpool(
        visit_status, dh_id, jobs, get_intake_record_store(), visit.source_url))["state"]
    job = None
    if state in ("not_seen", "failed"):
        job = await run_in_threadpool(queue_visit, jobs, "crm", visit)
    elif state == "checking":
        job = await run_in_threadpool(
            jobs.pending_for, "intake", visit_subject(dh_id, visit.source_url))

    loop = asyncio.get_running_loop()
    wait_s = max(0.0, float(settings.visit_check_wait_s))
    deadline = loop.time() + wait_s
    task = None
    if job is not None and job["state"] == JOB_WAITING:
        task = asyncio.create_task(
            run_now("intake", job["job_id"], settings=settings, wait_s=wait_s))
        _running_checks.add(task)
        task.add_done_callback(_log_failed_check)
        await asyncio.wait({task}, timeout=wait_s)
    answer = await _answer_visit(dh_id, visit.source_url)
    # A queue worker (or another call) already has the job: wait for its answer.
    elsewhere = task is None or (task.done() and not task.cancelled()
                                 and task.exception() is None and task.result() == "taken")
    while elsewhere and answer.state == "checking" and loop.time() < deadline:
        await asyncio.sleep(VISIT_CHECK_POLL_S)
        answer = await _answer_visit(dh_id, visit.source_url)
    return answer


MY_PHOTOS_DAYS = 7


async def _dealers_for(store, dealer_id: Optional[str], state: Optional[List[int]]):
    """The dealer box and the state picker, as the `(number, ids)` the store takes.

    A state narrows to a set of numbers exactly as a name does, so the two
    INTERSECT: a dealer AND a state they are not in is correctly empty. Shared by
    the list and its Employees view, so the two narrow identically.
    """
    number, ids = await run_in_threadpool(resolve_dealer, dealer_id)
    if state:
        in_states = await run_in_threadpool(
            cache.cached, f"intake:in_states:{cache.key(sorted(state))}", None,
            lambda: dealers_in_states(store.dealer_ids(), state),
        )
        if ids is not None:
            ids = sorted(set(ids) & set(in_states))
        elif number:
            ids = sorted(one for one in in_states if one.startswith(number))
            number = None
        else:
            ids = in_states
    return number, ids


@router.get("/employees", response_model=EmployeeCountsResponse, tags=[TAG])
async def intake_employees(
    pipeline_state: Optional[str] = Query(None, pattern="^(held|released)$"),
    verdict: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    reason: Optional[str] = Query(None),
    dealer_id: Optional[str] = Query(None),
    state: Optional[List[int]] = Query(None),
    challenged: Optional[bool] = Query(None),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive. See `date_on`."),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive. See `date_on`."),
    date_on: str = Query("visit", pattern="^(visit|checked)$"),
):
    """How many employees are behind the Turned away list, and how many times each.

    Takes the list's filters (`GET /intake`) and its date window, and answers one
    row per uploading employee, most checks first, with the refused / accepted /
    objected split, over the whole list rather than one page: the screen's
    Employees view and its CSV.
    """
    checked_dates(date_from, date_to)
    settings = get_settings()
    if not record_db_enabled(settings) or not settings.intake_log_enabled:
        return EmployeeCountsResponse(saving=False)
    store = get_intake_record_store()
    number, ids = await _dealers_for(store, dealer_id, state)
    found = await run_in_threadpool(
        lambda: store.employee_counts(
            verdict=verdict, status=status_filter, reason=reason, dealer_id=number,
            dealer_ids=ids, pipeline_state=pipeline_state, challenged=challenged,
            date_from=date_from or None, date_to=date_to or None, date_on=date_on,
        )
    )
    return EmployeeCountsResponse.from_rows(found)


@router.get("/mine", response_model=MyPhotosResponse, tags=[TAG])
async def my_photos(
    post_user: str = Query(..., description="The field executive's employee id (`empId`)"),
    since: Optional[str] = Query(default=None, description="Queued or checked at or after this; default 7 days ago"),
    limit: int = Query(50, ge=1, le=200),
):
    """A field executive's submitted photographs, newest first, for the app's Photo checks list.

    **Includes photographs still being checked**, which `GET /intake` cannot show: a
    check is written to `image_intake` only when it finishes, so the visits come from
    the user's intake jobs as well as their checks (`app/core/my_photos.py`).

    `state` is `checking` (with `ahead`), `accepted`, `refused` or `failed`, read the
    way `GET /intake/visit/{dh_id}` reads it. `reasons` is filled only on a refusal;
    `intake_id` is what a challenge is addressed to and is null until the check
    exists. `photo_url` is our `/intake/{intake_id}/photo` when a copy is kept and
    the CRM link otherwise. Free, and writes nothing.

    400 for a blank `post_user`; 503 with no record database.
    """
    if not post_user.strip():
        raise HTTPException(status_code=400, detail="post_user is required.")
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail="RECORD_DB_HOST is not set, so no check is kept.")
    cutoff = since or (datetime.now() - timedelta(days=MY_PHOTOS_DAYS)).strftime("%Y-%m-%d %H:%M:%S")

    def build():
        items = list_for_user(post_user, cutoff, limit, get_job_store(), get_intake_record_store(),
                              photos=get_intake_photo_store())
        challenges = get_intake_challenge_store().for_ids(
            [item["intake_id"] for item in items if item["intake_id"]])
        for item in items:
            if item["intake_id"]:
                item["challenged"] = bool((challenges.get(item["intake_id"]) or {}).get("challenged"))
        return items

    return MyPhotosResponse(items=await run_in_threadpool(build))


def _previous_attempt(dh_id: int, settings) -> Optional[PreviousAttempt]:
    """The visit as the CRM has it plus its last refused attempt, or None for no such visit."""
    from app.core.visit_db import get_visit_db

    rows = get_visit_db().filed_between(dh_id - 1, dh_id, 1)
    if not rows:
        return None
    visit = rows[0]
    jobs, intakes = get_job_store(), get_intake_record_store()
    answer = visit_status(dh_id, jobs, intakes, visit.source_url)
    state = answer["state"]
    # The check `visit_status` read first: for a reused verdict it is another visit's.
    found = answer["row"] if state == "refused" and answer["row"] else None
    refusal = found or (intakes.all(limit=1, dh_id=dh_id, verdict="reupload") or [None])[0]
    photo_url = None
    reasons: List[IntakeReason] = []
    if refusal:
        kept = get_intake_photo_store().have([refusal["intake_id"]])
        photo_url = (f"/api/v1/intake/{refusal['intake_id']}/photo" if refusal["intake_id"] in kept
                     else refusal.get("source_url") or None)
        worded = {rule.name: rule.message for rule in REUPLOAD_RULES}
        reasons = [IntakeReason(rule=name, message=worded.get(name, ""))
                   for name in (refusal.get("reasons") or [])]
    reupload = reupload_state(dh_id, state, jobs, intakes, settings, current_link=visit.source_url)
    return PreviousAttempt(
        dh_id=dh_id, attempt=reupload["used"] + 1,
        dealer_id=visit.dealer_id, dealer_name=names_for([{"dealer_id": visit.dealer_id}]).get(visit.dealer_id or ""),
        visit_date=visit.visit_date, location=visit.location, latitude=visit.latitude,
        longitude=visit.longitude, remarks=visit.remarks, photo_url=photo_url, reasons=reasons,
        reupload=ReuploadInfo(**reupload))


@router.get("/visit/{dh_id}/previous", response_model=PreviousAttempt, tags=[TAG])
async def previous_attempt(dh_id: int):
    """The visit's details and its last refused photo, to pre-fill the reupload screen.

    From the CRM row (dealer, date, location, coordinates, remarks) and our own
    records (the last refused photo and why it was refused). The rest of the visit
    form lives in the app and the Node backend, which the app re-reads itself.
    `reupload` is the same block `GET /intake/mine` carries. Free, writes nothing.

    404 when the CRM has no visit with a photo at that `dh_id`; 503 with no record database.
    """
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail="RECORD_DB_HOST is not set, so no check is kept.")
    found = await run_in_threadpool(_previous_attempt, dh_id, get_settings())
    if found is None:
        raise HTTPException(status_code=404, detail=f"The CRM has no visit {dh_id} with a photo.")
    return found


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
    found = await run_in_threadpool(
        lambda: get_intake_photo_store().get(intake_id, original=original)
    )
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


# --- what the person at the site says about a refusal ---------------------------


def _descriptions(image_ids) -> Dict[str, str]:
    """What each photograph shows, by `image_id`: its scene summary, in one query.

    A photograph with no scene record has no entry, and a store that cannot be
    read gives none at all -- the description dresses the answer, it is not it.
    """
    try:
        records = get_scene_record_store().get_many(image_ids)
    except Exception as exc:  # noqa: BLE001 -- the check stands without its description
        logger.warning("Could not read the photo descriptions: %s", exc)
        return {}
    return {image_id: (record.get("summary") or "").strip() for image_id, record in records.items()}


def _challenge_fields(challenge) -> dict:
    """One objection as the six fields `IntakeCheck` carries it under.

    Absent is not disagreement: a check nobody has objected to answers null on
    all six, which is a different state from an objection that was withdrawn.

    `released` and `released_at` are the release recorded beside the objection,
    and they are three-state for the reason the whole column set is: null means
    the question was never reached -- nobody objected, or somebody did while
    `INTAKE_CHALLENGE_RELEASES` was off, or the objection predates releases
    existing at all -- and false means a release was attempted and could not be
    done, which for a refused upload with neither a link nor a kept original is
    the honest answer rather than a queue row nothing could ever drain. In all
    three cases `verdict` on the same response still says what the gate decided;
    the release does not touch it and never will.
    """
    if not challenge:
        return {}
    return {
        "challenged": challenge.get("challenged"),
        "challenger": challenge.get("challenger"),
        "challenge_reason": challenge.get("reason"),
        "challenged_at": challenge.get("decided_at"),
        "released": challenge.get("released"),
        "released_at": challenge.get("released_at"),
    }


def _queue_states(image_ids: List[str]) -> dict:
    """The same lookup for a whole page -- ONE query, never one per row.

    `{image_id: state}`, and an id with no queue row is simply absent rather than
    present with a null: the caller is a `.get()` either way and the difference
    matters at the other end, where "there is no row" and "there is a row saying
    nothing" must not draw the same thing. See `_queue_state` for why null is not
    `waiting`, and for why this never raises.
    """
    wanted = [key for key in {str(one or "").strip() for one in image_ids} if key]
    if not wanted:
        return {}
    try:
        rows = get_ingest_queue_store().for_ids(wanted)
    except Exception as exc:  # noqa: BLE001 -- the queue is not this screen's subject
        logger.warning("Could not read the ingest queue for this page: %s", exc)
        return {}
    return {key: row.get("state") for key, row in rows.items() if row.get("state")}


def _verdict_ahead(row: dict) -> Optional[int]:
    """How many jobs wait ahead of a challenged photograph's pending job, or None.

    The release queues the verdict job, so that is asked first, then intake. A
    photograph with neither pending has nothing ahead of it to report. Never
    raises: this is a column on a list, not its subject.
    """
    try:
        subject = visit_subject(row.get("dh_id"), row.get("source_url") or "",
                                row.get("image_id") or "")
    except ValueError:
        return None
    try:
        store = get_job_store()
        for step in ("verdict", "intake"):
            job = store.pending_for(step, subject)
            if job is not None:
                return store.ahead(step, job["job_id"]) if job["state"] == "waiting" else 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the job queue for %s: %s", subject, exc)
    return None


def _verdict_aheads(rows: List[dict], challenges: dict) -> dict:
    """`{intake_id: ahead}` for the challenged rows of a page: a few lookups, not one per row."""
    return {
        row["intake_id"]: ahead
        for row in rows
        if (challenges.get(row["intake_id"]) or {}).get("challenged")
        and (ahead := _verdict_ahead(row)) is not None
    }


def _queue_state(image_id: str) -> Optional[str]:
    """What `image_ingest_queue` currently says about one photograph, or None.

    None means there is no queue row, which is a different fact from `waiting`
    and must not be rendered as one: it is either a photograph nothing ever
    queued -- every refusal that has not been objected to, and every check taken
    through the standalone `POST /intake` door, which judges bytes and ingests
    nothing -- or one whose row has since been cleared.

    Keyed on the PHOTOGRAPH and not on this check, because the queue is: one row
    per `image_id`, ever. Two checks of the same bytes therefore report the same
    state, which is correct rather than a rounding -- there is one piece of work
    outstanding and both checks are looking at it.

    Never raises. A queue that cannot be read is a missing decoration on a screen
    whose subject is the verdict; the same never-fatal rule the intake row write
    follows, for the same reason -- an answer that reached the caller is worth
    more than a field on it.
    """
    key = str(image_id or "").strip()
    if not key:
        return None
    try:
        row = get_ingest_queue_store().get(key)
    except Exception as exc:  # noqa: BLE001 -- the queue is not this screen's subject
        logger.warning("Could not read the ingest queue state for %s: %s", key, exc)
        return None
    return (row or {}).get("state") or None


def _has_original(intake_id: str) -> bool:
    """Whether the bytes of a refused UPLOAD still exist anywhere.

    The only copy is the one `INTAKE_KEEP_ORIGINAL` keeps in
    `image_intake_photos.original`: a refusal by design embeds nothing, probes
    nothing and drops the bytes as soon as it has answered, which is what makes
    it cost $0.000776 and leave no trace. So a release of a refused upload stands
    or falls on that column, and this is the question asked before anything is
    queued -- `INTAKE_CHALLENGE_RELEASES`' own note in `app/config.py` says a
    release with neither a link nor an original must fail and say so rather than
    put a row in the queue that nothing can ever drain.

    **This reads the bytes to answer, and that is deliberate.** Two cheaper
    proxies were considered and both are wrong in the direction that matters.
    `IntakePhotoStore.have` only says a row exists, and a row exists for every
    kept THUMBNAIL -- 320px, which is not a photograph anything should embed and
    then call the corpus. `settings.intake_keep_original` only says what the
    deployment does today, and the rows on this screen were written under
    whatever it said at the time. Neither can tell a releasable refusal from an
    unreleasable one, and getting that wrong queues an undrainable row. A
    challenge is one person pressing one button about one photograph, so a single
    BYTEA read is the right price for an exact answer; `served` is what the store
    itself uses to say which copy a caller actually got.
    """
    try:
        found = get_intake_photo_store().get(intake_id, original=True)
    except Exception as exc:  # noqa: BLE001 -- see `_release_challenged`
        logger.warning("Could not look for the original of %s: %s", intake_id, exc)
        return False
    return bool(found and found.get("served") == "original" and found.get("content"))


# --- the two tables a release now touches beyond the queue -----------------------
#
# `image_pipeline` and `image_reviews` are both written from here, both never
# fatally, and both for reasons this route had no need of before the reorder.
# See the module docstring.

# What `_close_challenge_review` leaves in `note` when it closes a review nobody
# ruled on, and what `_open_challenge_review` reads to tell such a row apart from
# a real ruling.
#
# **A sentinel in a prose column is not a nice thing, and it is the only thing
# available.** `ReviewStore` offers no delete: a withdrawn challenge cannot take
# its review row away, it can only decide it, and `decide` demands a note. So the
# row ends up carrying `decision = 0` -- which every reader, `floor_stage_source`
# included, correctly treats as "this photograph may not have a reading" -- while
# the note is the only place saying that no person is behind it. Matching the
# exact sentence is how a later re-challenge knows it may reopen a row it would
# otherwise be forbidden to touch, because `open()` deliberately refuses to
# reopen anything head office has ruled on.
#
# If this ever has to survive an edit to the wording it wants a column of its own
# in `image_reviews` rather than a cleverer match. It is written down here so
# that whoever adds that column knows what it is replacing.
REVIEW_WITHDRAWN_NOTE = (
    "Closed without a ruling: the objection that put this photograph in front of head "
    "office was withdrawn before anybody looked at it. This is not a decision about the "
    "photograph. A fresh objection reopens the row."
)


def _pipeline_mark(image_id: str, state: str, **fields) -> None:
    """Move one photograph to a pipeline state. Never fatal, and often a no-op.

    `PIPELINE_STATE_ENABLED` off means the table is not being written at all and
    this returns having touched nothing -- not an error, and not worth a log line
    per photograph, because a deployment that turned it off knows it did.

    `PipelineStore.mark` already swallows its own database failures and its own
    bad arguments, so the `except` here is for the store's CONSTRUCTION rather
    than for the write: with no record database configured, reaching for the
    singleton is the part that raises. Same never-fatal rule as every other log
    write in this service, for the same reason -- an answer that reached the
    caller is worth more than a row.
    """
    key = str(image_id or "").strip()
    if not key:
        return
    if not get_settings().pipeline_state_enabled:
        return
    try:
        get_pipeline_store().mark(key, state, **fields)
    except Exception as exc:  # noqa: BLE001 -- a state note must not fail a decision
        logger.warning("Could not move %s to pipeline state %s: %s", key, state, exc)


def _open_challenge_review(image_id: str, intake_id: str, *, subject: str = "", provenance=None) -> None:
    """Put a released photograph on the head office queue. Never fatal.

    **This is a VETO being created, which is why it is written before the queue
    row rather than after it.** `floor_stage_source` will not give a photograph a
    floor reading while a review of it is open, so this row is the only thing
    standing between a sentence typed at a site and a permanent reading nobody
    checked. Of the two half-written states a crash between two writes can leave,
    a review with no queue row behind it is a reviewer being asked about a
    photograph that never went anywhere -- visible, harmless and rulable -- while
    a queue row with no review is the photograph racing towards a reading with the
    safeguard missing. The recoverable one goes second.

    `REVIEW_REQUIRED_FOR_CHALLENGE` off means a released photograph is treated
    like any other once the fraud check has cleared it, and only a fraud finding
    opens a review. That is the switch's whole meaning and this is where it is
    read: gate 5 applies its veto unconditionally to whatever rows exist, so the
    question of whether a challenge deserves a row has to be settled at the moment
    of the challenge. `REVIEW_QUEUE_ENABLED` off turns the queue off outright and
    takes this with it.

    **A row a withdrawal closed is REOPENED rather than opened.** `open()` refuses
    to touch a decided row, and that is right on its own terms -- gate 3 re-runs
    every time a neighbour lands in the corpus, and an `open()` that reopened
    would put an approved photograph back in front of a reviewer for ever -- but
    it means a photograph objected to, withdrawn and objected to again would find
    the closed row, quietly get no review at all, and go on being vetoed at gate 5
    by the `decision = 0` nobody meant as a ruling. So a row closed by a
    withdrawal, and only such a row, is reopened first; see
    `REVIEW_WITHDRAWN_NOTE`.

    Swallowed on every failure, and the log line says plainly what was lost: with
    `REVIEW_REQUIRED_FOR_CHALLENGE` on, a release whose review could not be opened
    is a photograph that may reach a floor reading unreviewed. The objection and
    the ingest are still worth more than this row -- the rule in this codebase is
    that a log write never fails an answer -- but the failure is not a quiet one.
    """
    settings = get_settings()
    if not settings.review_queue_enabled:
        return
    if not settings.review_required_for_challenge:
        logger.info(
            "REVIEW_REQUIRED_FOR_CHALLENGE is off, so the release of %s opens no review",
            intake_id,
        )
        return
    store = get_review_store()
    try:
        existing = store.get(image_id, subject=subject)
        if (
            existing is not None
            and existing.get("decision") is not None
            and str(existing.get("note") or "").strip() == REVIEW_WITHDRAWN_NOTE
        ):
            store.reopen(image_id, reason=REASON_CHALLENGE, subject=subject)
        store.open({
            "image_id": image_id,
            "subject": subject,
            **{key: (provenance or {}).get(key) for key in
               ("source_url", "dealer_id", "dh_id", "visit_date")},
            "reason": REASON_CHALLENGE,
            "intake_id": intake_id,
            # No `comparison_id`, and there may never be one. A dealer with no
            # neighbours in the corpus produces no pair at all, which is the
            # structural reason this queue is keyed on the photograph and
            # `image_approvals` could not have held it.
        })
    except Exception as exc:  # noqa: BLE001 -- an objection outlives its review row
        logger.warning(
            "Released %s but could not open a head office review for %s, so the photograph "
            "may reach a floor reading unreviewed: %s", intake_id, image_id, exc
        )


def _close_challenge_review(image_id: str, subject: str = "") -> Optional[str]:
    """Take a withdrawn objection's review back off the queue. Never fatal.

    Returns what happened in one word, for the withdrawal's message: `closed`,
    `kept` where a second ground keeps the row open, `decided` where head office
    has already ruled and there is nothing to undo, or None where there was no
    review at all or the queue is switched off.

    **A review opened for FRAUD survives a withdrawn challenge, and that is the
    rule this function exists to hold.** The two grounds are independent
    statements about the same photograph: the challenge says a person argued their
    way past the intake gate, the fraud finding says a comparison of the
    photograph matched something it should not have, and withdrawing the first
    says nothing whatever about the second. So the row is closed only when
    `challenge` is the ONLY ground on it. Anything else -- `fraud` beside it, or a
    ground this module has never heard of -- is left exactly where it stands.

    **`decision = 0` is being used here to mean "over", not "refused", and the
    note is the only place that distinction lives.** `ReviewStore` has no delete
    and this is what is available; both alternatives are worse. Leaving the row
    open parks a question about an objection that no longer exists in front of a
    reviewer, and every such row makes the queue less worth reading. Writing
    `approved = 1` would fabricate a clearance nobody gave. A cross is at least in
    the direction that can only ever withhold: the photograph is back to being a
    refusal nobody has argued through, it should not have a floor reading, and the
    veto `floor_stage_source` puts on a refused review is therefore the correct
    behaviour here rather than a side effect to apologise for. `reviewer` is left
    blank, deliberately, because no person decided this.
    """
    settings = get_settings()
    if not settings.review_queue_enabled:
        return None
    key = str(image_id or "").strip()
    if not key:
        return None
    store = get_review_store()
    try:
        existing = store.get(key, subject=subject)
        if existing is None:
            return None
        if existing.get("decision") is not None:
            # Head office has already ruled. A withdrawal does not unsay it: the
            # ruling was about the photograph, and the objection was only how the
            # photograph came to be in front of somebody.
            return "decided"
        grounds = [one for one in (existing.get("reasons") or []) if one]
        if grounds != [REASON_CHALLENGE]:
            return "kept"
        store.decide(key, approved=False, reviewer="", note=REVIEW_WITHDRAWN_NOTE, subject=subject)
    except Exception as exc:  # noqa: BLE001 -- the withdrawal already stands
        logger.warning("Withdrew the objection on %s but could not close its review: %s",
                       key, exc)
        return None
    return "closed"


def _pipeline_states(image_ids: List[str]) -> dict:
    """`{image_id: state}` for a whole page -- ONE query, never one per row.

    The same shape and the same bargain as `_queue_states` above it, against
    `image_pipeline` instead of the ingest queue, and keyed on the PHOTOGRAPH for
    the same reason: there is one place in the pipeline per photograph, ever, so
    two checks of the same bytes report the same one and that is correct rather
    than a rounding.

    An id with no pipeline row is ABSENT rather than present with a null. The
    caller is a `.get()` either way, and the difference is load-bearing at the
    other end: no row means nothing was ever recorded about this photograph --
    every check taken before the table existed, and every one taken with
    `PIPELINE_STATE_ENABLED` off -- which a screen must draw as "not known" and
    never as a state.

    Never raises, like every other decoration on this screen. The subject of the
    page is the verdict; a pipeline table that cannot be read costs a column and
    must not cost the page.
    """
    wanted = [key for key in {str(one or "").strip() for one in image_ids} if key]
    if not wanted:
        return {}
    if not get_settings().pipeline_state_enabled:
        return {}
    try:
        rows = get_pipeline_store().for_ids(wanted)
    except Exception as exc:  # noqa: BLE001 -- the pipeline is not this screen's subject
        logger.warning("Could not read the pipeline state for this page: %s", exc)
        return {}
    return {key: row.get("state") for key, row in rows.items() if row.get("state")}


def _review_reasons(image_ids: List[str]) -> dict:
    """`{image_id: reason}` for a whole page -- ONE query, never one per row.

    `ReviewStore.for_ids`, which is the batched lookup that store exists to
    provide, and the joined cell rather than the split list: `review_reason` on
    `IntakeCheck` is one line beside a refusal and not a row of chips, so the
    screen wants the `'; '`-joined string the column actually holds.

    Absent where no review was ever opened, which is the ordinary case and is NOT
    the same fact as a review that found nothing -- a review that cleared the
    photograph still carries the ground it was opened for, because that is what
    the reviewer was answering. The response model says so too.

    Never raises, for the reason `_queue_states` and `_pipeline_states` do not.
    """
    wanted = [key for key in {str(one or "").strip() for one in image_ids} if key]
    if not wanted:
        return {}
    if not get_settings().review_queue_enabled:
        return {}
    try:
        rows = get_review_store().for_ids(wanted)
    except Exception as exc:  # noqa: BLE001 -- the queue is not this screen's subject
        logger.warning("Could not read the head office queue for this page: %s", exc)
        return {}
    return {key: row.get("reason") for key, row in rows.items() if row.get("reason")}


# What a released photo's job carries about its visit: the verdict step reads
# these to draw the circle round it.
_VISIT_KEYS = ("visit_date", "latitude", "longitude", "location")


def _visit_meta(row: dict, subject: str) -> dict:
    """Where and when the challenged visit was, for its job's meta. Never raises.

    Copied from the visit's most recent intake job, which the feeder filled from
    the CRM row; the visit date on the intake row wins over it. A visit with no
    earlier job (a direct upload) carries what the intake row has, and the
    verdict step looks the position up by link.
    """
    carried: Dict[str, Any] = {}
    try:
        fed = get_job_store().latest_for("intake", subject)
    except Exception as exc:  # noqa: BLE001 -- the release must not fail on a lookup
        logger.warning("Could not read the earlier intake job of %s: %s", subject, exc)
        fed = None
    meta = (fed or {}).get("meta") or {}
    for key in _VISIT_KEYS:
        if meta.get(key) not in (None, ""):
            carried[key] = meta[key]
    visit_date = str(row.get("visit_date") or "").strip()
    if visit_date:
        carried["visit_date"] = visit_date
    return carried


def _relink(source_url: str, image_id: str) -> None:
    """Point a released link back at its photo in `image_urls`. Never fatal.

    The door logged the link `refused` with a blank image, and a described photo
    is released without being ingested again, so this is the only moment the
    link learns its image. `relink` touches only a blank row whose vector exists.
    """
    if not source_url:
        return
    try:
        get_url_record_store().relink(source_url, image_id)
    except Exception as exc:  # noqa: BLE001 -- the release goes ahead either way
        logger.warning("Could not relink %s to %s: %s", source_url, image_id, exc)


def _release_challenged(row: dict, intake_id: str) -> Optional[dict]:
    """Put an objected-to photograph onto the step queues. Never fatal.

    Three writes in the order they have to happen in, and the order is the one
    thing here worth arguing about:

      1. the bytes are located -- a link on the row, or the kept original;
      2. a job is added, `released_by='challenge'` in its meta: a verdict job when
         the photograph is already described (its link pointed back at it
         first), else an intake job with the door marked answered;
      3. `released` and `released_at` are stamped on the objection.

    **The job comes before the flag, which is the reverse of the obvious order,
    because `released` is a statement about the QUEUE and not about the
    person**: whether the objection put the photograph onto the queues. Either
    order has a window in which the process can die between two writes, so the
    only question is which half-written state is the more honest. Flag first
    leaves a row saying the photograph went through when nothing will ever judge
    it -- a loss invisible from every screen, because `released=1` is exactly
    what a successful release looks like. Job first leaves a photograph that is
    judged while the objection forgot to mention it: the work happens, one audit
    column is short, and `GET /api/v1/queues` shows the job plainly. The second
    is recoverable by looking. The first is not.

    Nothing here may fail the objection. A recorded objection is what this route
    exists to produce -- the only sentence a person contributes to a decision
    otherwise made entirely by arithmetic -- and it is worth more than a job,
    which objecting again recreates. So every failure is caught, logged at
    warning and swallowed, and the route answers `released` null or false rather
    than 500.

    Returns the objection row as it now stands, or None when nothing was written
    to it at all.
    """
    store = get_intake_challenge_store()
    image_id = str(row.get("image_id") or "").strip()
    if not image_id:
        # Impossible on a row this table wrote -- `image_id` is one of the three
        # things `intake_id` is hashed from -- and cheaper to refuse than to
        # queue a row keyed on nothing, which no later reader could ever match
        # to a photograph. `enqueue` would raise ValueError on it in any case.
        logger.warning("Intake check %s carries no image_id, so nothing can be released",
                       intake_id)
        return None

    if str(row.get("stage") or "").strip() == STAGE_LOCAL:
        # Refused by the free local check (gate 0): nothing was described, so a
        # fraud check would judge nothing and read as clean. The objection is
        # kept; nothing is released. The stage run of 2026-10-30 found a black
        # frame released, judged and sent to head office for want of this check.
        logger.info("Intake check %s was refused by the local check, so the challenge "
                    "is recorded and not released", intake_id)
        try:
            return store.release(intake_id, released=False)
        except Exception as exc:  # noqa: BLE001 -- a log must not fail the objection
            logger.warning("Could not record the unreleased challenge of %s: %s", intake_id, exc)
            return None

    source_url = str(row.get("source_url") or "").strip()
    if not source_url and not _has_original(intake_id):
        # False, not null: the question was reached and the answer is no. A
        # refused upload whose original was not kept has no bytes left anywhere
        # in this service, and no retry can change that.
        logger.warning(
            "Cannot release intake check %s: no source_url and no kept original", intake_id
        )
        try:
            return store.release(intake_id, released=False)
        except Exception as exc:  # noqa: BLE001 -- a log must not fail the objection
            logger.warning("Could not record the failed release of %s: %s", intake_id, exc)
            return None

    # **The veto goes on before the queue row, and the order is the point.**
    # `floor_stage_source` will not give a photograph a stage reading while an
    # OPEN review stands against it, and this is where that review is created for
    # a challenge. Written first because the alternative leaves a window --
    # between the job and the review -- in which the verdict worker can claim the
    # job, run gate 3, find nothing, and mark the photograph `cleared` with no
    # veto anywhere against it. A released photograph that reached a stage
    # reading without a person is the one outcome this whole gate exists to
    # prevent, and a few seconds is long enough for a worker polling every two.
    #
    # The reverse failure is harmless by comparison: a review opened for a
    # photograph that then fails to enqueue is a row in front of head office for
    # a photograph nobody will ingest, which is visible on the queue screen and
    # is closed by withdrawing the objection.
    subject = visit_subject(row.get("dh_id"), source_url, image_id)
    _open_challenge_review(image_id, intake_id, subject=subject, provenance=row)
    # And the cursor, so the funnel shows the photograph leaving `held` at the
    # moment somebody objects rather than whenever the verdict worker gets to it.
    _pipeline_mark(
        image_id, STATE_RELEASED, released=1, intake_id=intake_id,
        source_url=source_url,
        **{key: row.get(key) for key in ("dh_id", "dealer_id", "post_user", "visit_date")
           if row.get(key) not in (None, "")},
    )

    try:
        # Already described (its questionnaire exists): straight to the verdict
        # step. Not described -- a direct upload refused at the door in the request
        # was never read -- an intake job, with the door marked answered, so it is
        # described first; judging it blind would be a verdict on nothing.
        described = get_scene_record_store().get(image_id) is not None
        dh_id = row.get("dh_id")
        subject = visit_subject(dh_id, source_url, image_id)
        fields = dict(
            subject=subject,
            image_id=image_id,
            dh_id=dh_id,
            source_url=source_url,
            dealer_id=str(row.get("dealer_id") or ""),
            post_user=str(row.get("post_user") or ""),
        )
        # Where and when the visit was, so the verdict can draw its circle.
        carried = _visit_meta(row, subject)
        if described:
            # The door logged the link refused with no image; point it back at the
            # photo, or every lookup by link (the pairs, the circle's reference, the
            # stage gate) misses it.
            _relink(source_url, image_id)
            queued = get_job_store().add(
                "verdict",
                meta={**carried, "released_by": "challenge", "intake_id": intake_id},
                **fields,
            )
        else:
            queued = get_job_store().add(
                "intake",
                meta={**carried, "door_answered": True, "released_by": "challenge",
                      "intake_id": intake_id, "expected_content_id": image_id},
                **fields,
            )
    except Exception as exc:  # noqa: BLE001 -- an objection outlives a queue row
        logger.warning("Could not queue the released photograph %s: %s", image_id, exc)
        return None

    if not queued:
        # `enqueue` hands back a row in every ordinary outcome, including the two
        # it declines to touch. None means the upsert went nowhere AND the
        # read-back found nothing, so there is no queue row to claim there is.
        logger.warning("Nothing was queued for the released photograph %s", image_id)
        return None
    try:
        return store.release(intake_id)
    except Exception as exc:  # noqa: BLE001 -- the work is queued either way
        logger.warning(
            "Queued %s but could not record the release on %s: %s", image_id, intake_id, exc
        )
        return None


@router.post("/{intake_id}/challenge", response_model=IntakeCheck, tags=[TAG])
async def challenge_check(
    intake_id: str,
    reason: str = Form(
        ...,
        description="Why the gate is wrong, in the objector's own words. Required, and the "
                    "whole point of the row: a button press cannot correct a rule.",
    ),
    challenger: Optional[str] = Form(
        None, description="Who is objecting. A name, not an authenticated identity."
    ),
):
    """A field executive's objection to a refusal, which now releases the photograph.

    The intake gate is the one decision in this service with no person anywhere
    in it -- a photograph is refused in arithmetic and a third of a cent of model
    time, and the only party who was actually at the site never gets a say. This
    is that say.

    **The verdict stands as the gate reached it, and the photograph goes to the
    next stage anyway. Those are two facts and the row keeps both.** The
    `image_intake` row is not touched here, not now and not ever: it is the
    evidence the rules get re-fitted against, and a log recording what people
    wanted rather than what happened would be worth nothing to fit anything to.
    So a row that said `reupload` still says `reupload`, with the same reasons and
    the same primary reason it always had. What the objection adds is `released`
    and `released_at` in `image_intake_challenges` and a job on the step queues
    carrying `released_by='challenge'` -- a verdict job for a photograph already
    described, an intake job for one that is not -- with the gate SKIPPED,
    because asking the door a second time would refuse the very image this person
    has just won the argument about.

    It costs the full $0.002828 rather than the $0.000776 the door costs, spent
    because somebody standing at the site says the machine is wrong, which is the
    best evidence anything has at that point. `INTAKE_CHALLENGE_RELEASES` switches
    that half off: with it off this records the objection exactly as it used to
    and releases nothing, and `released` comes back null -- the question was never
    reached, which is not the same as false.

    **Only a refusal is released, and an objection to an ACCEPT is recorded
    without one.** Accepts can be objected to and that stays deliberate -- a
    person who thinks a photograph should have been sent back is reporting the
    same kind of mistake from the other side, and refusing to record it would
    only hide it. But that objection asks for the photograph to be kept OUT, so
    releasing it would be doing the opposite of what was asked, and for a check
    taken through the standalone `POST /intake` door -- which judges bytes and
    ingests nothing -- it would be a first ingest rather than a no-op. Where the
    accept came through `POST /main/ingest` there is a queue row already and
    `queue_state` on this response shows it. Checked against the enqueue
    contract, a release there would have been harmless but not free of side
    effects: a `waiting` row keeps its place and has its link, mime type,
    `intake_id` and `released_by` refreshed -- so the provenance column would be
    rewritten from the front door's `''` to `challenge` and a later count of what
    releases cost would be wrong; a `running` or `done` row is left alone and read
    back untouched; an `error` row goes back to `waiting` with its attempts kept.

    A release needs bytes to release. A refused UPLOAD has no link and the only
    copy of it is the original `INTAKE_KEEP_ORIGINAL` keeps, so with that off the
    release fails, `released` comes back false, and nothing is queued -- a row
    nothing could ever drain would be worse than an honest no.

    Objecting twice is not an error -- it replaces the earlier sentence with a
    fresh timestamp, and leaves an already-recorded release alone rather than
    unsaying it. `DELETE` withdraws the objection and takes the photograph back
    out of the queue if it has not started.

    Neither the release nor the enqueue can fail this request. A recorded
    objection is worth more than a queue row -- the row is recreatable and the
    sentence is not -- so a failure in either is logged and swallowed, and the
    answer says `released` false or null rather than 500.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to challenge.",
        )
    if not str(reason or "").strip():
        raise HTTPException(
            status_code=400,
            detail="An objection needs a reason -- it is what makes the row worth keeping.",
        )
    raw = await run_in_threadpool(get_intake_record_store().get, intake_id)
    if raw is None:
        raise HTTPException(status_code=404, detail="No intake check with that id.")
    # `get` hands back the stored row; `all` hands back a normalised one and this
    # response model is written against the second. Without this the timestamp is
    # a datetime and the two list columns are the empty string they are stored as.
    row = normalise(raw)

    challenge = await run_in_threadpool(
        get_intake_challenge_store().put,
        {
            "intake_id": intake_id,
            "challenged": True,
            "challenger": challenger,
            "reason": reason,
        },
    )
    with_photo = await run_in_threadpool(
        get_intake_photo_store().have, [intake_id]
    )

    # --- and now the release ------------------------------------------------
    #
    # Everything above is the objection and it is already saved. Everything below
    # is the second half, and it is allowed to fail: see `_release_challenged`.
    settings = get_settings()
    refused = bool(row.get("reupload_required")) or row.get("verdict") == "reupload"
    if not settings.intake_challenge_releases:
        logger.info("INTAKE_CHALLENGE_RELEASES is off, so %s was recorded and not released",
                    intake_id)
    elif not settings.ingest_queue_enabled:
        # There is nowhere to defer to. Left null rather than written false,
        # because false means the question was reached and answered no about THIS
        # photograph, and this is a deployment-wide switch saying the second phase
        # does not exist -- turning it on and objecting again is all it takes.
        logger.info("INGEST_QUEUE_ENABLED is off, so %s was recorded and not released",
                    intake_id)
    elif refused:
        released = await run_in_threadpool(_release_challenged, row, intake_id)
        if released:
            challenge = released
    else:
        # An objection to an ACCEPT, which asks for the photograph to be kept
        # out. Releasing it would be the opposite of what was asked; see the
        # docstring. Logged rather than passed over silently, because "why is
        # there no release on this row" is otherwise a question the log cannot
        # answer.
        logger.info(
            "Intake check %s was not a refusal, so the objection releases nothing", intake_id
        )

    # In the threadpool like every other read in this file: `_queue_state` is a
    # blocking primary-key select, and one of those on the event loop is one too
    # many.
    state = await run_in_threadpool(_queue_state, row.get("image_id") or "")
    return IntakeCheck(
        **row,
        has_photo=intake_id in with_photo,
        queue_state=state,
        **_challenge_fields(challenge),
    )


@router.delete("/{intake_id}/challenge", tags=[TAG])
async def withdraw_challenge(intake_id: str):
    """Withdraw an objection, back to nobody having said anything.

    Not the same as agreeing with the gate: unchallenged is the absence of a row
    in `image_intake_challenges`, and this is how an objector gets back to it.

    **It undoes the release too, as far as a release can be undone.** The job the
    release added to the step queues (found by its `released_by='challenge'` meta
    and this check's `intake_id`, so the visit's own jobs stay) is deleted, and
    only while it is still `waiting` -- so what this can withdraw is work that has
    not started. A job a worker is holding is not withdrawable, because the worker
    would then finish into nothing; a job already `done` is not withdrawable
    either, because deleting it is not undoing it -- the photograph has been
    checked whatever the table says.

    So the answer reports what actually happened rather than claiming a
    withdrawal that did not take effect: `dequeued` says whether the job was
    removed, and `queue_state` is the state it was found in -- `running`, `done`
    or `failed` where the photograph has gone too far to call back, null where
    the objection released nothing, which is the ordinary case for an objection
    filed while `INTAKE_CHALLENGE_RELEASES` was off. The objection itself is
    withdrawn in every one of those cases; only the second phase is not.

    The `image_intake` verdict is untouched here as well. It was never changed by
    the objection and there is nothing about it to put back.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to withdraw.",
        )
    # Read before the delete: the objection is keyed on the check and the
    # queue on the PHOTOGRAPH, so the `image_id` off the intake row is the
    # only join between the two. `image_intake` is append-only and nothing
    # ever removes a row from it, so a missing one here means an id that was
    # never a check rather than a check that has gone.
    raw = await run_in_threadpool(get_intake_record_store().get, intake_id)
    removed = await run_in_threadpool(
        get_intake_challenge_store().delete, intake_id
    )
    if not removed:
        raise HTTPException(status_code=404, detail="No objection recorded for that id.")

    image_id = str((raw or {}).get("image_id") or "").strip()
    # Never fatal, and the objection is already gone: a job that could not be
    # found or deleted is a photograph that gets judged after all, which is a
    # cost and not a corruption.
    found, dequeued = None, False
    try:
        found, dequeued = await run_in_threadpool(_withdraw_job, raw or {}, intake_id)
    except Exception as exc:  # noqa: BLE001 -- the withdrawal already stands
        logger.warning("Withdrew %s but could not take its job off the queues: %s",
                       intake_id, exc)

    # The review the objection created comes off with it. `_close_challenge_review`
    # is careful about which ones it may take: a row head office has already ruled
    # on is left alone, and one that ALSO carries a fraud ground stays open on that
    # ground -- the two are independent, and a withdrawn objection says nothing
    # about a duplicate photograph. It answers in one word which of those happened.
    review = (await run_in_threadpool(
        _close_challenge_review, image_id,
        visit_subject((raw or {}).get("dh_id"), (raw or {}).get("source_url") or "", image_id),
    )) if image_id else None
    if review == "kept":
        # Worth saying plainly rather than leaving the reviewer to wonder why a
        # withdrawn objection is still in front of them.
        logger.info(
            "Withdrew %s, but %s stays on the head office queue on the fraud ground",
            intake_id, image_id,
        )
    # And the cursor goes back to what it was before anybody objected -- but ONLY
    # from `released`. A photograph the verdict step has already carried on to
    # `in_review`, `cleared` or `staged` has been through gate 3 since the
    # objection was filed, and moving it back to `held` here would rewrite it
    # backwards past work that actually happened: the funnel would show a
    # photograph waiting at the door that is in fact in the corpus, and
    # `_standing_refusal` would then answer the next submission of it out of a
    # stored refusal that no longer describes where it is.
    #
    # Read before writing, because `_pipeline_mark` takes no conditional and
    # inventing one would put the rule in two places. A row that cannot be read
    # is left alone, which errs towards not rewriting.
    if image_id:
        current = (await run_in_threadpool(_pipeline_states, [image_id])).get(image_id)
        if current == STATE_RELEASED:
            _pipeline_mark(image_id, STATE_HELD, released=0)

    return {
        "withdrawn": True,
        "intake_id": intake_id,
        "image_id": image_id or None,
        "dequeued": dequeued,
        "queue_state": found,
        "review": review,
        "message": _withdrawal_message(found, dequeued),
    }


def _withdraw_job(raw: dict, intake_id: str) -> tuple:
    """Take the job this objection released off the step queues, if it can be.

    `(state, dequeued)`: the state the job was found in, or None when the
    objection released nothing, and whether it was deleted. Only a `waiting` job
    goes. Found by the meta the release wrote, so the visit's own jobs stay.
    """
    try:
        subject = visit_subject(raw.get("dh_id"), str(raw.get("source_url") or "").strip(),
                                str(raw.get("image_id") or "").strip())
    except ValueError:  # no visit, link or photo: nothing could have been released
        return None, False
    jobs = get_job_store()
    job = jobs.released_by_challenge(subject, intake_id)
    if job is None:
        return None, False
    if job["state"] != JOB_WAITING:
        return job["state"], False
    return JOB_WAITING, jobs.drop(job["job_id"])


def _withdrawal_message(state: Optional[str], dequeued: bool) -> str:
    """What a withdrawal did to the released job, in the words a person would use."""
    if dequeued:
        return ("The objection is withdrawn and the photograph's queued check is cancelled; "
                "it will not be judged on the objection's account.")
    if state == JOB_WAITING:
        return ("The objection is withdrawn, but its queued job could not be removed and the "
                "photograph will still be checked. See GET /api/v1/queues.")
    if state == JOB_RUNNING:
        return ("The objection is withdrawn. The photograph is being checked right now and "
                "cannot be called back; it will finish.")
    if state == JOB_DONE:
        return ("The objection is withdrawn. The photograph was already checked; withdrawing "
                "the objection does not undo that.")
    if state == JOB_FAILED:
        return ("The objection is withdrawn. The photograph's queued check failed, and the "
                "failed job is kept so somebody can see why.")
    return "The objection is withdrawn. Nothing was queued for this photograph."


@router.get("/challenges", response_model=IntakeChallengesResponse, tags=[TAG])
async def list_challenges(
    limit: int = Query(50, ge=1, le=500, description="How many objections to return"),
):
    """The queue this table exists for: refusals somebody says are wrong.

    Newest first, because a field executive waiting on an answer is waiting now.
    This is the list the intake rules should be re-fitted against --
    `scripts/refit_intake_framing.py` replays the photographs, and these are the
    ones a person has already told you the gate got wrong.
    """
    if not record_db_enabled():
        return IntakeChallengesResponse(challenges=[], total=0, saving=False)
    rows = await run_in_threadpool(
        get_intake_challenge_store().open_challenges, limit
    )
    total = await run_in_threadpool(get_intake_challenge_store().count, True)
    return IntakeChallengesResponse(
        challenges=[IntakeChallenge(**row) for row in rows],
        total=total,
        saving=True,
    )


def _pickers(store) -> Dict[str, Any]:
    """What the Turned away screen offers whatever the filter is."""
    # Read off the accounts that actually appear on a check rather than off all
    # 566,934 in the master; and the dealer box's suggestions with names, since a
    # list of bare account numbers is not something anybody can choose from.
    latest = store.recent_dealers(10)
    latest_names = names_for([{"dealer_id": one} for one in latest])
    return {
        "state_mix": states_present(store.dealer_ids()),
        "recent_dealers": [
            {"dealer_id": one, "dealer_name": latest_names.get(one) or None} for one in latest
        ],
    }

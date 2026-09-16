"""The two main APIs. Images come in as URLs.

Everything the service does is reachable through two calls:

* **POST /api/v1/main/ingest** -- put images into the database. Takes URLs (one
  or many) and downloads each one. What happens after that is now in two
  phases: the request runs the intake check -- the front door, one small model
  call -- and answers, and the embed and the fifty-eight-field vision probe
  happen afterwards off `image_ingest_queue`. The image bytes are *not* kept:
  the URL is the copy, recorded on the image vector as `source_url` and as a
  row in `image_urls`.
* **POST /api/v1/main/match** -- ask what the database already holds that looks
  like the image at this URL. Same input. Nothing is added to the corpus: the
  image is downloaded, embedded, compared and dropped. The *check* is recorded
  though -- one row per candidate in `image_matches`, joined to the ingest side
  by `candidate_image_id`, because "what did we compare this against, and what
  did we answer" is the question this service exists to be asked later.

**Ingest answers at the door, and the rest happens off a queue.** The caller
waits for the intake check and nothing else -- $0.000776 and one round trip,
where it used to wait for the check, an `embedContent` call and a probe whose
truncation retry is the long tail of this whole service, $0.002828 and three
round trips. An accepted photograph gets a row in `image_ingest_queue` and
comes back `status="queued"`, and ONE sequential worker drains that table in
`queued_at` order. A refused photograph is deliberately NOT queued: it waits
behind the door until a field executive objects, and `POST
/intake/{intake_id}/challenge` is what releases it into the same queue. A check
that could not be RUN is queued like an accept -- an outage must not be
recorded as a corpus of bad photography.

**The drainer runs with the auto watcher**, started and stopped by the same
switch, because both are background loops over one rate-limited Gemini account
and two switches is two ways to have half a pipeline running while a screen says
it is on. The consequence is the sentence an operator needs and nobody thinks to
write down: with the watcher off, `/main/ingest` still answers `queued`, the
rows still land, and not one of them is ever drained. `defer=0` on the request,
or INGEST_DEFER off, puts the whole ingest back inside the request.

Deferral is the ROUTE's decision and never the service's.
`EmbeddingService.ingest_image` still ingests in full and in line and still
answers `success` | `error` | `refused`; the fourth word, `queued`, is minted
here by the route that chose to defer. That division is load-bearing rather than
tidy: the auto watcher and the area fill-in call `ingest_image` and then COMPARE
immediately afterwards, so they need the vector present when the call returns,
and an empty circle does not read as a deferral -- it reads as a clean
photograph with no neighbours, which is the answer this service exists not to
give wrongly.

Both tables, and `image_scenes` beside them, live in `uzi_image_analysis`, the
PostgreSQL database this service owns; see app/core/record_db.py and
scripts/postgres_init.sql.

Neither call pays twice for the same link. `/main/match` looks the URL up in the
match log before it downloads anything and hands back the recorded answer when
that answer still applies -- see `_reusable`, which is where "still applies" is
defined and is the only interesting part of it. `/main/db/check` does the same
at the window level with `skip_seen`.

Each has a batch form driven straight off the visit database, which is what the
two screens under Visit Verification call: **POST /main/db/ingest** puts a window
of `dealerhistory.selfieimage_s3` into the corpus, and **POST /main/db/check**
runs the match over the same window and then indexes it -- checked first, written
second, so an image can never be its own match. They read the same window, are
priced by the same code, and the check reuses the single-image match body
verbatim -- see `_check_link`.

**Uploads are not accepted here.** The calling system already holds S3 links to
the visit selfies, and passing a link rather than 3 MB of multipart body means
the URL itself becomes part of the record -- which is the thing neither
`image_vectors` nor `scenes.csv` is keyed by, and the thing an auditor asks
for first.
The upload path still exists on the older, finer-grained routes
(`POST /api/v1/images`, `POST /api/v1/match`) for callers that only have bytes.
"""
import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from starlette.concurrency import run_in_threadpool

from app.api.v1.links import viewable_url
from app.config import get_settings
from app.core.budget import Budget
from app.core.costing import IMAGE_EMBED_TOKENS, Usage
from app.core.image_fetch import ImageFetchError, fetch_image, parse_urls
from app.core.geo import haversine_m
from app.core.image_fields import FIELDS
from app.core.image_id import InvalidImageIdError, content_id, validate_image_id
from app.core.ingest_queue import STATE_DONE, STATE_WAITING, get_ingest_queue_store
from app.core.intake_reuse import check_intake_once, last_check
from app.core.match_record import SELF_MATCH_MIN_SCORE
from app.core.match_record import TABLE as MATCH_TABLE
from app.core.uploads import UploadValidationError, validate_image
from app.core.url_record import TABLE as URL_TABLE
from app.core.vector_store_pg import TABLE as VECTOR_TABLE
from app.core.visit_db import VisitDatabaseError, get_visit_db, window_date
from app.models.schemas import (
    CorpusReport,
    DbIngestResponse,
    EmbedResponse,
    EmbedResult,
    IngestRecord,
    MainMatchResponse,
    MatchedImageRef,
    MatchRecord,
    MatchRecordsResponse,
    MixSlice,
    QueryImageRef,
    SceneComparison,
    UrlRecord,
    UrlRecordsResponse,
    UsageReport,
    VisitCheckCandidate,
    VisitRef,
    VisitCheckResponse,
    VisitCheckResult,
    VisitLinksResponse,
)
from app.services.embedding_service import EmbeddingService, get_embedding_service, usage_report

logger = logging.getLogger(__name__)

router = APIRouter()


# --- shared input handling ---------------------------------------------------


def _parse_json_object(raw: str, field: str) -> Dict[str, Any]:
    try:
        parsed = json.loads(raw) if raw and raw.strip() else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail=f"Invalid JSON in {field}")
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail=f"{field} must be a JSON object")
    return parsed


async def _load_url(url: str) -> Tuple[bytes, str]:
    """Download and validate one linked image. Raises ImageFetchError."""
    image_bytes, mime_type = await fetch_image(url)
    validate_image(image_bytes)
    return image_bytes, mime_type


def ingest_record(metadata: Optional[Dict[str, Any]]) -> Optional[IngestRecord]:
    """The ingest, as the vector's own metadata records it.

    Ingestion writes the whole record onto the vector -- where the image came
    from, when it was indexed, what the probe made of it and what the two model
    calls cost -- so this is a rename, not a lookup. A match hit is therefore
    complete on its own: nothing here needs a table, a local file, or a second
    query.

    None when the metadata carries no trace of an ingest, which is a vector
    written by something other than this service.
    """
    if not metadata:
        return None
    tokens = {
        name: metadata.get(name)
        for name in (
            "vision_input_tokens",
            "vision_output_tokens",
            "vision_thought_tokens",
            "image_embed_tokens",
            "total_tokens",
            "cost_usd",
        )
        if metadata.get(name) is not None
    }
    return IngestRecord(
        ingested_at=metadata.get("ingested_at"),
        source_url=metadata.get("source_url"),
        mime_type=metadata.get("mime_type"),
        content_sha256=metadata.get("content_sha256"),
        size_bytes=int(metadata.get("size_bytes") or 0),
        dimensions=int(metadata.get("dimensions") or 0),
        scene_status=metadata.get("scene_status"),
        vision_model=metadata.get("scene_model"),
        # `estimated` is always true for these: embedContent reports no usage,
        # so the embedding half is counted rather than billed.
        usage=UsageReport(**tokens, estimated=True) if tokens else None,
    )


def _as_usage(report: Optional[UsageReport]) -> Usage:
    """A reported usage back as a `Usage`, so it can be added to another one."""
    if report is None:
        return Usage(estimated=False)
    return Usage(
        vision_input_tokens=report.vision_input_tokens,
        vision_output_tokens=report.vision_output_tokens,
        vision_thought_tokens=report.vision_thought_tokens,
        image_embed_tokens=report.image_embed_tokens,
        estimated=report.estimated,
    )


def _batch_usage(results: List[Any]) -> UsageReport:
    """Add up what a batch cost, so the caller does not have to.

    Takes anything carrying a `.usage`: an `EmbedResult` from an ingest run, or
    a `VisitCheckResult` from a check run. Both are billed the same way and
    there is no second way to add them up.

    A failed item still contributes whatever it spent before failing -- a
    vision probe that answered before the upsert did not is billed either way.
    """
    totals = UsageReport(estimated=False)
    for result in results:
        usage = result.usage
        if usage is None:
            continue
        totals = UsageReport(
            vision_input_tokens=totals.vision_input_tokens + usage.vision_input_tokens,
            vision_output_tokens=totals.vision_output_tokens + usage.vision_output_tokens,
            vision_thought_tokens=totals.vision_thought_tokens + usage.vision_thought_tokens,
            image_embed_tokens=totals.image_embed_tokens + usage.image_embed_tokens,
            total_tokens=totals.total_tokens + usage.total_tokens,
            cost_usd=round(totals.cost_usd + usage.cost_usd, 8),
            estimated=totals.estimated or usage.estimated,
        )
    return totals


# --- API 1: ingest -----------------------------------------------------------


# What `image_ingest_queue.released_by` records about who put the row in the
# line. There is a third value, `challenge`, written by
# POST /intake/{intake_id}/challenge -- the only one that ever releases a
# REFUSED photograph. These two are the ordinary front door's, and they are kept
# apart because they answer different questions afterwards. `intake_accept` is a
# photograph new to the corpus that the door let through (or could not judge at
# all, which is queued the same way and told apart by its `image_intake` row's
# status, not by this column). `scene_fill` is the door never having spoken: the
# corpus already holds the vector and only the probe is outstanding, which is
# the half-ingest `ingest_image` completes for the price of its missing half --
# see `EmbeddingService._already_held`. Without the distinction, a count of what
# the gate admitted would silently include images the gate never saw.
_RELEASED_BY_DOOR = "intake_accept"
_RELEASED_BY_SCENE_FILL = "scene_fill"


def _stored_intake_id(image_id: str) -> str:
    """The `image_intake` key for the check just recorded, or ''.

    `_record_intake` writes the row and hands back nothing, and the key cannot
    be computed here instead: `intake_record` hashes (image_id, checked_at,
    source_url) and `checked_at` is stamped inside that write, so a second
    arrival of the same bytes gets a different `intake_id` and there is no way
    to guess which. So it is read back -- `last_check` is the newest row for
    this photograph and no new SQL belongs here.

    It buys the join, which is the only reason to spend the select: with
    `intake_id` on the queue row, a photograph waiting in the line can be traced
    to the verdict that let it in, and that is what
    `image_ingest_queue_idx_intake` exists for.

    Blank on any failure, and blank is a legal value for the column. A row with
    no `intake_id` still drains, because for this route the worker always has
    `source_url` to fetch the bytes from and the stored original is only the
    fallback a challenged UPLOAD needs. Losing an audit join is not worth
    failing an ingest over.
    """
    try:
        row = last_check(image_id)
    except Exception as exc:  # noqa: BLE001 -- a missing join must not fail an ingest
        logger.warning("Could not read back the intake row for image_id=%s: %s", image_id, exc)
        return ""
    # CHAR(64), so Postgres blank-pads it on read and an absent id comes back as
    # sixty-four spaces rather than ''. Stripped here for the same reason
    # `ingest_queue.normalise` strips it: an unstripped value is truthy.
    return str((row or {}).get("intake_id") or "").strip()


async def _ingest_at_the_door(
    service: EmbeddingService,
    image_bytes: bytes,
    mime_type: str,
    image_id: Optional[str],
    url: str,
    metadata: Dict[str, Any],
    with_scene: Optional[bool],
    settings,
) -> EmbedResult:
    """Phase one of a deferred ingest: decide, record, queue, and answer.

    Everything the caller waits for, and nothing it does not. The order is the
    economy, and each step is there to stop the next one being paid for:

        already in the corpus?   -> `reused`, zero bill, nothing queued
        the door, ONCE ever      -> one model call, $0.000776
        refused                  -> `refused`, and NOT queued
        accepted, or errored     -> queued, `queued`
        the queue will not take  -> ingested in line, with the door skipped

    **The corpus is asked with the service's own method, not a copy of it.**
    `_already_held` and `_reused` are reached into deliberately. The question
    "does this photograph already have a vector and a scene" has one right
    answer and one implementation, and the failure mode of a second copy here is
    not a crash but a slow drift in which the route and the service disagree
    about what the corpus holds. Calling `ingest_image` instead would give the
    same answer -- it returns `_reused` before spending anything -- but it would
    ask the two stores a second time, and that lookup is
    a remote call against an egress cap this project has already exhausted once.
    One lookup, two private methods, and the coupling stated rather than hidden.

    **A half-held photograph skips the door.** Vector present, scene missing:
    `ingest_image` runs the probe and not the embed, and the gate does not run
    at all because the image is not new to the corpus (`_intake(new=...)`). That
    outstanding probe is the expensive, slow half, so it is queued like any
    other work -- under `scene_fill`, because nothing about the door was decided
    here and a queue row claiming otherwise would be a lie in an audit column.

    **An errored check is queued, not refused.** `check_intake_once` turns a
    Gemini outage into `status="error"` with no verdict, and this treats that
    exactly as an accept. A refusal is a finding about the photograph; an outage
    is a finding about the network, and filing the second as the first is how a
    bad afternoon becomes a corpus of supposedly bad photography that somebody
    later re-fits thresholds against.

    **A queue that will not take the row must not lose the photograph.** If the
    enqueue raises -- no record database, the table unreachable, the login not a
    member of the owning role -- this falls back to a full in-line ingest with
    `with_intake=False`, because the door has already run and been paid for and
    running it again would spend $0.000776 to be told the same thing. The caller
    then waits longer than it asked to, which is the right way round: a slow
    answer is recoverable and a photograph nobody ever embeds is not.

    **A `done` row for a photograph the corpus does not hold is requeued.** The
    queue's PRIMARY KEY is the photograph and not the event, so `enqueue`
    deliberately leaves a finished row alone -- otherwise every re-submission of
    a link would buy the embed again. But the two stores have just been asked
    and they do not hold this vector, so a `done` row here is the record of an
    ingest that did not survive, and without the requeue that photograph could
    never be put in the line again by anything.

    The returned `EmbedResult` is the service's own shape for three of the four
    outcomes -- `_reused` and `_refused` build them -- so no caller sees a new
    shape for an old outcome. Only `queued` is minted here, and it carries
    `embedded=False`, no `dimensions` and no `scene`, because none of those
    exists yet.
    """
    # Two ids, and they are not always the same one. `resolved_id` is what the
    # corpus and the queue file this photograph under, which honours a caller's
    # supplied `image_ids`; `content_key` is the hash of the bytes, and it is
    # what `_record_intake` writes into `image_intake.image_id` whatever the
    # caller asked for. So the door's lookup has to use the hash: pass a
    # supplied id to `check_intake_once` and it finds no stored row, re-buys the
    # check on every arrival, and the "once per photograph, ever" guarantee
    # quietly stops holding.
    content_key = content_id(image_bytes)
    resolved_id = image_id or content_key

    # The same expression `ingest_image` uses. `with_scene` can only ever switch
    # the probe off -- a request cannot turn on a vision client the install was
    # started without -- so this is what decides whether a missing scene counts
    # as work outstanding.
    want_scene = with_scene is not False and bool(settings.scene_analysis_enabled)
    held, stored_scene = await service._already_held(resolved_id, want_scene)
    if held is not None and (stored_scene is not None or not want_scene):
        # Nothing to queue and nothing to buy. Answered off what is stored,
        # exactly as an in-line ingest answers it.
        return service._reused(resolved_id, held, stored_scene, want_scene)

    intake = None
    if held is None and settings.intake_gate_ingest:
        # The gate in front of the corpus, on bytes new to it. `check_intake_once`
        # is the difference between this and the in-line path: the same
        # photograph arriving under a second link is answered from the stored
        # row, at `stage="reused"` and a bill of nothing, instead of paying
        # $0.000776 to be told the same thing again.
        intake, reused_verdict = await check_intake_once(
            image_bytes, mime_type, settings, image_id=content_key
        )
        if intake.status == "disabled":
            # INTAKE_ENABLED off. The service reads that as "no gate applies",
            # and so does this: a disabled door has no verdict to act on.
            intake = None
        elif not reused_verdict:
            # `image_intake` counts CHECKS, and a reused verdict was not one --
            # its row is already there, and a second copy would inflate every
            # refusal rate computed off that table. Called rather than copied:
            # the method is forty lines of identity resolution and thumbnail
            # handling. In a threadpool because it writes a row, may store the
            # original bytes, and can reach the CRM over the network to resolve
            # who filed the visit; it swallows its own failures.
            await run_in_threadpool(
                service._record_intake, intake, image_bytes, mime_type, metadata
            )

    if intake is not None and intake.reupload_required:
        # The photograph stops here. Not an error -- the check ran, answered, and
        # the answer was no -- and NOT queued: it waits behind the door until
        # somebody objects, and POST /intake/{intake_id}/challenge is what
        # releases it into the queue. Built by the service so that a refusal off
        # the deferred path is byte-identical to one off the in-line path.
        return service._refused(resolved_id, intake, Usage(estimated=False) + intake.usage)

    usage = Usage(estimated=False)
    if intake is not None:
        usage = usage + intake.usage
    # `held is not None` at this point means vector-yes, scene-no: the door was
    # never asked, so the row must not claim it was.
    released_by = _RELEASED_BY_SCENE_FILL if held is not None else _RELEASED_BY_DOOR
    intake_id = ""
    if intake is not None:
        intake_id = await run_in_threadpool(_stored_intake_id, content_key)

    try:
        row = await run_in_threadpool(
            get_ingest_queue_store().enqueue,
            {
                "image_id": resolved_id,
                "intake_id": intake_id,
                "source_url": url,
                "mime_type": mime_type,
                "released_by": released_by,
                # Three-state on purpose. None is written NULL and means "the row
                # never said", which the worker reads as "follow
                # SCENE_ANALYSIS_ENABLED"; passing False where the caller said
                # nothing would turn every queued ingest into the $0.000181
                # vector-only path instead of the $0.002828 full one.
                "want_scene": with_scene,
                # The caller's own metadata, carried through so the worker's
                # ingest writes the same record onto the vector that an in-line
                # ingest would have -- `source_url`, the identity a watcher run
                # already resolved, and whatever else the request supplied.
                "meta": metadata,
            },
        )
    except Exception as exc:  # noqa: BLE001 -- a slow answer beats a lost photograph
        logger.warning(
            "Could not queue image_id=%s; ingesting it in line instead: %s", resolved_id, exc
        )
        return await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=mime_type,
            image_id=image_id,
            metadata=metadata,
            with_scene=with_scene,
            # Load-bearing. The door has already run on these bytes and been
            # paid for; without this the gate runs a second time -- the image is
            # still new to the corpus, so the `not new` guard does not save us --
            # and on a released photograph it would refuse the very image
            # somebody has just won an argument about.
            with_intake=False,
        )

    state = str((row or {}).get("state") or STATE_WAITING)
    if state == STATE_DONE:
        try:
            if await run_in_threadpool(get_ingest_queue_store().requeue, resolved_id):
                state = STATE_WAITING
        except Exception as exc:  # noqa: BLE001 -- never fatal; the row is reported either way
            logger.warning("Could not requeue the finished row for %s: %s", resolved_id, exc)

    logger.info("image_id=%s queued for the second phase (%s, %s)", resolved_id, state, released_by)
    message = None
    if intake is not None and intake.status == "error":
        # The one queued outcome a person has to be told about: the door could not
        # be run at all. Said on the result rather than only in a log, because the
        # photograph is going into the corpus unjudged and whoever reads this
        # answer is the last person in a position to notice.
        message = (
            "The intake check could not be run (%s); the photograph was queued anyway."
            % (intake.message or "no reason given")
        )
    return EmbedResult(
        image_id=resolved_id,
        status="queued",
        queued=True,
        queue_state=state,
        # No `embedContent` call was made and there is no vector, so there are no
        # `dimensions` and no `scene` either. A caller reading `embedded` as "is
        # there anything to search against yet" gets the right answer.
        embedded=False,
        message=message,
        source_url=url,
        url=url,
        # What the door cost, which for a reused verdict is a genuine zero. The
        # embed and the probe are not counted here because they have not happened
        # yet; the queue row is where the rest of the bill gets spent.
        usage=usage_report(usage, settings),
    )


@router.post(
    "/ingest",
    response_model=EmbedResponse,
    status_code=status.HTTP_200_OK,
    tags=["Main API 1 - Ingest"],
)
async def ingest(
    request: Request,
    # Empty string rather than None, so the field carries a `default` in the
    # schema. Swagger UI invents a value for any box that has no default -- the
    # literal "string" -- and then submits it, because the box is not empty.
    urls: str = Form(
        default="",
        description="Image URLs to download and index. One, or many: a JSON array, "
                    "or URLs separated by commas, spaces or newlines.",
    ),
    image_ids: str = Form(
        default="",
        description="Optional comma-separated ids, one per URL, in the order given. "
                    "Omit to file each image under a hash of its own bytes, which deduplicates "
                    "the same picture arriving from two links.",
    ),
    metadata: str = Form(
        default="{}", description="Optional JSON object, applied to every image in the request"
    ),
    scene: Optional[bool] = Form(
        default=None,
        json_schema_extra={"default": get_settings().scene_analysis_enabled},
        description="Read each image's scene with the vision probe; defaults to "
                    "SCENE_ANALYSIS_ENABLED. False is the vector-only path, about "
                    "one fifteenth of the cost. It can only switch the probe off.",
    ),
    defer: Optional[bool] = Form(
        default=None,
        json_schema_extra={"default": get_settings().ingest_defer},
        description="Answer as soon as the intake check has decided and leave the embed and the "
                    "vision probe to the background worker; defaults to INGEST_DEFER. What the "
                    "caller gains is the wait -- one small model call, $0.000776, instead of an "
                    "embed and a fifty-eight-field probe at $0.002828. What it gives up is the "
                    "vector: a deferred image comes back status=`queued` with no `dimensions` "
                    "and no `scene`, and cannot be searched against until the drainer reaches "
                    "it. False ingests in line and returns the whole answer, which is what a "
                    "caller that compares against the corpus immediately afterwards needs. "
                    "Unlike `scene` this can switch its phase ON as well as off -- deferring "
                    "needs nothing the install might not have -- but it is ignored when "
                    "INGEST_QUEUE_ENABLED is off, because then there is nothing to drain the "
                    "row.",
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Check images at the front door and queue them for the vector database.

    One URL or many, in one field, e.g.
    `https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png`

    **What the caller waits for is the front door and nothing more.** Each image
    is downloaded, its bytes hashed, and the intake check run on it -- one small
    model call, $0.000776 -- and then the answer goes out. The embed and the
    fifty-eight-field vision probe do not happen in this request any more: an
    accepted photograph gets a row in `image_ingest_queue` and comes back
    `status="queued"`, and one sequential background worker does the rest in
    `queued_at` order. That is the difference between waiting on three model
    calls and waiting on one, and it matters because the caller on the other end
    is a field executive holding a phone at a site whose only question is
    whether the photograph was any good.

    So a queued result has **no vector and no scene yet**: `dimensions` and
    `scene` are empty and the image cannot be searched against until the worker
    reaches it, normally within the minute. `defer=0` puts the whole ingest back
    inside the request, which is what a caller that intends to compare against
    the corpus immediately afterwards has to ask for.

    The intake check is paid for **once per photograph, ever.** `image_id` is a
    hash of the bytes, so the same picture arriving under a second link -- which
    in this corpus is not an edge case but the thing the service exists to find
    -- is answered from the `image_intake` row already stored, at
    `intake.stage="reused"` and a bill of nothing. A photograph the corpus
    already holds does not even reach the door: it comes back `reused` with a
    zero bill, exactly as before.

    **A refusal is not queued.** The gate declining a photograph returns
    `status="refused"` with the sentence written for whoever has to take it
    again, and nothing is embedded or probed -- the photograph waits behind the
    door. What releases it is a field executive objecting:
    `POST /intake/{intake_id}/challenge` records the objection, leaves the
    verdict exactly as it stands (the refusal is the evidence a re-fit reads)
    and puts the photograph into the same queue. A check that could not be RUN
    is a different thing and is queued like an accept: an outage must not be
    recorded as a corpus of bad photography.

    **The drainer runs with the auto watcher.** This is the sentence an operator
    needs and nobody thinks to write down: the worker is started and stopped by
    the auto watcher, so with the watcher off this route still answers `queued`,
    the rows still land, and not one of them is ever drained. A run that reports
    every image queued while the corpus never grows is that, and starting the
    watcher is the fix.

    **The downloaded bytes are not kept.** The URL they came from is the copy,
    and it is recorded twice: on the vector as `source_url`, and as a row in the
    URL log. So `url` on each result is that same link -- where the image
    actually lives -- and this server has no file route to offer instead. The
    one exception is a photograph the door refused: with INTAKE_KEEP_ORIGINAL on
    its bytes are kept in `image_intake_photos`, because a refused image is
    never ingested and nothing else here will ever hold a copy of it -- and
    because that copy is what makes a challenged upload ingestable at all once
    its link has expired.

    One bad item does not fail the request. Every URL gets its own entry in
    `results`, in the order it was submitted, with `status` one of four words:
    `success`, `error`, `refused` or `queued`. `total_processed` counts the
    first and `total_failed` the second, and the two therefore **do not add up
    to the number of results** -- `refused` and `queued` are counted by neither,
    because neither is something having gone wrong and neither is a vector in
    the index, and `EmbedResponse` has no field for them. Each result carries
    its own `status`, which is the only place those two outcomes are counted. A
    dead link is still logged, which is the point of logging URLs at all.
    """
    settings = get_settings()
    base_metadata = _parse_json_object(metadata, "metadata")

    try:
        links = parse_urls(urls)
    except ImageFetchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    total = len(links)
    if total == 0:
        raise HTTPException(status_code=400, detail="Supply at least one image URL in `urls`")
    if total > settings.max_batch_size:
        raise HTTPException(
            status_code=400,
            detail=f"{total} URLs exceeds the maximum batch of {settings.max_batch_size}",
        )

    ids: List[Optional[str]] = [None] * total
    if image_ids and image_ids.strip():
        supplied = [i.strip() for i in image_ids.split(",")]
        if len(supplied) != total:
            raise HTTPException(
                status_code=400,
                detail=f"image_ids ({len(supplied)}) must match the number of URLs ({total})",
            )
        for given in supplied:
            try:
                validate_image_id(given)
            except InvalidImageIdError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        ids = list(supplied)

    # Decided once for the whole request rather than per image: one field, one
    # answer, and a batch whose items were half deferred would be reporting two
    # different meanings under one `total_processed`.
    deferring = settings.ingest_defer if defer is None else bool(defer)
    if deferring and not settings.ingest_queue_enabled:
        # Two switches that fail in different directions -- see
        # INGEST_QUEUE_ENABLED in app/config.py. With no queue and no worker, a
        # deferred photograph would be one accepted at the door and then
        # dropped, so the whole ingest runs in line whatever INGEST_DEFER says.
        # At warning because the caller asked for a behaviour it is not getting.
        logger.warning(
            "INGEST_DEFER is on but INGEST_QUEUE_ENABLED is off; "
            "ingesting %d image(s) in line instead",
            total,
        )
        deferring = False

    def label(index: int) -> str:
        """A name to report an item under when it failed before it got an id."""
        if ids[index]:
            return ids[index]
        # The last path segment, which is what a person recognises in a list of
        # signed S3 links; the whole URL is on the result anyway.
        return links[index].split("?", 1)[0].rsplit("/", 1)[-1] or f"url-{index}"

    async def process(index: int) -> EmbedResult:
        url = links[index]
        item_metadata = dict(base_metadata)
        item_metadata["source_url"] = url
        try:
            image_bytes, mime_type = await _load_url(url)
        except UploadValidationError as exc:
            # ImageFetchError is a subclass, so a dead link lands here too.
            failed = EmbedResult(
                image_id=label(index), status="error", source_url=url, message=str(exc)
            )
            await service.record_url(url, failed, metadata=item_metadata)
            return failed

        if deferring:
            # Phase one only: the door decides, the row goes in the line, and the
            # embed and the probe are the worker's problem. Deferral lives here
            # and not in the service on purpose -- see the module docstring.
            result = await _ingest_at_the_door(
                service,
                image_bytes=image_bytes,
                mime_type=mime_type,
                image_id=ids[index],
                url=url,
                metadata=item_metadata,
                with_scene=scene,
                settings=settings,
            )
        else:
            result = await service.ingest_image(
                image_bytes=image_bytes,
                mime_type=mime_type,
                image_id=ids[index],
                metadata=item_metadata,
                with_scene=scene,
            )
        result.source_url = url
        if result.status in ("success", "queued"):
            # The URL is the copy. There is nothing else to point at -- and a
            # queued image needs it quite as much as an indexed one does, since
            # the link is the only way back to the photograph while it waits.
            result.url = url
        await service.record_url(
            url,
            result,
            size_bytes=len(image_bytes),
            mime_type=mime_type,
            metadata={
                **item_metadata,
                "content_sha256": content_id(image_bytes, prefix="sha")[4:],
            },
        )
        return result

    # One image at a time, in the order they were given. Every image is a vision
    # call and two embed calls against one rate-limited Gemini account, so running
    # several at once did not make the run faster -- it moved the queue from here
    # into the API and turned a clean 429 into a run that failed in the middle.
    # In order, so `results[i]` is `urls[i]` with no sort to get wrong.
    ordered = [await process(index) for index in range(total)]

    # Four outcomes, and only two of them answer "did this work". `total_failed`
    # counts errors and nothing else: it used to be `len(ordered) - succeeded`,
    # which reported ten queued images as ten failures -- a working two-phase
    # ingest rendering as a 100%-failure screen -- and reported a refusal as a
    # failure too, though nothing went wrong there either and the answer was
    # simply no. Folding `queued` the other way would be worse still: it would
    # tell the caller a vector exists that it could search against. So these two
    # numbers deliberately do not sum to `len(results)`, `EmbedResponse` carries
    # no field for the other two, and each result's own `status` is where a
    # queued or a refused image is counted. Said in the route docstring as well,
    # because a screen adding the two up is the thing this breaks.
    succeeded = sum(1 for r in ordered if r.status == "success")
    failed = sum(1 for r in ordered if r.status == "error")
    return EmbedResponse(
        results=ordered,
        total_processed=succeeded,
        total_failed=failed,
        usage=_batch_usage(ordered),
    )


# --- API 2: match ------------------------------------------------------------


class _Examined:
    """One image, searched and read, before any verdict has been taken.

    The split exists for the batch check. A single check can decide as soon as it
    has searched, because the corpus is everything it compares against; a run of
    250 cannot, because the other 249 images in the run are also things it has to
    be compared against and none of them is in the corpus. So examining, deciding
    and logging are three steps, and the batch inserts its own candidates between
    the first and the second.

    `embedding` is why this class exists rather than a tuple of five things: it is
    the query's own vector, kept so the batch can compare images against each
    other without paying `embedContent` twice for the same bytes.
    """

    __slots__ = ("query", "refs", "query_scene", "query_visit", "ranked_by", "usage", "embedding")

    def __init__(self, query, refs, query_scene, query_visit, ranked_by, usage, embedding):
        self.query = query
        self.refs: List[MatchedImageRef] = refs
        self.query_scene = query_scene
        self.query_visit: Optional[VisitRef] = query_visit
        self.ranked_by = ranked_by
        self.usage = usage
        self.embedding: List[float] = embedding


def _visit_ref(detail) -> Optional[VisitRef]:
    return VisitRef(**detail.to_dict()) if detail is not None else None


def _days_apart(left: Optional[str], right: Optional[str]) -> Optional[int]:
    """Whole days between two visit dates, unsigned. None if either is missing.

    Both come out of the database as `YYYY-MM-DD` (or a timestamp that starts
    that way), so the first ten characters are the day and parsing further would
    only invent precision the comparison does not use.
    """
    try:
        a = datetime.strptime(str(left).strip()[:10], "%Y-%m-%d").date()
        b = datetime.strptime(str(right).strip()[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError, AttributeError):
        return None
    return abs((a - b).days)


async def _attach_visits(
    link: str, refs: List[MatchedImageRef]
) -> Optional[VisitRef]:
    """Join the query and every candidate back to `dealerhistory`, in one query.

    This is what turns a similarity into a finding. The score says two selfies
    are the same photograph; the visit says whether that is one site logged twice
    on one afternoon or the same picture filed for two visits a month and forty
    kilometres apart. The screen was reporting the first half and leaving the
    reader to assume the second.

    Joined at match time on the S3 link rather than copied onto the vector at
    ingest, because the corpus already holds tens of thousands of vectors written
    without any of this and re-embedding them to add it would cost about $167.
    The link is on every vector already, and it is the key.

    **One query, and it is not a cheap one.** `dealerhistory.selfieimage_s3`
    carries no index, so this is a scan -- about four seconds against 3.3M rows,
    whether it is asked about one link or sixty. That is affordable once per match
    beside a vision call, and it is why the batch check does not do it at all: a
    250-link run would spend a quarter of an hour scanning. An index on that
    column would make it immediate, and is worth asking the database owner for.

    Never raises. A firewall between here and the visit database, or credentials
    that have lapsed, must not turn a working match into a 500 -- the match is the
    answer and the visit is context, so a failure is logged and the fields stay
    null.

    Returns the query's own visit; the candidates are annotated in place.
    """
    def source_of(ref: MatchedImageRef) -> Optional[str]:
        # `url` is the source link now that nothing is served from this disk, and
        # it is also what the match log stores as `candidate_url` -- so one
        # accessor covers a live check and one read back from the log.
        return ref.url or (ref.ingest.source_url if ref.ingest else None)

    links = [link] + [url for url in (source_of(ref) for ref in refs) if url]
    try:
        details = await run_in_threadpool(get_visit_db().details_for_urls, links)
    except VisitDatabaseError as exc:
        logger.warning("Could not read the visits behind this match: %s", exc)
        return None
    except Exception as exc:  # pragma: no cover - driver or network
        logger.warning("Unexpected failure reading the visit rows: %s", exc)
        return None

    query_detail = details.get(link.strip())
    for ref in refs:
        detail = details.get((source_of(ref) or "").strip())
        ref.visit = _visit_ref(detail)
        if detail is None or query_detail is None:
            continue
        if detail.has_fix and query_detail.has_fix:
            ref.distance_m = round(
                haversine_m(
                    query_detail.latitude,
                    query_detail.longitude,
                    detail.latitude,
                    detail.longitude,
                ),
                1,
            )
        ref.days_apart = _days_apart(query_detail.visit_date, detail.visit_date)
    return _visit_ref(query_detail)


async def _examine_link(
    request: Request,
    service: EmbeddingService,
    settings,
    *,
    link: str,
    image_bytes: bytes,
    mime_type: str,
    alternatives: int,
    filter_dict: Optional[Dict[str, Any]],
    with_scene: bool,
    with_visit: bool = False,
    exclude_ids: Optional[List[str]] = None,
) -> _Examined:
    """Embed one image, search the corpus, and read its scene. No verdict, no log.

    Everything `POST /main/match` does up to the point where the threshold is
    applied. Both callers run exactly this, so the search, the scene re-rank and
    the candidate records cannot differ between a single check and a batch one.

    `exclude_ids` is how a run that indexes as it goes keeps its own output out of
    its own searches: without it, image 40 finds image 12 of the same run in the
    corpus and the answer reads as "already indexed" when what actually happened
    is "submitted twice in this window". The batch pass is what should report
    that, and it names the pair properly.

    `with_visit` joins each link back to the visit it was logged for -- see
    `_attach_visits`, and note the cost there. On for the single check, off for
    the batch.
    """
    query = QueryImageRef(
        image_id=content_id(image_bytes),
        source="url",
        source_url=link,
    )

    # Fetch one more than asked for: when nothing clears the bar the top
    # candidate is demoted into the alternatives, and the caller should still
    # get the number of rows they asked to see.
    embedding, hits = await service.search_with_embedding(
        image_bytes=image_bytes,
        mime_type=mime_type,
        top_k=alternatives + 1,
        filter_metadata=filter_dict,
        exclude_ids=exclude_ids,
    )
    usage = Usage(image_embed_tokens=IMAGE_EMBED_TOKENS)

    query_scene = None
    comparisons: Dict[str, Any] = {}
    ranked_by = "image"
    if with_scene:
        query_scene, probe_usage = await service.analyse(image_bytes, mime_type)
        usage = usage + probe_usage
        if query_scene is not None and hits:
            # No usage to add: the comparison is the structured fields, read off
            # records already in hand, and costs no model call.
            compared = await service.compare_to_scene(query_scene, hits)
            hits = [item for item, _ in compared]
            comparisons = {item.image_id: comparison for item, comparison in compared}
            ranked_by = "combined"

    def to_ref(hit) -> MatchedImageRef:
        # The link the candidate was ingested from, which is where its bytes
        # still live -- this service keeps none of its own.
        candidate_url = (hit.metadata or {}).get("source_url")
        comparison = comparisons.get(hit.image_id)
        return MatchedImageRef(
            image_id=hit.image_id,
            url=viewable_url(hit.metadata),
            score=hit.score,
            metadata=hit.metadata,
            # The ingest that put this image here, read off the same metadata
            # the search already returned: no extra query.
            ingest=ingest_record(hit.metadata),
            scene=hit.scene,
            comparison=SceneComparison(**comparison.to_dict()) if comparison else None,
            # Compared against the link being checked, not against the query's
            # image id -- see `_same_link`. Marked on every candidate rather than
            # only the winner, because a link already in the corpus can surface
            # at any rank once the scene evidence has re-ranked the list.
            same_url=_same_link((hit.metadata or {}).get("source_url"), link, hit.score),
        )

    refs = [to_ref(hit) for hit in hits]
    query_visit = await _attach_visits(link, refs) if with_visit else None
    return _Examined(query, refs, query_scene, query_visit, ranked_by, usage, embedding)


def _same_link(candidate_url: Optional[str], query_url: str, score: Optional[float]) -> bool:
    """Whether a candidate is the link being checked, found again in the corpus.

    Two conditions, and both are load-bearing:

    * **The score is at least `SELF_MATCH_MIN_SCORE`.** Identity is what is being
      claimed, so the similarity has to support it.
    * **The URLs are equal**, compared as trimmed strings -- the same notion of
      "one link" the URL log is keyed by and `_deduped` dedupes on, so all three
      agree. A re-signed S3 URL is a different link here exactly as it is there,
      and that is the conservative direction: being wrong the other way would
      label a genuine duplicate as the image finding itself and hide it.
    """
    if not candidate_url or score is None:
        return False
    if float(score) < SELF_MATCH_MIN_SCORE:
        return False
    return candidate_url.strip() == (query_url or "").strip()


def _best_by_image_score(
    refs: List[MatchedImageRef], *, skip_self: bool = False
) -> Optional[MatchedImageRef]:
    """The strongest image-vector hit in the list -- which is not `refs[0]`.

    `refs` arrives in *display* order, and once the scene evidence has re-ranked
    it that order is by `combined_score`. The threshold is calibrated on the
    image score alone, so the candidate it applies to has to be asked for rather
    than read off the front of the list. A genuine 0.93 photograph-to-photograph
    match that a weak scene agreement pushed to rank 2 is still a 0.93 match, and
    testing rank 0's 0.86 against a 0.90 bar reports that picture as clean.

    `skip_self` drops the query's own copy of itself -- see `_same_link`.
    """
    pool = [
        ref
        for ref in refs
        if ref.score is not None and not (skip_self and ref.same_url)
    ]
    if not pool:
        return None
    return max(pool, key=lambda ref: float(ref.score))


class _Verdict:
    """What the threshold decided, and the numbers it was decided from."""

    __slots__ = ("primary", "rest", "passed", "message", "best_score", "other_best", "self_hit")

    def __init__(self, primary, rest, passed, message, best_score, other_best, self_hit):
        self.primary: Optional[MatchedImageRef] = primary
        self.rest: List[MatchedImageRef] = rest
        self.passed: bool = passed
        self.message: str = message
        # Highest image score in the list, the self-hit included. The headline.
        self.best_score: Optional[float] = best_score
        # Highest image score that is NOT this link's own copy. The figure that
        # answers "has this picture been submitted before".
        self.other_best: Optional[float] = other_best
        self.self_hit: Optional[MatchedImageRef] = self_hit

    @property
    def self_match(self) -> bool:
        return self.self_hit is not None


def _decide(refs: List[MatchedImageRef], bar: float) -> _Verdict:
    """Apply the threshold, and say what it was applied to.

    Three questions, which one number used to answer and got wrong whenever the
    scene evidence had re-ordered the list:

    * **What is the closest image?** The maximum image score, self-hit included.
      `best_score`, and the headline the screen prints.
    * **Is this picture already in the corpus under some other link?** The
      maximum image score among candidates that are *not* this link's own copy,
      tested against the bar. That is the duplicate finding, and it is what
      `primary_match_found` now reports.
    * **Did this link find itself?** True when ANY candidate is the same link at
      identity strength -- at any rank, and whether or not the bar was cleared.
      It used to be read off `primary`, which is null on a no-match, so a link
      already in the corpus went unreported in exactly the case where the
      reviewer most needed telling.

    A self-hit no longer clears the bar on its own. It never was a duplicate --
    the batch check and the screen both already said so -- but it used to be
    recorded as `primary_match_found`, which made "the corpus holds this picture
    twice" and "the corpus holds this picture once, and you asked about it"
    indistinguishable in the log.

    `refs` keeps the order it came in. The ranking is what the caller is shown,
    and re-sorting it here would hide what the scene evidence did to it.
    """
    if not refs:
        return _Verdict(
            None, [], False,
            "The database is empty, or nothing matched the filter.",
            None, None, None,
        )

    self_hit = next((ref for ref in refs if ref.same_url), None)
    top = _best_by_image_score(refs)
    contender = _best_by_image_score(refs, skip_self=True)
    best_score = float(top.score) if top is not None else None
    other_best = float(contender.score) if contender is not None else None

    if other_best is not None and other_best >= bar:
        primary = contender
        rest = [ref for ref in refs if ref is not primary]
        return _Verdict(
            primary,
            rest,
            True,
            f"Matched {primary.image_id} at {other_best:.4f}, at or above the "
            f"threshold of {bar:.2f}.",
            best_score,
            other_best,
            self_hit,
        )

    # Deliberately no primary. Every candidate stays visible underneath.
    closest = f"{other_best:.4f}" if other_best is not None else "nothing at all"
    return _Verdict(
        None,
        list(refs),
        False,
        f"No highly similar image in the database: the closest other image scored "
        f"{closest}, below the threshold of {bar:.2f}. "
        f"{len(refs)} nearest candidate(s) listed as alternatives.",
        best_score,
        other_best,
        self_hit,
    )


async def _check_link(
    request: Request,
    service: EmbeddingService,
    settings,
    *,
    link: str,
    image_bytes: bytes,
    mime_type: str,
    alternatives: int,
    bar: float,
    filter_dict: Optional[Dict[str, Any]],
    with_scene: bool,
    with_visit: bool = True,
    index_query: bool = False,
    log_metadata: Optional[Dict[str, Any]] = None,
) -> MainMatchResponse:
    """One already-downloaded image, checked against the corpus and logged.

    The body of `POST /main/match`: examine, decide, log. The batch check runs the
    same three steps with its own candidates inserted between the first two -- see
    `db_check` -- rather than calling this, because a batch has to be compared
    against itself as well as against the corpus.

    The caller downloads the bytes, because the two callers fail differently: a
    single check turns a dead link into a 400, and a run of 250 turns it into one
    error row and carries on.
    """
    examined = await _examine_link(
        request,
        service,
        settings,
        link=link,
        image_bytes=image_bytes,
        mime_type=mime_type,
        alternatives=alternatives,
        filter_dict=filter_dict,
        with_scene=with_scene,
        with_visit=with_visit,
    )
    refs, usage = examined.refs, examined.usage

    # After the search, never before: a query indexed first would be returned
    # as its own nearest neighbour at a score of 1.0, and every later candidate
    # would be pushed one place down the list the caller asked to see.
    indexed_as = None
    if index_query:
        ingested = await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata={"source_url": link, "source": "match"},
        )
        ingested.source_url = link
        await service.record_url(
            link,
            ingested,
            size_bytes=len(image_bytes),
            mime_type=mime_type,
            metadata={
                "source_url": link,
                "source": "match",
                "content_sha256": content_id(image_bytes, prefix="sha")[4:],
            },
        )
        usage = usage + _as_usage(ingested.usage)
        indexed_as = ingested.image_id if ingested.status == "success" else None

    verdict = _decide(refs, bar)
    primary, rest, passed, message = verdict.primary, verdict.rest, verdict.passed, verdict.message
    best_score = verdict.best_score

    # The search is left exactly as it was, and the question is asked afterwards:
    # is one of the things it came back with this same link?
    #
    # It has to be asked on the URL and not on the id. An image is filed under a
    # hash of its own bytes, so a link already ingested finds *itself* at 1.0000
    # -- and a DIFFERENT link carrying the same photograph finds that same id at
    # 1.0000 too. Those are opposite findings: the first is nothing at all, the
    # second is the fraud this service exists to catch. Only the URL separates
    # them, so only the URL is compared.
    #
    # Nothing is dropped or re-ranked. The candidate is reported as what it is and
    # the caller decides -- the alternative would be withholding a 1.0000 hit on
    # the strength of a URL comparison, which is a verdict this function has no
    # business reaching on its own. What the self-hit no longer does is satisfy
    # the threshold; see `_decide`.
    #
    # Read off the candidates' own flags, not from `primary.url`: that field is
    # the *viewable* link, and the flag was set against the vector's
    # `source_url`, which is where the image actually came from.
    self_match = verdict.self_match
    if self_match:
        message += (
            f" {verdict.self_hit.image_id} is this very link, already in the corpus: the "
            "image has found itself, which is not a duplicate. The closest OTHER image "
            + (
                f"scored {verdict.other_best:.4f}."
                if verdict.other_best is not None
                else "was not returned -- it was the only candidate."
            )
        )

    if index_query:
        message += (
            f" The query was also indexed, as {indexed_as}."
            if indexed_as
            else " Indexing the query was asked for but failed; nothing was added."
        )

    report = usage_report(usage, settings)
    match_id = await _log_check(
        service,
        query=examined.query,
        link=link,
        refs=refs,
        bar=bar,
        passed=passed,
        ranked_by=examined.ranked_by,
        message=message,
        query_scene=examined.query_scene,
        report=report,
        filter_dict=filter_dict,
        alternatives=alternatives,
        primary=primary,
        with_scene=with_scene,
        log_metadata=log_metadata,
    )

    return MainMatchResponse(
        query=examined.query,
        primary_match_found=passed,
        primary_match=primary,
        alternatives=rest,
        best_score=best_score,
        threshold=bar,
        message=message,
        query_scene=examined.query_scene,
        query_visit=examined.query_visit,
        ranked_by=examined.ranked_by,
        total_candidates=len(refs),
        match_id=match_id,
        query_indexed=indexed_as is not None,
        self_match=self_match,
        usage=report,
    )


async def _log_check(
    service: EmbeddingService,
    *,
    query: QueryImageRef,
    link: str,
    refs: List[MatchedImageRef],
    bar: float,
    passed: bool,
    ranked_by: str,
    message: str,
    query_scene,
    report: UsageReport,
    filter_dict: Optional[Dict[str, Any]],
    alternatives: int,
    primary: Optional[MatchedImageRef] = None,
    with_scene: bool = False,
    log_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Write one check to the match log, and hand back its `match_id`.

    Called after the answer is assembled, never before, so the row records what
    the caller was actually told -- including a check that found nothing, which is
    the outcome most worth being able to prove later. That ordering is why the
    batch cannot log until it has compared the run against itself: a row written
    before that merge would record a verdict that was then overturned.

    `primary` is named rather than inferred. `is_primary` used to be "rank 0, if
    anything passed", which is only the winner while the display order and the
    image order are the same one -- and the whole point of the scene re-rank is
    that they are not.

    `with_scene` goes into the metadata because it decides what the ranking
    *means*. A check run image-only and a check run with the scene probe answer
    different questions, and without this recorded the reuse test could not tell
    them apart and served one for the other.
    """
    return await service.record_match(
        query_image_id=query.image_id,
        query_url=link,
        candidates=[ref.model_dump() for ref in refs],
        threshold=bar,
        primary_match_found=passed,
        primary_image_id=primary.image_id if primary is not None else None,
        ranked_by=ranked_by,
        message=message,
        query_scene=query_scene,
        usage=report,
        metadata={
            "filter": filter_dict or {},
            "alternatives_requested": alternatives,
            "compare_scene": bool(with_scene),
            **(log_metadata or {}),
        },
    )


def _recorded_metadata(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The JSON blob the check was logged with, or an empty dict."""
    try:
        return json.loads(rows[0].get("metadata_json") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def _primary_row(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The candidate row the recorded check reported as its match.

    `is_primary`, where the row carries it. Rows written before the primary was
    named explicitly fall back to rank 0, which is what they meant at the time --
    so an old check reads back exactly as it was given, right or wrong, rather
    than being silently re-decided under the new rule.
    """
    if not any(row.get("primary_match_found") for row in rows[:1]):
        return None
    for row in rows:
        if row.get("is_primary"):
            return row
    return rows[0] if rows else None


def _answers_the_same_question(
    rows: List[Dict[str, Any]],
    *,
    bar: float,
    alternatives: int,
    filter_dict: Optional[Dict[str, Any]],
    with_scene: bool,
) -> bool:
    """The half of reusability that can be decided from the log alone.

    Split from the corpus-size test so the cheap conditions are checked first and
    the expensive one -- a round trip to the index -- is only made when it can
    still change the outcome. Everything here is a property of the recorded row.

    `with_scene` is one of them, and it was missing. A check run without the
    vision probe ranks on the image vectors alone; one run with it ranks on the
    blend, and can put a different candidate in front. Serving the first as an
    answer to the second returned `ranked_by: "image"` to a caller who had asked
    for the scene comparison and paid nothing to be told so.

    A check that *did* run the probe still answers an image-only request: it
    considered strictly more evidence, and the image scores on every row are the
    same numbers either way. So the test is one-directional, like the candidate
    count beside it.

    **A row that does not say either way is reused.** `compare_scene` is only
    written from this release on, and the obvious stand-in -- `ranked_by`, which
    is "combined" when the scene evidence re-ranked the list -- is wrong in the
    two cases that matter: a probe that ran and failed, and a probe that ran
    against an empty candidate list, both record "image" having been paid for in
    full. Treating those as "no probe" would re-run every one of them, at a
    generateContent and an embedContent each, to reach the answer already on the
    row. So an absent flag means reusable, exactly as it did before this test
    existed, and the ambiguity ages out as new checks are written.
    """
    head = rows[0]
    if abs(float(head.get("threshold") or 0.0) - float(bar)) > 1e-9:
        return False
    recorded = _recorded_metadata(rows)
    if (recorded.get("filter") or {}) != (filter_dict or {}):
        return False
    if int(recorded.get("alternatives_requested") or 0) < int(alternatives):
        return False
    if with_scene and recorded.get("compare_scene") is False:
        return False
    return True


def _stable_finding(rows: List[Dict[str, Any]]) -> bool:
    """Whether the recorded verdict cannot be changed by the corpus growing.

    True for a match against a *different* link: the candidate is still indexed
    and the score between two fixed vectors does not move, so nothing a later
    ingest does can unmake this finding.

    False for a no-match, and false for a self-match -- the image finding itself
    is not a finding, and the question still outstanding is what ELSE the picture
    resembles, which is exactly what a growing corpus answers differently.

    Read off the row that was actually the primary, not off rank 0. Once the
    scene evidence re-ranks a list those are two different rows, and testing the
    wrong one meant a real duplicate at rank 2 could be re-checked forever while
    a self-hit at rank 0 was cached as a stable finding.
    """
    primary = _primary_row(rows)
    if primary is None:
        return False
    return not _same_link(
        primary.get("candidate_url"), primary.get("query_url") or "", primary.get("image_score")
    )


def _reusable(
    rows: List[Dict[str, Any]],
    *,
    bar: float,
    alternatives: int,
    filter_dict: Optional[Dict[str, Any]],
    with_scene: bool,
    corpus_size: int,
) -> bool:
    """Whether a logged check still answers the question being asked now.

    Finding the same URL in the log is not enough. Four things have to hold, and
    each of them is a way a recorded answer can be quietly wrong:

    * **The same bar.** `threshold` is what decided the verdict, so a check
      recorded at 0.90 does not answer a question asked at 0.95. It is stored on
      every row precisely so this can be compared rather than assumed.
    * **The same filter**, for the same reason: a check narrowed to one metadata
      slice searched a different corpus.
    * **At least as many candidates.** A check that considered 5 cannot answer a
      request for 20 -- the extra 15 were never ranked.
    * **The same evidence.** A check run without the vision probe ranked on the
      image vectors alone and cannot answer a request that asked for the scene
      comparison.
    * **The corpus has not grown since.** This is the load-bearing one. A check
      that found nothing found nothing *in the corpus as it stood*, and the whole
      point of this service is that the corpus keeps growing. Serving a stale
      "no match" would report a picture as clean because it was clean last
      Tuesday, which is the exact failure the fraud check exists to prevent.
      A recorded *match* is exempt: the candidate it matched is still indexed and
      the score between two fixed vectors does not move, so "this was already
      submitted" does not stop being true because the corpus got bigger.

    `corpus_size` is compared against the size recorded on the check. A row with
    no recorded size -- written before this existed, or by the batch check, which
    does not pay for a count per image -- is treated as unknown and therefore not
    reusable unless it found a match.
    """
    if not _answers_the_same_question(
        rows,
        bar=bar,
        alternatives=alternatives,
        filter_dict=filter_dict,
        with_scene=with_scene,
    ):
        return False
    if _stable_finding(rows):
        return True
    was = _recorded_metadata(rows).get("corpus_size")
    return was is not None and int(was) == int(corpus_size)


async def _recorded_response(
    rows: List[Dict[str, Any]], *, with_visit: bool = True
) -> MainMatchResponse:
    """One logged check, rebuilt as the answer it was when it was given.

    Read out of `image_matches`, which stores one row per candidate carrying its
    link, its scores and its rank -- so the whole ranked list comes back, not
    just the winner. What cannot come back is anything the log does not hold:
    the candidate's full vector metadata and its scene answers are absent, and
    `ingest` carries only the timestamp. That is a fair trade for spending
    nothing, and `from_record` is on the response so a caller is never in doubt
    about which kind of answer it is holding.

    `rows` must be one check's rows in rank order -- what `latest_for_query_url`
    returns.
    """
    head = rows[0]
    bar = float(head.get("threshold") or 0.0)
    passed = bool(head.get("primary_match_found"))
    query_url = head.get("query_url") or ""

    refs: List[MatchedImageRef] = []
    for row in rows:
        # The 0-candidate row: a check that ran against an empty corpus still
        # wrote one row, and it has no candidate to rebuild.
        if not row.get("candidate_image_id"):
            continue
        ingested_at = row.get("candidate_ingested_at") or None
        refs.append(
            MatchedImageRef(
                image_id=row["candidate_image_id"],
                url=row.get("candidate_url") or None,
                score=float(row.get("image_score") or 0.0),
                metadata=None,
                # Only the timestamp survives in the log. Stated as the partial
                # record it is rather than reconstructed from a guess.
                ingest=IngestRecord(ingested_at=ingested_at) if ingested_at else None,
                scene=None,
                comparison=SceneComparison(
                    image_score=float(row.get("image_score") or 0.0),
                    agreement=float(row["agreement"]) if row.get("agreement") else None,
                    combined_score=float(row.get("combined_score") or row.get("image_score") or 0.0),
                    matched_fields=row.get("matched_fields") or [],
                    differing_fields=row.get("differing_fields") or [],
                )
                if row.get("agreement")
                else None,
                # The same after-the-fact URL comparison the live path makes, and
                # it works here for free because the log stores `candidate_url`
                # next to `query_url`. So a check recorded before this existed is
                # still labelled correctly when it is read back.
                same_url=_same_link(
                    row.get("candidate_url"), query_url, row.get("image_score")
                ),
            )
        )

    # Which row was the match, as the log recorded it -- not whichever row the
    # rank order left in front. The two differ on any check the scene evidence
    # re-ranked, and reading the wrong one put a runner-up in `primary_match`.
    primary_id = (_primary_row(rows) or {}).get("candidate_image_id") if passed else None
    primary = next((ref for ref in refs if ref.image_id == primary_id), None)
    if passed and primary is None:
        primary = refs[0] if refs else None
    alternatives = [ref for ref in refs if ref is not primary]

    top = _best_by_image_score(refs)

    # Re-joined rather than replayed. The log stores the links, and the visit
    # behind a link does not change -- so a recorded answer can carry the same
    # distances a fresh one does, without the model calls it saved.
    query_visit = await _attach_visits(query_url, refs) if with_visit else None

    return MainMatchResponse(
        query=QueryImageRef(
            image_id=head.get("query_image_id") or "",
            source="url",
            source_url=head.get("query_url") or None,
        ),
        # At any rank, exactly as the live path decides it.
        self_match=any(ref.same_url for ref in refs),
        primary_match_found=passed,
        primary_match=primary,
        alternatives=alternatives,
        best_score=float(top.score) if top is not None else None,
        threshold=bar,
        message=head.get("message") or "",
        query_scene=None,
        query_visit=query_visit,
        ranked_by=head.get("ranked_by") or "image",
        # The number the check itself recorded, not len(refs): a check that
        # considered nothing recorded 0 and has one placeholder row.
        total_candidates=int(head.get("total_candidates") or 0),
        match_id=head.get("match_id") or None,
        query_indexed=False,
        from_record=True,
        checked_at=head.get("checked_at") or None,
        # Zero, and `estimated=False`, because this call genuinely spent nothing.
        # The original check's cost is on its own row in the log and is not
        # billed twice by being reported here.
        usage=UsageReport(estimated=False),
    )


@router.post(
    "/match",
    response_model=MainMatchResponse,
    status_code=status.HTTP_200_OK,
    tags=["Main API 2 - Match"],
)
async def match(
    request: Request,
    url: str = Form(default="", description="Link to the image to look for"),
    alternatives: int = Form(
        default=5, ge=0, le=20, description="How many runner-up candidates to return"
    ),
    # The Python default stays None so an omitted field is resolved against
    # settings per request; `json_schema_extra` only fixes what the *documented*
    # default is, because a form box with no default is one Swagger UI fills in
    # itself -- and its invention for this field is 0, which would quietly admit
    # every candidate and defeat the point of the endpoint.
    threshold: Optional[float] = Form(
        default=None,
        ge=0.0,
        le=1.0,
        json_schema_extra={"default": get_settings().match_primary_threshold},
        description="Score a candidate must clear to be reported as the match; "
                    "defaults to MATCH_PRIMARY_THRESHOLD",
    ),
    filter_metadata: str = Form(default="{}", description="Optional JSON metadata filter"),
    compare_scene: Optional[bool] = Form(
        default=None,
        json_schema_extra={"default": get_settings().match_compare_scene},
        description="Also compare what the vision model reads in each image; "
                    "defaults to MATCH_COMPARE_SCENE. Costs one extra model call.",
    ),
    compare_location: bool = Form(
        default=True,
        description="Also look up the visit each link was logged for, and report how far "
                    "apart and how many days apart the two visits were. One indexed-free "
                    "scan of `dealerhistory` -- about four seconds, and no model calls. Turn "
                    "it off for a pure image answer.",
    ),
    index_query: bool = Form(
        default=False,
        description="Also add the query image to the corpus, so the search doubles "
                    "as ingestion. Off by default: a match is a read, and a caller "
                    "asking what the corpus holds has not asked to change it.",
    ),
    reuse_recorded: bool = Form(
        default=True,
        description="If this exact link has been checked before, return the recorded "
                    "answer instead of checking it again. On by default: the same URL "
                    "is the same picture, the log already holds the ranked candidates, "
                    "and re-deriving them costs a download, an image embed and a vision "
                    "call to reach the same rows. The response carries `from_record` and "
                    "`checked_at` so a stale answer is never mistaken for a fresh one. "
                    "Ignored when `index_query` is set, which is a write and has to run.",
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Find what the database holds that looks like the image at this URL.

    Takes the same input as ingestion -- a link -- and runs the same reading of
    the image, but **adds nothing to the corpus**. The embedding and the scene
    answers exist only for the length of the request; they are compared against
    the stored vectors and discarded, and the URL is not added to the URL log,
    because nothing was ingested from it.

    Unless `index_query` is set, which makes the search double as ingestion:
    the query is indexed *after* the search has run, so it cannot be its own
    match, and it then appears in the URL log like any other ingest. That costs
    a second reading of the same image, because what is stored has to be what
    ingestion would have stored rather than a by-product of a comparison.

    The check itself *is* recorded: one row per candidate in the match log, under
    the `match_id` this response returns. See `GET /main/matches`.

    **A link already checked is answered from that log, not checked again.** The
    URL is looked up before anything is downloaded -- one indexed lookup against
    `image_matches` -- and a usable hit comes straight back with `from_record`
    set and `checked_at` saying when it was actually produced. Nothing is
    fetched, embedded or billed, and no second check is written.

    "Usable" is the whole of it, because a recorded answer can go stale in ways
    that matter here. It is reused only when the earlier check ran at the **same
    threshold**, under the **same filter**, having considered **at least as many
    candidates** -- and, if it found nothing, only while the **corpus is still
    the size it was**. That last one is not an optimisation detail: a check that
    found nothing found nothing in the corpus *as it then stood*, and serving
    that again after more images have been indexed would report a picture as
    clean because it was clean last week. A recorded *match* has no such problem
    and is reused regardless -- the image it matched is still indexed and the
    score between two fixed vectors does not move.

    Pass `reuse_recorded=false` to force the check. `index_query` overrides it
    outright, because indexing is a write and no recorded answer performed it.

    Every candidate comes back with the whole ingest that put it there --
    `ingest` carries its source URL, when it was indexed, whether its scene was
    embedded and what the two model calls cost, read off the vector's own
    metadata rather than from any local file.

    Two comparisons run, not one: the **image vectors** (do these two pictures
    look alike) and the **scene answers** (same kind of site, same stage of
    work, same equipment, same number of people). The image search chooses the
    candidates; the scene evidence only re-ranks them.

    **And the visit each photograph belongs to.** Every link -- the query's and
    every candidate's -- is looked up in `dealerhistory`, and each candidate comes
    back with `visit` (date, time, dealer, field user, location), `distance_m`
    from the query's visit and `days_apart` from its date. That is what makes a
    score actionable: 0.97 between two selfies logged at the same dealer on the
    same afternoon is one visit filed twice, and 0.97 between two logged three
    weeks and forty kilometres apart is one photograph reused. The similarity is
    identical in both cases and only the visit separates them. `distance_m` is
    null unless *both* rows carry a usable fix -- an unknown distance is not a
    short one. Pass `compare_location=false` to skip the lookup.

    **The threshold is the point of this endpoint.** If the top candidate's
    image score is below `threshold` (0.90 by default), no `primary_match` is
    returned at all -- `primary_match_found` is false and `message` says the
    database holds nothing highly similar. Every candidate is still listed in
    `alternatives`, best first, so the caller can see what came closest; what
    is withheld is the assertion that one of them *is* the same picture.
    Above the threshold, the winner is in `primary_match` and the runners-up
    are the alternatives.
    """
    settings = get_settings()
    bar = settings.match_primary_threshold if threshold is None else threshold
    with_scene = settings.match_compare_scene if compare_scene is None else compare_scene
    with_visit = bool(compare_location)
    filter_dict = _parse_json_object(filter_metadata, "filter_metadata") or None

    link = (url or "").strip()
    if not link:
        raise HTTPException(status_code=400, detail="Supply the image as a `url`")

    # The cheap questions, asked before the expensive ones and before anything is
    # downloaded: has this exact link been checked already, and does that check
    # still answer what is being asked? One indexed lookup against
    # `image_matches` plus one index count, against a download, an image embed
    # and a vision call.
    #
    # Not when `index_query` is set -- that is a write, and a caller asking for
    # the query to be added to the corpus has asked for work that no recorded
    # answer can have done.
    # Local first, remote only if it can still change the answer. The index count
    # used to be taken unconditionally here, which put a round trip in front of
    # the one path whose entire purpose is to avoid remote work -- and made a
    # perfectly good recorded answer unservable whenever the index was unreachable.
    corpus_size: Optional[int] = None
    if reuse_recorded and not index_query:
        recorded = await service.recorded_match(link)
        if recorded and _answers_the_same_question(
            recorded,
            bar=bar,
            alternatives=alternatives,
            filter_dict=filter_dict,
            with_scene=with_scene,
        ):
            if _stable_finding(recorded):
                # A match against another link. Nothing a later ingest does can
                # unmake it, so there is nothing to ask the index about.
                return await _recorded_response(recorded, with_visit=with_visit)
            # A no-match or a self-match: only still true if nothing has been
            # added since, which is the one question the index has to answer.
            corpus_size = await service.corpus_size()
            if corpus_size is not None and _reusable(
                recorded,
                bar=bar,
                alternatives=alternatives,
                filter_dict=filter_dict,
                with_scene=with_scene,
                corpus_size=corpus_size,
            ):
                return await _recorded_response(recorded, with_visit=with_visit)

    # A real check from here on, which is remote work regardless -- so taking the
    # size now is proportionate, and it is what lets THIS check's verdict be
    # reused later. Read before the search, so an indexed query cannot inflate it
    # and make the answer look staler than it is.
    if corpus_size is None:
        corpus_size = await service.corpus_size()

    try:
        image_bytes, mime_type = await _load_url(link)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    return await _check_link(
        request,
        service,
        settings,
        link=link,
        image_bytes=image_bytes,
        mime_type=mime_type,
        alternatives=alternatives,
        bar=bar,
        filter_dict=filter_dict,
        with_scene=with_scene,
        with_visit=with_visit,
        index_query=index_query,
        # What the corpus held at the moment this was decided. It is what makes a
        # recorded "no match" reusable later -- and only while it is still true.
        # Omitted rather than guessed when the index would not say: a row with no
        # recorded size is treated as unknown and re-checked, which is the safe
        # direction.
        log_metadata=({"corpus_size": corpus_size} if corpus_size is not None else None),
    )


# --- the URL log -------------------------------------------------------------


@router.get("/urls", response_model=UrlRecordsResponse, tags=["Main API 1 - Ingest"])
async def list_urls(
    request: Request,
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    url_status: Optional[str] = Query(
        None, alias="status", description='Only rows with this status: "success" or "error"'
    ),
    image_id: Optional[str] = Query(None, description="Only rows that resolved to this image"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Every URL that has been submitted to ingest, and what became of it.

    Read from `image_urls` rather than from the vectors: "which links have I sent,
    and which of them failed" is a question about the log, and answering it
    costs no query units.

    The status and image_id filters and the window are all pushed into SQL. They
    were applied here, in Python, over a full read of the CSV; that was free
    while the log lived in memory and is not free against a table.
    """
    window = await service.url_records(
        limit=limit, offset=offset, status=url_status, image_id=image_id
    )
    total = await service.url_count(status=url_status, image_id=image_id)

    # `source_url` is the image itself and is already a column of its own, so
    # there is no second link to build: this service keeps no copy of the bytes.
    records = [UrlRecord(**row) for row in window]
    return UrlRecordsResponse(
        records=records,
        total=total,
        totals=await service.url_totals(),
        table=URL_TABLE,
    )


# --- the match log -----------------------------------------------------------


@router.get("/matches", response_model=MatchRecordsResponse, tags=["Main API 2 - Match"])
async def list_matches(
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    match_id: Optional[str] = Query(None, description="Only the rows of this one check"),
    candidate_image_id: Optional[str] = Query(
        None, description="Only checks in which this ingested image was a candidate"
    ),
    verdict: Optional[str] = Query(None, description='"match" or "no_match"'),
    primary_only: bool = Query(
        False, description="Only the row that was reported as the match, one per successful check"
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Every match check that has run, one row per candidate considered.

    A match writes no vector -- it is a read -- so `image_matches` is
    the only record that the check happened. `match_id` groups the candidates of
    one check; `candidate_rank` orders them, 0 first; `is_primary` marks the one
    that was reported as the match.

    Newest check first, ranks ascending within it. Every filter and the window
    are pushed into SQL.
    """
    rows = await service.match_records(
        limit=limit,
        offset=offset,
        match_id=match_id,
        candidate_image_id=candidate_image_id,
        verdict=verdict,
        primary_only=primary_only,
    )
    total = await service.match_count(
        match_id=match_id,
        candidate_image_id=candidate_image_id,
        verdict=verdict,
        primary_only=primary_only,
    )
    return MatchRecordsResponse(
        records=[MatchRecord(**row) for row in rows],
        total=total,
        totals=await service.match_totals(),
        table=MATCH_TABLE,
    )


# --- ingesting straight from the visit database ------------------------------


def _window(
    date_from: Optional[str],
    date_to: Optional[str],
    post_user: Optional[str],
    limit: int,
    with_scene: bool,
    total: int,
    settings,
    readings: int = 1,
) -> VisitLinksResponse:
    """The window, the count in it, and what running it would cost.

    `readings` is 2 for a check that also indexes what it checked -- see `Budget`.
    Priced here so the number a screen shows before the button and the ceiling the
    run then enforces are the same arithmetic.
    """
    budget = Budget(0.0, settings, with_scene=with_scene, readings=readings)
    selected = min(total, limit) if limit > 0 else total
    per_image = budget.expected_image
    return VisitLinksResponse(
        total=total,
        selected=selected,
        limit=limit,
        date_from=date_from or None,
        date_to=date_to or None,
        post_user=(post_user or "").strip() or None,
        scene=with_scene,
        expected_cost_usd=round(per_image * selected, 6),
        worst_case_cost_usd=round(budget.worst_case_image * selected, 6),
        cost_per_image_usd=round(per_image, 8),
    )


def _visit_db_or_503():
    """The visit database handle, or the reason there isn't one.

    A missing DB_HOST and an unreachable host are both 503 rather than 500:
    the service itself is fine, and the screen that asks this question can say
    so and fall back to ingesting single URLs.
    """
    try:
        return get_visit_db()
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


def _checked_dates(date_from: Optional[str], date_to: Optional[str]) -> None:
    """Reject a malformed date here, so it is a 400 and not an empty window."""
    for value, field in ((date_from, "date_from"), (date_to, "date_to")):
        if value:
            try:
                window_date(value, field)
            except VisitDatabaseError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/db/links", response_model=VisitLinksResponse, tags=["Main API 1 - Ingest"])
async def db_links(
    date_from: Optional[str] = Query(None, description="Earliest visit date, YYYY-MM-DD, inclusive"),
    date_to: Optional[str] = Query(None, description="Latest visit date, YYYY-MM-DD, inclusive"),
    post_user: Optional[str] = Query(None, description="One field user; blank for every user"),
    limit: int = Query(250, ge=0, le=100000, description="Cap on how many would be ingested"),
    scene: Optional[bool] = Query(
        None, description="Price the run with the vision probe; defaults to SCENE_ANALYSIS_ENABLED"
    ),
    index: bool = Query(
        False,
        description="Price a check that also indexes what it checked -- two readings per "
                    "image rather than one. What the Ingest check screen sends.",
    ),
):
    """How many selfie links match this window, and what ingesting them costs.

    The number the Ingest screen shows before anything is spent, and the
    estimate under it. Nothing is fetched, no model is called: this is one
    `COUNT(*)` against the visit database.

    Only the count crosses the boundary. The window is expressed in columns the
    caller already knows the values of -- the date they picked and the user they
    typed -- so naming them in the query returns no visit data, only a number.
    """
    settings = get_settings()
    _checked_dates(date_from, date_to)
    db = _visit_db_or_503()
    with_scene = settings.scene_analysis_enabled if scene is None else scene

    try:
        total = await asyncio.to_thread(db.count, date_from, date_to, post_user)
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    return _window(
        date_from, date_to, post_user, limit, with_scene, total, settings,
        readings=2 if index else 1,
    )


@router.post("/db/ingest", response_model=DbIngestResponse, tags=["Main API 1 - Ingest"])
async def db_ingest(
    request: Request,
    date_from: Optional[str] = Form(default=None, description="Earliest visit date, YYYY-MM-DD"),
    date_to: Optional[str] = Form(default=None, description="Latest visit date, YYYY-MM-DD"),
    post_user: Optional[str] = Form(default=None, description="One field user; blank for all"),
    limit: int = Form(default=250, ge=1, le=100000, description="How many of the newest to ingest"),
    max_cost: float = Form(
        default=0.50,
        ge=0.0,
        description="Dollar ceiling for this run. The worst case of each image is reserved "
                    "before it is dispatched, so the run stops with budget to spare rather "
                    "than discovering the overrun afterwards. 0 means no ceiling.",
    ),
    scene: Optional[bool] = Form(
        default=None, description="Run the vision probe; defaults to SCENE_ANALYSIS_ENABLED"
    ),
    dry_run: bool = Form(
        default=False, description="Read the links and price them. No model calls, no writes."
    ),
    reset: bool = Form(
        default=False, description="Empty both vector namespaces before the run"
    ),
    reset_confirm: str = Form(
        default="",
        description='Must be the literal "DELETE" when `reset` is set. Wiping the index is '
                    'not something a mis-ticked checkbox should be able to do.',
    ),
    metadata: str = Form(default="{}", description="Optional JSON object, applied to every image"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Ingest the newest visit selfies straight out of the visit database.

    The same run `scripts/ingest_from_db.py` performs, reachable from the
    screen that prices it -- and priced by the same code, so the estimate shown
    before the button and the ceiling enforced after it cannot disagree.

    **The ceiling is the point.** `max_cost` reserves each image's *worst* case
    before dispatching it: two vision calls at the output cap, because a
    truncated answer is retried and Google bills the discarded one. A run that
    hits the ceiling stops and reports `stopped_early` with the number it did
    not attempt, rather than overrunning by however many were already in flight.

    `dry_run` reads the links and prices them without fetching an image or
    calling a model. It is the honest way to answer "what would this cost", and
    it is what the Ingest screen's dry-run checkbox sends.
    """
    settings = get_settings()
    _checked_dates(date_from, date_to)
    base_metadata = _parse_json_object(metadata, "metadata")
    with_scene = settings.scene_analysis_enabled if scene is None else scene

    if reset and reset_confirm != "DELETE":
        raise HTTPException(
            status_code=400,
            detail='Set reset_confirm to "DELETE" to empty the index. This cannot be undone.',
        )
    if reset and dry_run:
        raise HTTPException(
            status_code=400,
            detail="A dry run writes nothing, so it cannot also reset the index.",
        )

    db = _visit_db_or_503()
    try:
        total = await asyncio.to_thread(db.count, date_from, date_to, post_user)
        links = await asyncio.to_thread(db.latest_urls, limit, date_from, date_to, post_user)
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    window = _window(date_from, date_to, post_user, limit, with_scene, total, settings)
    budget = Budget(max_cost, settings, with_scene=with_scene)

    if not links:
        return DbIngestResponse(
            dry_run=dry_run,
            window=window,
            message="No links match this window.",
            usage=UsageReport(estimated=False),
        )

    if dry_run:
        admits = budget.affordable(len(links))
        return DbIngestResponse(
            dry_run=True,
            window=window,
            urls=links,
            skipped=len(links) - admits,
            stopped_early=admits < len(links),
            usage=UsageReport(estimated=True),
            message=(
                f"{len(links)} link(s) would be ingested at about "
                f"${budget.expected_image * len(links):.4f} "
                f"(${budget.expected_image:.6f}/image, from 100 measured images); "
                f"worst case ${budget.worst_case_image * len(links):.4f}."
                + (
                    f" The ${max_cost:.2f} ceiling admits about {admits}, so the run "
                    f"would stop early."
                    if admits < len(links)
                    else ""
                )
            ),
        )

    reset_done = False
    if reset:
        from app.core.vector_store import get_vector_store

        # The logs are deliberately left alone. Wiping the index is a decision
        # about what the matcher can see; the logs are the record of what was
        # done, and a record deleted whenever the thing it describes is rebuilt
        # is not a record.
        await run_in_threadpool(get_vector_store().clear)
        reset_done = True

    skipped = 0
    results: List[EmbedResult] = []

    async def process(index: int, url: str) -> Optional[EmbedResult]:
        nonlocal skipped
        # No lock around the budget any more: one image runs at a time, so there
        # is no second lane to race with. Reserve, spend, record -- in that order,
        # for one image, which is what the ceiling was always trying to express.
        if budget.stopped or not budget.reserve():
            budget.stopped = True
            skipped += 1
            return None

        item_metadata = dict(base_metadata)
        item_metadata["source_url"] = url
        item_metadata.setdefault("source", "visit_db")

        try:
            image_bytes, mime_type = await _load_url(url)
        except UploadValidationError as exc:
            budget.release()
            failed = EmbedResult(
                image_id=url.split("?", 1)[0].rsplit("/", 1)[-1] or f"url-{index}",
                status="error",
                source_url=url,
                message=str(exc),
            )
            await service.record_url(url, failed, metadata=item_metadata)
            return failed

        result = await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata=item_metadata,
            with_scene=with_scene,
        )
        result.source_url = url
        if result.status == "success":
            result.url = url

        budget.record(_as_usage(result.usage))

        await service.record_url(
            url,
            result,
            size_bytes=len(image_bytes),
            mime_type=mime_type,
            metadata={
                **item_metadata,
                "content_sha256": content_id(image_bytes, prefix="sha")[4:],
            },
        )
        return result

    # One at a time, newest link first. The ceiling now stops the run at the image
    # it actually could not afford, rather than wherever the last few lanes
    # happened to be -- and a run stopped early has ingested a prefix of the
    # window, which is a thing you can resume from.
    for index, url in enumerate(links):
        outcome = await process(index, url)
        if outcome is not None:
            results.append(outcome)
        elif budget.stopped:
            # Every remaining link is unaffordable for the same reason; counting
            # them one reserve() at a time would only repeat the same answer.
            skipped = len(links) - len(results)
            break

    succeeded = sum(1 for r in results if r.status == "success")
    spent = _batch_usage(results)
    message = (
        f"{succeeded} of {len(results)} attempted image(s) indexed for "
        f"${spent.cost_usd:.4f}."
    )
    if skipped:
        message += (
            f" The ${max_cost:.2f} ceiling stopped the run with {skipped} link(s) "
            f"unattempted."
        )
    if reset_done:
        message = "Index emptied first. " + message

    return DbIngestResponse(
        dry_run=False,
        reset=reset_done,
        window=window,
        urls=links,
        results=results,
        total_processed=succeeded,
        total_failed=len(results) - succeeded,
        stopped_early=skipped > 0,
        skipped=skipped,
        usage=spent,
        message=message,
    )


# --- checking a window of visit selfies against the corpus -------------------


def _deduped(links: List[str]) -> Tuple[List[str], List[str]]:
    """The links with repeats removed, and the repeats.

    A URL is the identity of a picture here -- it is what the URL log is keyed
    by, and what a vector records as `source_url` -- so the same link twice is
    the same image twice. Dropping the second is the difference between paying
    for one reading and paying for two, and the repeat is returned rather than
    discarded so the caller can say it was ignored.

    Order of first appearance, which for a newest-first list means the newest
    occurrence is the one kept.
    """
    kept: List[str] = []
    repeats: List[str] = []
    seen = set()
    for link in links:
        cleaned = (link or "").strip()
        if not cleaned:
            continue
        if cleaned in seen:
            repeats.append(cleaned)
            continue
        seen.add(cleaned)
        kept.append(cleaned)
    return kept, repeats


def _unit(vector: List[float]) -> Tuple[List[float], float]:
    """A vector and its length. Normalised once so a pair costs one dot product."""
    norm = 0.0
    for value in vector:
        norm += value * value
    norm = norm ** 0.5
    if norm <= 0:
        return vector, 0.0
    return [value / norm for value in vector], norm


def _batch_siblings(
    order: List[int],
    embeddings: Dict[int, List[float]],
    urls: Dict[int, str],
    ids: Dict[int, str],
    bar: float,
) -> Dict[int, Tuple[int, float]]:
    """For each image in a run, the closest *earlier-submitted* image in the same run.

    The gap this closes. Every link in a window is checked against the corpus,
    and nothing in the window is in the corpus -- so a field user who submitted
    one photograph for two visits in the same week had both submissions come back
    clean, because each was only ever compared against what was already indexed.
    That is the fraud this section exists to find, and it was the one case the
    check could not see.

    **Direction is the whole meaning.** `order` is newest-first, so an image is
    compared only against those *after* it in the list -- the older visits. The
    newer submission is the one flagged, against the oldest thing it matches;
    the original is never flagged for being reused later. A group of three
    therefore flags two, not three, and points both at the first use.

    Deterministic, and deliberately not dependent on completion order: the pass
    runs after every image has been embedded, over the list as the database
    returned it, so its verdicts do not depend on the order the embeddings
    arrived in -- which is now the order they were asked for.

    O(n^2) in pure Python -- ~270us per pair, so ~1.4s at the default limit of
    100 and ~8.5s at 250, against model calls that take minutes for the same
    window. `RECORD_BATCH_COMPARE_MAX` is the guard for a run large enough that
    this stops being a rounding error.
    """
    unit: Dict[int, List[float]] = {}
    for index in order:
        vector = embeddings.get(index)
        if vector:
            normalised, norm = _unit(vector)
            if norm > 0:
                unit[index] = normalised

    found: Dict[int, Tuple[int, float]] = {}
    live = [index for index in order if index in unit]
    for position, index in enumerate(live):
        mine = unit[index]
        best: Optional[Tuple[int, float]] = None
        # Only what came before it in the visit table, which is what is after it
        # in a newest-first list.
        for other in live[position + 1:]:
            theirs = unit[other]
            score = 0.0
            for a, b in zip(mine, theirs):
                score += a * b
            # Clamped: floating point can land a hair above 1.0 on identical
            # bytes, and a similarity over 1 is not a thing.
            score = max(-1.0, min(1.0, score))
            # `>=`, not `>`, and the loop runs newest to oldest -- so on a tie the
            # OLDER sibling wins. Three uses of one photograph then both point at
            # the first use rather than at each other, which is the answer a
            # reviewer wants: where did this picture come from originally.
            if score >= bar and (best is None or score >= best[1]):
                best = (other, score)
        if best is not None:
            found[index] = best
    return found


def _batch_ref(index: int, ids: Dict[int, str], urls: Dict[int, str], score: float) -> MatchedImageRef:
    """A sibling in the same run, as a candidate.

    Deliberately a `MatchedImageRef` like any other, so it ranks against the
    corpus hits, reaches `_decide` by the same path and is written to the match
    log as what it is: something this check was compared against. `ingest` is
    None and stays None -- it was never ingested, which is precisely why the
    corpus search could not find it.
    """
    return MatchedImageRef(
        image_id=ids.get(index, ""),
        url=urls.get(index),
        score=score,
        metadata={
            "source": "visit_db_check_batch",
            "source_url": urls.get(index),
            # Named so a reader of the log can tell this candidate apart from an
            # indexed one without having to infer it from a missing ingest.
            "in_corpus": False,
        },
        ingest=None,
        scene=None,
        comparison=None,
    )


def _candidate(rank: int, ref: MatchedImageRef, primary: Optional[MatchedImageRef]) -> VisitCheckCandidate:
    """One considered candidate, flattened for the batch response.

    `in_corpus` is read off the metadata the batch marker writes rather than
    inferred from a missing `ingest`, so a corpus vector written by something
    other than this service is not mistaken for a sibling in the run.
    """
    metadata = ref.metadata or {}
    comparison = ref.comparison
    return VisitCheckCandidate(
        rank=rank,
        image_id=ref.image_id,
        url=ref.url,
        score=ref.score,
        is_primary=primary is not None and ref is primary,
        in_corpus=bool(metadata.get("in_corpus", True)),
        ingested_at=ref.ingest.ingested_at if ref.ingest else None,
        agreement=comparison.agreement if comparison else None,
        combined_score=comparison.combined_score if comparison else None,
    )


@router.post("/db/check", response_model=VisitCheckResponse, tags=["Main API 2 - Match"])
async def db_check(
    request: Request,
    date_from: Optional[str] = Form(default=None, description="Earliest visit date, YYYY-MM-DD"),
    date_to: Optional[str] = Form(default=None, description="Latest visit date, YYYY-MM-DD"),
    post_user: Optional[str] = Form(default=None, description="One field user; blank for all"),
    limit: int = Form(default=100, ge=1, le=100000, description="How many of the newest to check"),
    max_cost: float = Form(
        default=0.50,
        ge=0.0,
        description="Dollar ceiling for this run, reserved per image before it is dispatched. "
                    "0 means no ceiling.",
    ),
    alternatives: int = Form(
        default=5, ge=0, le=20, description="Runner-up candidates to consider per check"
    ),
    threshold: Optional[float] = Form(
        default=None,
        ge=0.0,
        le=1.0,
        json_schema_extra={"default": get_settings().match_primary_threshold},
        description="Score a candidate must clear for the link to be reported as a duplicate; "
                    "defaults to MATCH_PRIMARY_THRESHOLD",
    ),
    filter_metadata: str = Form(default="{}", description="Optional JSON metadata filter"),
    compare_scene: Optional[bool] = Form(
        default=None,
        json_schema_extra={"default": get_settings().match_compare_scene},
        description="Also compare what the vision model reads in each image; "
                    "defaults to MATCH_COMPARE_SCENE",
    ),
    index: bool = Form(
        default=True,
        description="Index each image into the corpus after it has been checked. On by "
                    "default, and it is what makes the check cumulative: an image nothing was "
                    "ever compared against leaves the corpus empty, so every later window "
                    "comes back clean too. Indexed AFTER its own search, so it can never be "
                    "its own match, and excluded from the searches of the rest of the run, so "
                    "a same-window reuse is reported as one rather than as a corpus hit. "
                    "Costs a second reading of the image -- see `Budget.readings`.",
    ),
    skip_seen: bool = Form(
        default=True,
        description="Skip a link the URL log has already seen. On by default: the same URL is "
                    "the same picture, it is already in the corpus, and checking it would only "
                    "rediscover itself at 1.0 for the price of a full reading.",
    ),
    metadata: str = Form(default="{}", description="Optional JSON object, applied to every image"),
    dry_run: bool = Form(
        default=False, description="Read the links and price them. No model calls, no writes."
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Check the newest visit selfies against the corpus **and against each other**,
    then index them.

    The same window as `POST /main/db/ingest`, read the same way and priced by
    the same code. **The order is the whole design: compared first, indexed
    second.**

    Each image is searched against the corpus, then written into it. Indexing is
    what makes the check cumulative -- an image nothing was ever compared against
    leaves the corpus empty, so every later window comes back clean too -- and
    doing it *after* the search is what stops an image being its own match at
    1.0. Pass `index=false` for a pure read that adds nothing.

    **Two things are saved, on two different schedules.** The vector and the
    URL-log row are written *after* the image's own search, for the
    reason above. The match log is written last of all -- after the run has been
    compared against itself -- so the row records the verdict the caller was
    actually given rather than one that was then overturned. The image bytes are
    saved nowhere: the S3 link they came from is the copy.

    **Two comparisons, not one.** Each image is checked against the corpus, and
    then the run is checked against itself. The second is not an extra: the images
    of this window are not in the corpus at the moment they are searched, so one
    photograph submitted for two visits in the same week would come back clean
    twice over. That is the fraud this endpoint exists to find, and the corpus
    search alone cannot see it. A run's own output is excluded from the rest of
    its own searches (`exclude_ids`) so that a same-window reuse is reported as
    one, rather than as a corpus hit that happens to have been written a second
    ago.

    A row's `matched_in` says which comparison found it:

    * `corpus` -- the picture is already indexed, from some earlier run.
    * `batch` -- the picture is another link in *this* run, submitted earlier.
      The newer submission is the one flagged, against the oldest link it
      matches; the original is never flagged for having been reused later.

    Both go through the same threshold and the same log row, ranked as one list --
    a sibling at 0.97 outranks a corpus hit at 0.93 and vice versa.

    What persists is the *check*: one row per candidate in `image_matches`, under
    the `match_id` each result carries. `match_ids` on the response is the run's
    handle on that log, which is what lets a screen show the results of this run
    rather than of every check ever made.

    **A repeated URL is ignored, not re-checked.** The same link twice in one
    window, or a link the URL log has already seen, is reported with status
    `skipped` and costs nothing -- no fetch, no embedding, no vision call. Pass
    `skip_seen=false` to check a known link anyway.

    The estimate comes from the ingest pricing, which is the closest honest
    number: a check runs the same vision probe and the same image embed and adds
    a scene-comparison embed, but writes no vectors. `usage` on the response is
    measured, not estimated.
    """
    settings = get_settings()
    _checked_dates(date_from, date_to)
    bar = settings.match_primary_threshold if threshold is None else threshold
    with_scene = settings.match_compare_scene if compare_scene is None else compare_scene
    filter_dict = _parse_json_object(filter_metadata, "filter_metadata") or None
    base_metadata = _parse_json_object(metadata, "metadata")
    # Two readings per image when the run also indexes: the query is embedded as a
    # RETRIEVAL_QUERY and the stored copy as a RETRIEVAL_DOCUMENT, which are
    # different vectors -- so the image is genuinely read twice.
    readings = 2 if index else 1

    db = _visit_db_or_503()
    try:
        total = await asyncio.to_thread(db.count, date_from, date_to, post_user)
        links = await asyncio.to_thread(db.latest_urls, limit, date_from, date_to, post_user)
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    window = _window(
        date_from, date_to, post_user, limit, with_scene, total, settings, readings=readings
    )
    budget = Budget(max_cost, settings, with_scene=with_scene, readings=readings)

    links, repeats = _deduped(links)
    # Asked once for the whole list rather than once per link, and before
    # anything is dispatched: this is the cheap question, and its whole purpose
    # is to stop the expensive ones from being asked.
    seen = await service.known_urls(links) if skip_seen else set()
    ignored = [
        VisitCheckResult(
            source_url=link,
            status="skipped",
            threshold=bar,
            message="Already ingested from this link, so it is already in the corpus.",
        )
        for link in links
        if link in seen
    ] + [
        VisitCheckResult(
            source_url=link,
            status="skipped",
            threshold=bar,
            message="The same link appears more than once in this window.",
        )
        for link in repeats
    ]
    pending = [link for link in links if link not in seen]

    if not pending:
        return VisitCheckResponse(
            dry_run=dry_run,
            window=window,
            urls=links,
            results=ignored,
            threshold=bar,
            indexed=index,
            duplicates_ignored=len(ignored),
            usage=UsageReport(estimated=False),
            message=(
                "No links match this window."
                if not links
                else f"Every one of the {len(links)} link(s) in this window has been seen "
                     f"before, so nothing was checked."
            ),
        )

    if dry_run:
        admits = budget.affordable(len(pending))
        return VisitCheckResponse(
            dry_run=True,
            window=window,
            urls=links,
            results=ignored,
            threshold=bar,
            indexed=index,
            duplicates_ignored=len(ignored),
            skipped=len(pending) - admits,
            stopped_early=admits < len(pending),
            usage=UsageReport(estimated=True),
            message=(
                f"{len(pending)} link(s) would be checked at about "
                f"${budget.expected_image * len(pending):.4f} "
                f"(${budget.expected_image:.6f}/image); worst case "
                f"${budget.worst_case_image * len(pending):.4f}. Nothing would be "
                "indexed or logged."
                + (
                    f" {len(ignored)} repeated link(s) would be ignored."
                    if ignored
                    else ""
                )
                + (
                    f" The ${max_cost:.2f} ceiling admits about {admits}, so the run "
                    f"would stop early."
                    if admits < len(pending)
                    else ""
                )
            ),
        )

    skipped = 0

    # Phase 1's output, keyed by position in `pending`. Still a dict rather than a
    # list: phase 1 runs in order now, but a link that failed to download leaves
    # no entry, and phase 2 has to be able to tell a gap from a result.
    examined: Dict[int, _Examined] = {}
    failures: Dict[int, str] = {}
    indexed_as: Dict[int, str] = {}
    index_errors: Dict[int, str] = {}
    # Every image this run has put into the corpus, excluded from the searches of
    # the images still to come. A run that indexes as it goes would otherwise find
    # its own earlier images and call them corpus hits.
    own: List[str] = []

    async def process(position: int, link: str) -> bool:
        """Phase 1: search the corpus, read the scene, then index. One link.

        No verdict: a run has to be compared against itself before one can be
        taken, and that cannot happen until every link has been examined.

        Returns False when the cost ceiling refused this link, which is the
        signal to stop the run -- it will refuse every remaining one too.
        """
        if budget.stopped or not budget.reserve():
            budget.stopped = True
            return False

        # One reservation was taken, so exactly one `record` gives it back --
        # whatever happens in between.
        spent = Usage(estimated=False)
        try:
            try:
                image_bytes, mime_type = await _load_url(link)
            except UploadValidationError as exc:
                failures[position] = str(exc)
                return True

            # `own` holds every image this run has already indexed, and running in
            # order is what finally makes that list mean what it says. It used to
            # be snapshotted mid-lane and still raced: another lane could upsert
            # between the snapshot and the search, so image 40 found image 12 of
            # the same run in the corpus and reported it as a corpus hit -- a
            # stale-looking finding for a picture submitted seconds earlier in
            # this very window. In sequence there is no in-between.
            try:
                found = await _examine_link(
                    request,
                    service,
                    settings,
                    link=link,
                    image_bytes=image_bytes,
                    mime_type=mime_type,
                    alternatives=alternatives,
                    filter_dict=filter_dict,
                    with_scene=with_scene,
                    exclude_ids=list(own),
                )
            except Exception as exc:  # a model or index failure, not a bad link
                logger.warning("Check failed for %s: %s", link, exc)
                failures[position] = str(exc)
                return True

            spent = spent + found.usage
            examined[position] = found

            if not index:
                return True

            # After its own search, never before: an image indexed first would
            # be returned as its own nearest neighbour at 1.0.
            item_metadata = {
                **base_metadata,
                "source_url": link,
                "source": "visit_db_check",
            }
            try:
                ingested = await service.ingest_image(
                    image_bytes=image_bytes,
                    mime_type=mime_type,
                    metadata=item_metadata,
                    with_scene=with_scene,
                )
                ingested.source_url = link
                if ingested.status == "success":
                    ingested.url = link
                await service.record_url(
                    link,
                    ingested,
                    size_bytes=len(image_bytes),
                    mime_type=mime_type,
                    metadata={
                        **item_metadata,
                        "content_sha256": content_id(image_bytes, prefix="sha")[4:],
                    },
                )
            except Exception as exc:
                logger.warning("Indexing failed for %s: %s", link, exc)
                index_errors[position] = str(exc)
                return True

            spent = spent + _as_usage(ingested.usage)
            if ingested.status == "success":
                indexed_as[position] = ingested.image_id
                own.append(ingested.image_id)
            else:
                # Not fatal to the check: the answer was already given, and a
                # failed index is reported per row rather than raised.
                index_errors[position] = ingested.message or "indexing failed"
            return True
        finally:
            budget.record(spent)

    # One link at a time, newest first. Every image here is a vision call and two
    # embed calls against one rate-limited Gemini account, so lanes never bought
    # throughput -- they moved the queue into the API, and made which image saw
    # which depend on who finished first.
    for position, link in enumerate(pending):
        if not await process(position, link):
            # The ceiling refused this one and will refuse the rest for the same
            # reason. A run stopped here has checked a prefix of the window, which
            # is a point it can be resumed from.
            skipped = len(pending) - position
            break

    # --- phase 2: the run against itself ------------------------------------
    #
    # A check is a read, so nothing in this window is in the corpus -- which
    # means phase 1 could not possibly have caught one photograph submitted for
    # two visits inside the same window. This is where that is caught.
    attempted = sorted(examined)
    compare_limit = int(settings.batch_compare_max)
    compared = compare_limit <= 0 or len(attempted) <= compare_limit
    siblings: Dict[int, Tuple[int, float]] = {}
    if compared and len(attempted) > 1:
        siblings = await run_in_threadpool(
            _batch_siblings,
            attempted,
            {index: examined[index].embedding for index in attempted},
            {index: pending[index] for index in attempted},
            {index: examined[index].query.image_id for index in attempted},
            bar,
        )

    # --- phase 3: decide, log, report ---------------------------------------
    checked: List[VisitCheckResult] = []
    batch_flagged = 0
    # Every link this run attempted, as a set, so a candidate can be attributed to
    # this window or to the corpus by where it came from rather than by which lane
    # happened to index it first. Built once: `pending` can be 250 long and this is
    # asked per flagged row.
    run_links = set(pending)
    # `position`, not `index`: `index` is the boolean that says whether to write
    # each image into the corpus, and shadowing it here would silently turn
    # indexing on for every row after the first.
    for position, link in enumerate(pending):
        if position in failures:
            checked.append(
                VisitCheckResult(
                    source_url=link,
                    status="error",
                    threshold=bar,
                    message=failures[position],
                )
            )
            continue
        found = examined.get(position)
        if found is None:
            continue  # the ceiling never admitted it

        refs = list(found.refs)
        matched_in = ""
        sibling = siblings.get(position)
        if sibling is not None:
            other, score = sibling
            refs.append(
                _batch_ref(other, {other: examined[other].query.image_id}, {other: pending[other]}, score)
            )
            # Re-ranked as one list. A sibling at 0.97 outranks a corpus hit at
            # 0.93, and the reverse, and `_decide` then applies the bar to
            # whichever actually came closest.
            refs.sort(key=lambda ref: ref.score, reverse=True)

        verdict = _decide(refs, bar)
        primary, rest, passed, message = (
            verdict.primary,
            verdict.rest,
            verdict.passed,
            verdict.message,
        )

        # The same after-the-fact URL comparison the single check makes. This is
        # where 53 of the first 66 self-matches in the log came from: a link whose
        # own vector was already in the corpus -- because an earlier run indexed it
        # while the URL log was switched off, so `skip_seen` had nothing to skip on
        # -- found itself at 1.0000 and was recorded as `matched_in: corpus`, which
        # reads as "already submitted" on the Fraud results screen.
        #
        # Appended, not substituted. A link can be in the corpus already AND be a
        # duplicate of some other visit's photograph, and those are two separate
        # findings -- overwriting the message with the first used to lose the
        # second, which is the one a reviewer acts on.
        self_match = verdict.self_match
        if self_match:
            message += (
                f" This link is also already in the corpus: it found its own copy, "
                f"{verdict.self_hit.image_id}, at {verdict.self_hit.score:.4f}. That is the "
                f"image itself, not a duplicate of it."
            )

        if passed and primary is not None:
            # Attributed by the candidate's own source URL against this run's list
            # of links -- not by the batch marker, and not by "was this id indexed
            # by this run".
            #
            # The marker alone was wrong, and raced. `exclude_ids` is meant to keep
            # a run's own freshly-indexed images out of the rest of its searches,
            # but the snapshot is taken before the search and another lane can
            # upsert in between -- so image 40 could still find image 12 of the
            # same run in the corpus, arrive without the marker, and be reported as
            # `corpus`: a stale-looking hit for a picture submitted minutes ago in
            # this very window. Comparing URLs settles it after the fact, over the
            # list the database returned, so the answer no longer depends on which
            # lane won.
            #
            # Ids cannot do this job: an image is filed under a hash of its own
            # bytes, so a picture ALREADY in the corpus and submitted again is
            # indexed under the id it already had, and "this run indexed that id"
            # would call that a same-window reuse. The URL is what distinguishes
            # where a picture came from.
            source = (primary.metadata or {}).get("source_url") or ""
            matched_in = "batch" if source and source in run_links else "corpus"
            if matched_in == "batch":
                batch_flagged += 1
                message = (
                    f"Already submitted in this same window: matches {primary.image_id} at "
                    f"{primary.score:.4f}, at or above the threshold of {bar:.2f}. That is "
                    f"another link in this same run, submitted earlier."
                )

        index_id = indexed_as.get(position)
        report = usage_report(found.usage, settings)
        match_id = await _log_check(
            service,
            query=found.query,
            link=link,
            refs=refs,
            bar=bar,
            passed=passed,
            ranked_by=found.ranked_by,
            message=message,
            query_scene=found.query_scene,
            report=report,
            filter_dict=filter_dict,
            alternatives=alternatives,
            primary=primary,
            with_scene=with_scene,
            log_metadata={
                "source": "visit_db_check",
                # A real duplicate outranks the self-hit here. "self" is what a
                # link that found only its own copy is called -- the log is what
                # the Fraud results screen reads, and calling that a corpus hit is
                # what put 53 self-matches in there labelled "already submitted".
                "matched_in": matched_in or ("self" if self_match else "none"),
            },
        )

        closest = primary or (rest[0] if rest else None)
        comparison = closest.comparison if closest else None
        checked.append(
            VisitCheckResult(
                source_url=link,
                status="checked",
                query_image_id=found.query.image_id,
                verdict="match" if passed else "no_match",
                primary_match_found=passed,
                matched_in=matched_in or ("self" if self_match else ""),
                self_match=self_match,
                best_score=verdict.best_score,
                threshold=bar,
                closest_image_id=closest.image_id if closest else "",
                closest_url=closest.url if closest else None,
                closest_ingested_at=(closest.ingest.ingested_at if closest and closest.ingest else None),
                agreement=comparison.agreement if comparison else None,
                combined_score=comparison.combined_score if comparison else None,
                total_candidates=len(refs),
                # Every candidate, not only a winner. The threshold sets the flag;
                # it does not decide what comes back, because the closest thing in
                # the corpus at 0.87 is exactly what a reviewer needs to see before
                # accepting a visit that was reported as clean.
                candidates=[_candidate(rank, ref, primary) for rank, ref in enumerate(refs)],
                ranked_by=found.ranked_by,
                indexed=index_id is not None,
                indexed_image_id=index_id or "",
                index_message=index_errors.get(position, ""),
                match_id=match_id,
                usage=report,
                message=message,
            )
        )

    results = checked + ignored

    # A self-match is not a finding, and it no longer clears the bar either --
    # `_decide` takes the best image score among candidates that are NOT this
    # link's own copy, so `primary_match_found` is already the duplicate finding
    # and needs no second subtraction here. Subtracting again is what would go
    # wrong now: a link that is both in the corpus already and a duplicate of a
    # different visit is one of each, and the old `and not r.self_match` dropped
    # the finding a reviewer acts on.
    self_matched = sum(1 for r in checked if r.self_match)
    flagged = sum(1 for r in checked if r.primary_match_found)
    failed = sum(1 for r in checked if r.status == "error")
    ran = sum(1 for r in checked if r.status == "checked")
    in_corpus = flagged - batch_flagged
    spent = _batch_usage(checked)

    message = (
        f"{ran} of {len(checked)} attempted link(s) checked for ${spent.cost_usd:.4f}. "
        f"{in_corpus} already in the corpus at or above {bar:.2f}; "
        f"{batch_flagged} duplicated inside this window; {ran - flagged} not found."
    )
    if self_matched:
        message += (
            f" {self_matched} link(s) found their own copy already in the corpus, which is "
            f"the image itself and not a duplicate; they are not counted as flagged."
        )
    if index:
        message += f" {len(indexed_as)} indexed into the corpus after being checked."
        if index_errors:
            message += f" {len(index_errors)} could not be indexed."
    else:
        message += " Nothing was indexed."
    if ignored:
        message += f" {len(ignored)} repeated link(s) ignored."
    if failed:
        message += f" {failed} link(s) would not download."
    if skipped:
        message += (
            f" The ${max_cost:.2f} ceiling stopped the run with {skipped} link(s) unattempted."
        )
    if not compared and len(attempted) > 1:
        message += (
            f" The {len(attempted)} images in this run were NOT compared against each other: "
            f"BATCH_COMPARE_MAX is {compare_limit}. Duplicates inside the window were not "
            f"looked for."
        )

    return VisitCheckResponse(
        dry_run=False,
        window=window,
        urls=links,
        results=results,
        threshold=bar,
        total_checked=ran,
        total_flagged=flagged,
        total_in_corpus=in_corpus,
        total_batch_duplicates=batch_flagged,
        total_self_matches=self_matched,
        total_clear=ran - flagged,
        total_failed=failed,
        total_indexed=len(indexed_as),
        total_index_failed=len(index_errors),
        indexed=index,
        batch_compared=compared,
        stopped_early=skipped > 0,
        skipped=skipped,
        duplicates_ignored=len(ignored),
        match_ids=[r.match_id for r in checked if r.match_id],
        usage=spent,
        message=message,
    )


# --- the corpus, in aggregate ------------------------------------------------


@router.get("/corpus", response_model=CorpusReport, tags=["Main API 1 - Ingest"])
async def corpus(service: EmbeddingService = Depends(get_embedding_service)):
    """What the index holds, and what putting it there cost.

    Two questions the Corpus screen asks: what are these pictures *of*
    (`primary_subject`, most common first) and where did the money go (the three
    billable lines, largest first). Both are read off `image_scenes`, the
    readable copy of every vector; the vectors themselves cannot answer
    either without decoding all of them.

    Both are SQL aggregates -- a `GROUP BY` and a row of `SUM`s -- not a read of
    every row folded in Python. This screen is opened often and the corpus is
    tens of thousands of rows wide with free text in it; pulling all of it back
    to count it is the CSV-era habit this migration exists to break.
    """
    settings = get_settings()
    mix = await service.scene_subject_mix()
    usage = await service.scene_usage_totals()

    totals = Usage(
        estimated=False,
        vision_input_tokens=usage["vision_input_tokens"],
        vision_output_tokens=usage["vision_output_tokens"],
        vision_thought_tokens=usage["vision_thought_tokens"],
        image_embed_tokens=usage["image_embed_tokens"],
    )

    images = usage["images"]
    subject_mix = [
        MixSlice(
            key=slice_["subject"],
            label=slice_["subject"].replace("_", " ").capitalize(),
            count=slice_["images"],
            value=float(slice_["images"]),
            share=slice_["images"] / images if images else 0.0,
        )
        for slice_ in mix
    ]

    # Thought tokens bill at the output rate, so they are folded into that line
    # rather than given one of their own -- but they are still counted, which is
    # what makes an unbounded thinking budget visible in this number at all.
    output_tokens = totals.vision_output_tokens + totals.vision_thought_tokens
    lines = [
        ("vision_output_tokens", "Vision output", output_tokens, settings.price_vision_output_per_m),
        ("vision_input_tokens", "Vision input", totals.vision_input_tokens, settings.price_vision_input_per_m),
        ("image_embed_tokens", "Image embed", totals.image_embed_tokens, settings.price_embed_per_m),
    ]
    priced = [(key, label, tokens, tokens * rate / 1_000_000.0) for key, label, tokens, rate in lines]
    spend = sum(usd for _, _, _, usd in priced) or 0.0
    cost_mix = [
        MixSlice(key=key, label=label, count=tokens, value=round(usd, 8),
                 share=(usd / spend) if spend else 0.0)
        for key, label, tokens, usd in sorted(priced, key=lambda row: -row[3])
    ]

    return CorpusReport(
        total_images=images,
        total_embeddings=await service.count(),
        dimension=settings.embedding_dimension,
        index=VECTOR_TABLE,
        total_tokens=totals.total_tokens,
        total_cost_usd=round(spend, 8),
        avg_tokens_per_image=round(totals.total_tokens / images, 2) if images else 0.0,
        avg_cost_per_image_usd=round(spend / images, 8) if images else 0.0,
        field_count=len(FIELDS),
        subject_mix=subject_mix,
        cost_mix=cost_mix,
    )


def _as_int(value) -> int:
    """A CSV cell as a count. A blank, a null or a dash is zero."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0

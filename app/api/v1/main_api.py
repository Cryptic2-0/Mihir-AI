"""The two main APIs. Images come in as URLs.

Everything the service does is reachable through two calls:

* **POST /api/v1/main/ingest** -- put images into the database. Takes URLs (one
  or many), downloads each one, embeds it, reads its scene with the vision
  probe, embeds that description too, and stores both vectors in Pinecone.
  The image bytes are *not* kept: the URL is the copy, recorded on the vector
  and as a row in `urls.csv`, in the dialect MySQL's `LOAD DATA` reads. Set
  STORE_IMAGE_FILES to keep a local copy as well.
* **POST /api/v1/main/match** -- ask what the database already holds that looks
  like the image at this URL. Same input. Nothing is added to the corpus: the
  image is downloaded, embedded, compared and dropped. The *check* is recorded
  though -- one row per candidate in `matches.csv`, joined to the ingest side by
  `candidate_image_id`, because "what did we compare this against, and what did
  we answer" is the question this service exists to be asked later.

**Uploads are not accepted here.** The calling system already holds S3 links to
the visit selfies, and passing a link rather than 3 MB of multipart body means
the URL itself becomes part of the record -- which is the thing neither
Pinecone nor `scenes.csv` is keyed by, and the thing an auditor asks for first.
The upload path still exists on the older, finer-grained routes
(`POST /api/v1/images`, `POST /api/v1/match`) for callers that only have bytes.
"""
import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from app.api.v1.links import image_url, viewable_url
from app.config import get_settings
from app.core.budget import Budget
from app.core.costing import IMAGE_EMBED_TOKENS, Usage
from app.core.image_fetch import ImageFetchError, fetch_image, parse_urls
from app.core.image_fields import FIELDS
from app.core.image_store import InvalidImageIdError, content_id, validate_image_id
from app.core.uploads import UploadValidationError, validate_image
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
    from, when it was indexed, what happened to its scene vector and what the
    two model calls cost -- so this is a rename, not a lookup. A match hit is
    therefore complete on its own: nothing here needs the CSV, a local file, or
    a second query.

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
            "scene_embed_tokens",
            "total_tokens",
            "cost_usd",
        )
        if metadata.get(name) is not None
    }
    filename = metadata.get("filename")
    return IngestRecord(
        ingested_at=metadata.get("ingested_at"),
        source_url=metadata.get("source_url"),
        mime_type=metadata.get("mime_type"),
        content_sha256=metadata.get("content_sha256"),
        size_bytes=int(metadata.get("size_bytes") or 0),
        dimensions=int(metadata.get("dimensions") or 0),
        # The presence of a filename *is* the answer: ingestion omits the key
        # rather than blanking it when no copy was written.
        stored_locally=bool(filename),
        filename=filename,
        scene_status=metadata.get("scene_status"),
        scene_indexed=bool(metadata.get("scene_indexed")),
        scene_vector_id=metadata.get("scene_vector_id"),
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
        scene_embed_tokens=report.scene_embed_tokens,
        estimated=report.estimated,
    )


def _batch_usage(results: List[EmbedResult]) -> UsageReport:
    """Add up what a batch cost, so the caller does not have to.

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
            scene_embed_tokens=totals.scene_embed_tokens + usage.scene_embed_tokens,
            total_tokens=totals.total_tokens + usage.total_tokens,
            cost_usd=round(totals.cost_usd + usage.cost_usd, 8),
            estimated=totals.estimated or usage.estimated,
        )
    return totals


# --- API 1: ingest -----------------------------------------------------------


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
    store_files: Optional[bool] = Form(
        default=None,
        json_schema_extra={"default": get_settings().store_image_files},
        description="Keep a local copy of the bytes as well as the link; "
                    "defaults to STORE_IMAGE_FILES",
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Download images from URLs and store them in the vector database.

    One URL or many, in one field, e.g.
    `https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png`

    Each image is processed independently: it is downloaded, embedded, the
    vision probe reads what is in it, that description is embedded as a second
    vector, and both are written to Pinecone -- the image vector in the default
    namespace, the scene vector in its own.

    **The downloaded bytes are not kept.** The URL they came from is the copy,
    and it is recorded twice: on the vector as `source_url`, and as a row in the
    URL CSV. So `url` on each result is that same link -- where the image
    actually lives -- rather than a route on this server. Set
    `STORE_IMAGE_FILES=true` to keep a local copy too, and `url` becomes the
    local one.

    One bad item does not fail the request. Every URL gets its own entry in
    `results` with `status` "success" or "error", in the order it was
    submitted, so a batch returns a partial success rather than nothing -- and
    a dead link is still logged, which is the point of logging URLs at all.
    """
    settings = get_settings()
    print("Incoming request payload:")
    print(f"  urls        = {urls!r}")
    print(f"  image_ids   = {image_ids!r}")
    print(f"  metadata    = {metadata!r}")
    print(f"  scene       = {scene!r}")
    print(f"  store_files = {store_files!r}")
    logger.info(
        "ingest request | urls=%r image_ids=%r metadata=%r scene=%r store_files=%r",
        urls, image_ids, metadata, scene, store_files,
    )
    base_metadata = _parse_json_object(metadata, "metadata")
    keep_files = settings.store_image_files if store_files is None else store_files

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

    def label(index: int) -> str:
        """A name to report an item under when it failed before it got an id."""
        if ids[index]:
            return ids[index]
        # The last path segment, which is what a person recognises in a list of
        # signed S3 links; the whole URL is on the result anyway.
        return links[index].split("?", 1)[0].rsplit("/", 1)[-1] or f"url-{index}"

    semaphore = asyncio.Semaphore(settings.batch_concurrency)

    async def process(index: int) -> Tuple[int, EmbedResult]:
        async with semaphore:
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
                return index, failed

            result = await service.ingest_image(
                image_bytes=image_bytes,
                mime_type=mime_type,
                image_id=ids[index],
                metadata=item_metadata,
                # The URL is the copy. Nothing is written to our disk unless
                # STORE_IMAGE_FILES -- or this request -- says otherwise.
                store_file=keep_files,
                with_scene=scene,
            )
            result.source_url = url
            if result.status == "success":
                result.url = image_url(request, result.image_id) if keep_files else url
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
            return index, result

    done = await asyncio.gather(*(process(i) for i in range(total)))
    ordered = [result for _, result in sorted(done, key=lambda row: row[0])]

    succeeded = sum(1 for r in ordered if r.status == "success")
    return EmbedResponse(
        results=ordered,
        total_processed=succeeded,
        total_failed=len(ordered) - succeeded,
        usage=_batch_usage(ordered),
    )


# --- API 2: match ------------------------------------------------------------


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
    index_query: bool = Form(
        default=False,
        description="Also add the query image to the corpus, so the search doubles "
                    "as ingestion. Off by default: a match is a read, and a caller "
                    "asking what the corpus holds has not asked to change it.",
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

    Every candidate comes back with the whole ingest that put it there --
    `ingest` carries its source URL, when it was indexed, whether its scene was
    embedded and what the two model calls cost, read off the vector's own
    metadata rather than from any local file.

    Two comparisons run, not one: the **image vectors** (do these two pictures
    look alike) and the **scene answers** (same kind of site, same stage of
    work, same equipment, same number of people). The image search chooses the
    candidates; the scene evidence only re-ranks them.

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
    filter_dict = _parse_json_object(filter_metadata, "filter_metadata") or None

    link = (url or "").strip()
    if not link:
        raise HTTPException(status_code=400, detail="Supply the image as a `url`")

    try:
        image_bytes, mime_type = await _load_url(link)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    query = QueryImageRef(
        image_id=content_id(image_bytes),
        source="url",
        source_url=link,
    )

    # Fetch one more than asked for: when nothing clears the bar the top
    # candidate is demoted into the alternatives, and the caller should still
    # get the number of rows they asked to see.
    hits = await service.find_similar(
        image_bytes=image_bytes,
        mime_type=mime_type,
        top_k=alternatives + 1,
        filter_metadata=filter_dict,
    )
    usage = Usage(image_embed_tokens=IMAGE_EMBED_TOKENS)

    query_scene = None
    comparisons: Dict[str, Any] = {}
    ranked_by = "image"
    if with_scene:
        query_scene, probe_usage = await service.analyse(image_bytes, mime_type)
        usage = usage + probe_usage
        if query_scene is not None and hits:
            compared, compare_usage = await service.compare_to_scene(query_scene, hits)
            usage = usage + compare_usage
            hits = [item for item, _ in compared]
            comparisons = {item.image_id: comparison for item, comparison in compared}
            ranked_by = "combined"

    async def to_ref(hit) -> MatchedImageRef:
        # The link the candidate was ingested from, which is where its bytes
        # still live; the local file route only if a copy was ever kept.
        candidate_url = (hit.metadata or {}).get("source_url")
        stored = False if candidate_url else await service.file_exists(hit.image_id)
        comparison = comparisons.get(hit.image_id)
        return MatchedImageRef(
            image_id=hit.image_id,
            url=viewable_url(request, hit.image_id, candidate_url, stored),
            score=hit.score,
            metadata=hit.metadata,
            # The ingest that put this image here, read off the same metadata
            # the search already returned: no extra query, and nothing that
            # depends on a local file still existing.
            ingest=ingest_record(hit.metadata),
            scene=hit.scene,
            comparison=SceneComparison(**comparison.to_dict()) if comparison else None,
        )

    refs = [await to_ref(hit) for hit in hits]

    # After the search, never before: a query indexed first would be returned
    # as its own nearest neighbour at a score of 1.0, and every later candidate
    # would be pushed one place down the list the caller asked to see.
    indexed_as = None
    if index_query:
        ingested = await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=mime_type,
            metadata={"source_url": link, "source": "match"},
            store_file=settings.store_image_files,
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

    # The threshold is read against the image-vector score, not the blended
    # one: that is the number the corpus was calibrated on, and it is the one
    # that answers "is this the same photograph".
    best_score = refs[0].score if refs else None
    passed = best_score is not None and best_score >= bar

    if not refs:
        primary, rest = None, []
        message = "The database is empty, or nothing matched the filter."
    elif passed:
        primary, rest = refs[0], refs[1:]
        message = (
            f"Matched {primary.image_id} at {best_score:.4f}, at or above the "
            f"threshold of {bar:.2f}."
        )
    else:
        # Deliberately no primary. Every candidate stays visible underneath.
        primary, rest = None, refs
        message = (
            f"No highly similar image in the database: the closest scored "
            f"{best_score:.4f}, below the threshold of {bar:.2f}. "
            f"{len(rest)} nearest candidate(s) listed as alternatives."
        )

    if index_query:
        message += (
            f" The query was also indexed, as {indexed_as}."
            if indexed_as
            else " Indexing the query was asked for but failed; nothing was added."
        )

    report = usage_report(usage, settings)
    # Logged after the answer is assembled, so the row records what the caller
    # was actually told -- including a check that found nothing, which is the
    # outcome most worth being able to prove later.
    match_id = await service.record_match(
        query_image_id=query.image_id,
        query_url=link,
        candidates=[ref.model_dump() for ref in refs],
        threshold=bar,
        primary_match_found=passed,
        ranked_by=ranked_by,
        message=message,
        query_scene=query_scene,
        usage=report,
        metadata={"filter": filter_dict or {}, "alternatives_requested": alternatives},
    )

    return MainMatchResponse(
        query=query,
        primary_match_found=passed,
        primary_match=primary,
        alternatives=rest,
        best_score=best_score,
        threshold=bar,
        message=message,
        query_scene=query_scene,
        ranked_by=ranked_by,
        total_candidates=len(refs),
        match_id=match_id,
        query_indexed=indexed_as is not None,
        usage=report,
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

    Read from the CSV rather than from Pinecone: "which links have I sent, and
    which of them failed" is a question about the log, and answering it locally
    costs nothing and no query units.
    """
    rows = await service.url_records()
    if url_status:
        rows = [row for row in rows if (row.get("status") or "").lower() == url_status.lower()]
    if image_id:
        rows = [row for row in rows if (row.get("image_id") or "") == image_id]

    total = len(rows)
    window = rows[offset : offset + limit]

    # Checked once per image rather than once per row -- several links can share
    # an image_id, and each check is a hop into the thread pool -- and not at
    # all when the main API is not keeping copies, which is the default.
    on_disk = (
        {
            image_id: await service.file_exists(image_id)
            for image_id in {row.get("image_id") for row in window if row.get("image_id")}
        }
        if get_settings().store_image_files
        else {}
    )
    records = [
        UrlRecord(
            **{
                **row,
                # The local copy, where one was kept. `source_url` is the image
                # itself and is already a column of its own.
                "url": image_url(request, row["image_id"])
                if on_disk.get(row.get("image_id"))
                else None,
            }
        )
        for row in window
    ]
    return UrlRecordsResponse(
        records=records,
        total=total,
        totals=await service.url_totals(),
        csv_path=str(get_settings().url_csv_path),
    )


@router.get("/urls/export.csv", response_class=PlainTextResponse, tags=["Main API 1 - Ingest"])
async def export_urls(service: EmbeddingService = Depends(get_embedding_service)):
    """Download the URL log as CSV -- the file on disk, served verbatim.

    Written to be read by MySQL: every field quoted, quotes doubled, rows
    terminated by a bare newline, one header row. `GET /main/urls/schema.sql`
    returns the `CREATE TABLE` and `LOAD DATA` that import it.
    """
    body = await service.url_csv()
    return PlainTextResponse(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="urls.csv"'},
    )


@router.get("/urls/schema.sql", response_class=PlainTextResponse, tags=["Main API 1 - Ingest"])
async def urls_schema(service: EmbeddingService = Depends(get_embedding_service)):
    """The MySQL table definition and the `LOAD DATA` that fills it.

    The same text is written next to the CSV as `urls_schema.sql` the first
    time the log is created, so the import does not depend on this endpoint
    being reachable.
    """
    return PlainTextResponse(
        content=await service.url_schema_sql(),
        media_type="application/sql",
        headers={"Content-Disposition": 'attachment; filename="urls_schema.sql"'},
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

    A match writes nothing to Pinecone -- it is a read -- so this file is the
    only record that the check happened. `match_id` groups the candidates of one
    check; `candidate_rank` orders them, 0 first; `is_primary` marks the one
    that was reported as the match.
    """
    rows = await service.match_records()
    if match_id:
        rows = [row for row in rows if row.get("match_id") == match_id]
    if candidate_image_id:
        rows = [row for row in rows if row.get("candidate_image_id") == candidate_image_id]
    if verdict:
        rows = [row for row in rows if (row.get("verdict") or "").lower() == verdict.lower()]
    if primary_only:
        rows = [row for row in rows if row.get("is_primary")]

    total = len(rows)
    return MatchRecordsResponse(
        records=[MatchRecord(**row) for row in rows[offset : offset + limit]],
        total=total,
        totals=await service.match_totals(),
        csv_path=str(get_settings().match_csv_path),
    )


@router.get("/matches/export.csv", response_class=PlainTextResponse, tags=["Main API 2 - Match"])
async def export_matches(service: EmbeddingService = Depends(get_embedding_service)):
    """Download the match log as CSV -- the file on disk, served verbatim.

    Same dialect as the URL log, for the same reason: every field quoted, quotes
    doubled, rows terminated by a bare newline, one header row.
    `GET /main/matches/schema.sql` returns the statements that import it.
    """
    return PlainTextResponse(
        content=await service.match_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="matches.csv"'},
    )


@router.get("/matches/schema.sql", response_class=PlainTextResponse, tags=["Main API 2 - Match"])
async def matches_schema(service: EmbeddingService = Depends(get_embedding_service)):
    """The MySQL table definition and the `LOAD DATA` that fills it.

    The generated file notes the join back to the ingest side:
    `image_matches.candidate_image_id = image_urls.image_id`.
    """
    return PlainTextResponse(
        content=await service.match_schema_sql(),
        media_type="application/sql",
        headers={"Content-Disposition": 'attachment; filename="matches_schema.sql"'},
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
) -> VisitLinksResponse:
    """The window, the count in it, and what ingesting it would cost."""
    budget = Budget(0.0, settings, with_scene=with_scene)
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

    return _window(date_from, date_to, post_user, limit, with_scene, total, settings)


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
    concurrency: Optional[int] = Form(
        default=None, ge=1, le=64, description="Images in flight at once; defaults to BATCH_CONCURRENCY"
    ),
    scene: Optional[bool] = Form(
        default=None, description="Run the vision probe; defaults to SCENE_ANALYSIS_ENABLED"
    ),
    store_files: Optional[bool] = Form(
        default=None, description="Keep a local copy too; defaults to STORE_IMAGE_FILES"
    ),
    dry_run: bool = Form(
        default=False, description="Read the links and price them. No model calls, no writes."
    ),
    reset: bool = Form(
        default=False, description="Empty both Pinecone namespaces before the run"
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
    keep_files = settings.store_image_files if store_files is None else store_files
    lanes = concurrency or settings.batch_concurrency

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
        from app.core.vector_store import get_scene_vector_store, get_vector_store

        # The CSV logs are deliberately left alone. Wiping the index is a
        # decision about what the matcher can see; the logs are the record of
        # what was done, and a record deleted whenever the thing it describes is
        # rebuilt is not a record.
        await run_in_threadpool(get_vector_store().clear)
        await run_in_threadpool(get_scene_vector_store().clear)
        reset_done = True

    semaphore = asyncio.Semaphore(lanes)
    skipped = 0
    results: List[EmbedResult] = []
    lock = asyncio.Lock()

    async def process(index: int, url: str) -> Optional[Tuple[int, EmbedResult]]:
        nonlocal skipped
        async with semaphore:
            # Claimed inside the lane, not before it: a reservation taken while
            # the coroutine is still queued would hold budget that nothing is
            # spending, and the ceiling would admit fewer images than it can
            # afford.
            async with lock:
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
                async with lock:
                    budget.release()
                failed = EmbedResult(
                    image_id=url.split("?", 1)[0].rsplit("/", 1)[-1] or f"url-{index}",
                    status="error",
                    source_url=url,
                    message=str(exc),
                )
                await service.record_url(url, failed, metadata=item_metadata)
                return index, failed

            result = await service.ingest_image(
                image_bytes=image_bytes,
                mime_type=mime_type,
                metadata=item_metadata,
                store_file=keep_files,
                with_scene=with_scene,
            )
            result.source_url = url
            if result.status == "success":
                result.url = image_url(request, result.image_id) if keep_files else url

            async with lock:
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
            return index, result

    done = await asyncio.gather(*(process(i, url) for i, url in enumerate(links)))
    results = [result for _, result in sorted((d for d in done if d), key=lambda row: row[0])]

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


# --- the corpus, in aggregate ------------------------------------------------


@router.get("/corpus", response_model=CorpusReport, tags=["Main API 1 - Ingest"])
async def corpus(service: EmbeddingService = Depends(get_embedding_service)):
    """What the index holds, and what putting it there cost.

    Two questions the Corpus screen asks: what are these pictures *of*
    (`primary_subject`, most common first) and where did the money go (the four
    billable lines, largest first). Both are read off the scene CSV, which is
    the readable copy of every vector; Pinecone cannot answer either without
    downloading the corpus.
    """
    settings = get_settings()
    rows = await service.scene_records()

    subjects: Dict[str, int] = {}
    totals = Usage(estimated=False)
    for row in rows:
        subject = (row.get("primary_subject") or "").strip() or "unknown"
        subjects[subject] = subjects.get(subject, 0) + 1
        totals = totals + Usage(
            vision_input_tokens=_as_int(row.get("vision_input_tokens")),
            vision_output_tokens=_as_int(row.get("vision_output_tokens")),
            vision_thought_tokens=_as_int(row.get("vision_thought_tokens")),
            image_embed_tokens=_as_int(row.get("image_embed_tokens")),
            scene_embed_tokens=_as_int(row.get("scene_embed_tokens")),
        )

    images = len(rows)
    subject_mix = [
        MixSlice(
            key=name,
            label=name.replace("_", " ").capitalize(),
            count=count,
            value=float(count),
            share=count / images if images else 0.0,
        )
        for name, count in sorted(subjects.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # Thought tokens bill at the output rate, so they are folded into that line
    # rather than given one of their own -- but they are still counted, which is
    # what makes an unbounded thinking budget visible in this number at all.
    output_tokens = totals.vision_output_tokens + totals.vision_thought_tokens
    lines = [
        ("vision_output_tokens", "Vision output", output_tokens, settings.price_vision_output_per_m),
        ("vision_input_tokens", "Vision input", totals.vision_input_tokens, settings.price_vision_input_per_m),
        ("image_embed_tokens", "Image embed", totals.image_embed_tokens, settings.price_embed_per_m),
        ("scene_embed_tokens", "Scene embed", totals.scene_embed_tokens, settings.price_embed_per_m),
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
        total_scene_embeddings=await service.scene_count(),
        dimension=settings.embedding_dimension,
        index=settings.pinecone_index,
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

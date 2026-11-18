"""API 1 -- image ingestion, plus the routes that read and manage indexed images."""
import json
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status

from app.api.v1.links import viewable_url
from app.config import get_settings
from app.core import cache
from app.core.image_id import InvalidImageIdError, validate_image_id
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.core.vector_store_pg import TABLE as VECTOR_TABLE
from app.models.schemas import (
    ClearResponse,
    DeleteResponse,
    EmbedResponse,
    EmbedResult,
    ImageDetail,
    StatsResponse,
    UsageReport,
)
from app.services.embedding_service import EmbeddingService, get_embedding_service

router = APIRouter()


def _batch_usage(results: List[EmbedResult]) -> UsageReport:
    """Add up what a batch cost, so the caller does not have to.

    Failed items contribute whatever they did spend before failing -- usually
    nothing, but a probe that succeeded before the upsert did not is still
    billed.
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
            claude_input_tokens=totals.claude_input_tokens + usage.claude_input_tokens,
            claude_output_tokens=totals.claude_output_tokens + usage.claude_output_tokens,
            total_tokens=totals.total_tokens + usage.total_tokens,
            cost_usd=round(totals.cost_usd + usage.cost_usd, 8),
            estimated=totals.estimated or usage.estimated,
        )
    return totals


def _parse_metadata(raw: str) -> dict:
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON in metadata")
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="metadata must be a JSON object")
    return parsed


@router.post("", response_model=EmbedResponse, status_code=status.HTTP_200_OK, tags=["1. Ingestion"])
async def ingest_image(
    file: UploadFile = File(..., description="The image to embed and store"),
    image_id: Optional[str] = Form(None, description="Optional id; defaults to a content hash so re-uploads deduplicate"),
    metadata: str = Form("{}", description="Optional JSON object"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Embed an uploaded image and store it in the vector database."""
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Invalid file type: {file.content_type}")
    meta_dict = _parse_metadata(metadata)

    # HTML forms submit omitted text fields as "", so treat blank as "not given"
    # and fall back to the content hash.
    image_id = (image_id or "").strip() or None
    if image_id is not None:
        try:
            validate_image_id(image_id)
        except InvalidImageIdError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    try:
        image_bytes = await read_upload(file)
        validate_image(image_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    result = await service.ingest_image(
        image_bytes=image_bytes, mime_type=file.content_type, image_id=image_id, metadata=meta_dict
    )
    success = 1 if result.status == "success" else 0
    return EmbedResponse(
        results=[result],
        total_processed=success,
        total_failed=1 - success,
        usage=_batch_usage([result]),
    )


@router.post("/batch", response_model=EmbedResponse, status_code=status.HTTP_200_OK, tags=["1. Ingestion"])
async def ingest_batch(
    files: List[UploadFile] = File(...),
    image_ids: Optional[str] = Form(None, description="Optional comma-separated ids, one per file"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Embed and store several images in one call."""
    settings = get_settings()
    if len(files) > settings.max_batch_size:
        raise HTTPException(
            status_code=400,
            detail=f"Batch of {len(files)} exceeds the maximum of {settings.max_batch_size}",
        )

    ids: List[Optional[str]] = [None] * len(files)
    if image_ids:
        parsed = [i.strip() for i in image_ids.split(",")]
        if len(parsed) != len(files):
            raise HTTPException(status_code=400, detail=f"IDs ({len(parsed)}) must match files ({len(files)})")
        ids = list(parsed)

    # Validate everything up front so failures keep their position in the results.
    prepared: dict = {}
    results: dict = {}
    for index, file in enumerate(files):
        label = ids[index] or file.filename or f"file-{index}"
        if not file.content_type or not file.content_type.startswith("image/"):
            results[index] = EmbedResult(image_id=label, status="error", message=f"Invalid type: {file.content_type}")
            continue
        try:
            image_bytes = await read_upload(file)
            validate_image(image_bytes)
        except UploadValidationError as exc:
            results[index] = EmbedResult(image_id=label, status="error", message=str(exc))
            continue
        prepared[index] = (image_bytes, file.content_type)

    # One at a time. Each image is a vision call and two embed calls against the
    # same rate-limited account, so running several at once only moves where the
    # queueing happens -- and it made a partial failure depend on which lane got
    # there first.
    for index in prepared:
        image_bytes, mime_type = prepared[index]
        results[index] = await service.ingest_image(
            image_bytes=image_bytes, mime_type=mime_type, image_id=ids[index]
        )

    ordered = [results[i] for i in range(len(files))]
    success = sum(1 for r in ordered if r.status == "success")
    return EmbedResponse(
        results=ordered,
        total_processed=success,
        total_failed=len(ordered) - success,
        usage=_batch_usage(ordered),
    )


@router.get("/{image_id}", response_model=ImageDetail, tags=["Images"])
async def get_image(
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Return the metadata, scene answers and link for an indexed image."""
    metadata = await service.get_metadata(image_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail=f"No embedding stored for image_id '{image_id}'")
    # The link it came from is where it lives; this service keeps no bytes.
    url = viewable_url(metadata)
    # The CSV row is the fuller record -- untruncated summary, token counts and
    # cost -- so it is preferred over what fits in the vector's metadata.
    record = await service.scene_record(image_id)
    return ImageDetail(image_id=image_id, url=url, metadata=metadata, scene=record)


@router.delete("", response_model=ClearResponse, tags=["Images"])
async def clear_database(
    confirm: str = Query(..., description='Type the literal word DELETE to proceed'),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Empty the vector database and the three logs.

    Unrecoverable, so it will not run on a bare call: `confirm=DELETE` has to
    be spelled out. The vectors can be rebuilt by re-ingesting the links -- at
    roughly $0.0028 an image -- but the links themselves are in `image_urls`,
    which this wipes too.
    """
    if confirm != "DELETE":
        raise HTTPException(
            status_code=400,
            detail="Refusing to clear the database. Pass confirm=DELETE to proceed.",
        )
    outcome = await service.clear()
    return ClearResponse(index=VECTOR_TABLE, **outcome)


@router.delete("/{image_id}", response_model=DeleteResponse, tags=["Images"])
async def delete_image(
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Remove an image's vectors and every log row that pointed at it."""
    if not await service.exists(image_id):
        raise HTTPException(status_code=404, detail=f"No embedding stored for image_id '{image_id}'")
    await service.delete(image_id)
    return DeleteResponse(image_id=image_id, deleted=True)


stats_router = APIRouter()


@stats_router.get("/stats", response_model=StatsResponse, tags=["Images"])
async def stats(service: EmbeddingService = Depends(get_embedding_service)):
    """How many vectors the index holds, and what putting them there cost.

    `total_scene_records` should track `total_embeddings`. A gap between them
    means one side of an ingest failed to write -- a probe that never answered,
    or a database that could not be reached.
    """
    settings = get_settings()

    async def read():
        return {"totals": await service.scene_totals(), "count": await service.count()}

    # Every module open asks for this, and it is two whole-table aggregates.
    # Cleared by any write to our tables -- see `cache.invalidate_tables`.
    found = await cache.cached_async("stats:totals", None, read)
    totals = found["totals"]
    return StatsResponse(
        total_embeddings=found["count"],
        index=VECTOR_TABLE,
        dimension=settings.embedding_dimension,
        total_scene_records=totals["images"],
        total_tokens=totals["total_tokens"],
        total_cost_usd=totals["total_cost_usd"],
        avg_tokens_per_image=totals["avg_tokens_per_image"],
        avg_cost_per_image_usd=totals["avg_cost_per_image_usd"],
    )

"""API 1 -- image ingestion, plus the routes that serve and manage stored images."""
import asyncio
import json
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.api.v1.links import image_url, viewable_url
from app.config import get_settings
from app.core.image_store import InvalidImageIdError, validate_image_id
from app.core.uploads import UploadValidationError, read_upload, validate_image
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
            scene_embed_tokens=totals.scene_embed_tokens + usage.scene_embed_tokens,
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


def _with_url(request: Request, result: EmbedResult) -> EmbedResult:
    if result.status == "success":
        result.url = image_url(request, result.image_id)
    return result


@router.post("", response_model=EmbedResponse, status_code=status.HTTP_200_OK, tags=["1. Ingestion"])
async def ingest_image(
    request: Request,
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
    _with_url(request, result)
    success = 1 if result.status == "success" else 0
    return EmbedResponse(
        results=[result],
        total_processed=success,
        total_failed=1 - success,
        usage=_batch_usage([result]),
    )


@router.post("/batch", response_model=EmbedResponse, status_code=status.HTTP_200_OK, tags=["1. Ingestion"])
async def ingest_batch(
    request: Request,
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

    semaphore = asyncio.Semaphore(settings.batch_concurrency)

    async def run(index: int):
        image_bytes, mime_type = prepared[index]
        async with semaphore:
            return index, await service.ingest_image(
                image_bytes=image_bytes, mime_type=mime_type, image_id=ids[index]
            )

    for index, result in await asyncio.gather(*(run(i) for i in prepared)):
        results[index] = _with_url(request, result)

    ordered = [results[i] for i in range(len(files))]
    success = sum(1 for r in ordered if r.status == "success")
    return EmbedResponse(
        results=ordered,
        total_processed=success,
        total_failed=len(ordered) - success,
        usage=_batch_usage(ordered),
    )


@router.get("/{image_id}/file", name="get_image_file", tags=["Images"])
async def get_image_file(
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Serve the stored image bytes. This is what the returned links point at."""
    path = await service.file_path(image_id)
    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail=f"No stored file for image_id '{image_id}'")
    return FileResponse(path)


@router.get("/{image_id}", response_model=ImageDetail, tags=["Images"])
async def get_image(
    request: Request,
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Return the metadata, scene answers and link for an indexed image."""
    metadata = await service.get_metadata(image_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail=f"No embedding stored for image_id '{image_id}'")
    # An image ingested by URL has no bytes here; the link it came from is where
    # it lives, and answering with null when that URL is one field away is no
    # use to the caller.
    source_url = metadata.get("source_url")
    url = viewable_url(
        request,
        image_id,
        source_url,
        False if source_url else await service.file_exists(image_id),
    )
    # The CSV row is the fuller record -- untruncated summary, token counts and
    # cost -- so it is preferred over what fits in the vector's metadata.
    record = await service.scene_record(image_id)
    return ImageDetail(image_id=image_id, url=url, metadata=metadata, scene=record)


@router.delete("", response_model=ClearResponse, tags=["Images"])
async def clear_database(
    confirm: str = Query(..., description='Type the literal word DELETE to proceed'),
    delete_files: bool = Query(False, description="Also delete the stored image files from disk"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Empty the vector database.

    Unrecoverable, so it will not run on a bare call: `confirm=DELETE` has to
    be spelled out. `delete_files` is a second, separate switch because the
    image files may be the only copy in existence, while the vectors can
    always be rebuilt by re-ingesting them.
    """
    if confirm != "DELETE":
        raise HTTPException(
            status_code=400,
            detail="Refusing to clear the database. Pass confirm=DELETE to proceed.",
        )
    outcome = await service.clear(delete_files=delete_files)
    return ClearResponse(index=get_settings().pinecone_index, **outcome)


@router.delete("/{image_id}", response_model=DeleteResponse, tags=["Images"])
async def delete_image(
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Remove an image's vector and its stored file."""
    if not await service.exists(image_id) and not await service.file_exists(image_id):
        raise HTTPException(status_code=404, detail=f"No embedding stored for image_id '{image_id}'")
    await service.delete(image_id)
    return DeleteResponse(image_id=image_id, deleted=True)


stats_router = APIRouter()


@stats_router.get("/stats", response_model=StatsResponse, tags=["Images"])
async def stats(service: EmbeddingService = Depends(get_embedding_service)):
    """How many vectors the index holds, and what putting them there cost.

    `total_scene_records` should track `total_scene_embeddings`. A gap between
    them means one side of the pair failed to write -- a probe that never ran,
    or a CSV that could not be opened.
    """
    settings = get_settings()
    totals = await service.scene_totals()
    return StatsResponse(
        total_embeddings=await service.count(),
        index=settings.pinecone_index,
        dimension=settings.embedding_dimension,
        total_scene_embeddings=await service.scene_count(),
        total_scene_records=totals["images"],
        total_tokens=totals["total_tokens"],
        total_cost_usd=totals["total_cost_usd"],
        avg_tokens_per_image=totals["avg_tokens_per_image"],
        avg_cost_per_image_usd=totals["avg_cost_per_image_usd"],
    )

"""Multi-result search over the indexed images."""
import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from app.api.v1.links import image_url_if_stored
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.models.schemas import SearchResponse
from app.services.embedding_service import EmbeddingService, get_embedding_service

router = APIRouter()


def _parse_filter(raw: str) -> Optional[dict]:
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON filter")
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="filter_metadata must be a JSON object")
    return parsed or None


async def _attach_urls(request: Request, service: EmbeddingService, results):
    for item in results:
        stored = await service.file_exists(item.image_id)
        item.url = image_url_if_stored(request, item.image_id, stored)
    return results


@router.post("/image", response_model=SearchResponse, status_code=status.HTTP_200_OK, tags=["Search"])
async def search_by_image(
    request: Request,
    file: UploadFile = File(...),
    top_k: int = Form(5, ge=1, le=100),
    filter_metadata: str = Form("{}"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Return the top-K most similar images. Use /match for the single best hit plus links."""
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Invalid file type: {file.content_type}")
    filter_dict = _parse_filter(filter_metadata)

    try:
        image_bytes = await read_upload(file)
        validate_image(image_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    results = await service.search_by_image(
        image_bytes=image_bytes, mime_type=file.content_type, top_k=top_k, filter_metadata=filter_dict
    )
    await _attach_urls(request, service, results)
    return SearchResponse(results=results, total_results=len(results))


@router.post("/text", response_model=SearchResponse, status_code=status.HTTP_200_OK, tags=["Search"])
async def search_by_text(
    request: Request,
    query: str = Form(..., min_length=1),
    top_k: int = Form(5, ge=1, le=100),
    filter_metadata: str = Form("{}"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Text-to-image search: the embedding space is shared, so text finds images."""
    filter_dict = _parse_filter(filter_metadata)

    results = await service.search_by_text(text=query, top_k=top_k, filter_metadata=filter_dict)
    await _attach_urls(request, service, results)
    return SearchResponse(results=results, total_results=len(results))


@router.post("/scene", response_model=SearchResponse, status_code=status.HTTP_200_OK, tags=["Search"])
async def search_by_scene(
    request: Request,
    query: str = Form(..., min_length=1),
    top_k: int = Form(5, ge=1, le=100),
    filter_metadata: str = Form("{}"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Search the scene descriptions the vision model wrote at ingestion time.

    `/text` compares your words against the *image* vectors, across modalities.
    This compares them against a description of the image, text to text, so a
    query phrased like a description ("unfinished brick structure, no people")
    matches on the same terms the description was written in.
    """
    filter_dict = _parse_filter(filter_metadata)

    results = await service.search_scenes(text=query, top_k=top_k, filter_metadata=filter_dict)
    await _attach_urls(request, service, results)
    return SearchResponse(results=results, total_results=len(results))

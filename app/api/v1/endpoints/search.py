"""Multi-result search over the indexed images.

By image, and only by image. There were two text routes here -- `/text`, which
embedded a typed query and searched the image vectors across modalities, and
`/scene`, which searched a vector of each scene description -- and both are gone
with `embed_text`: an image is the only thing this service sends to
`embedContent` now. To find images by what is in them, filter `image_scenes` on
the questionnaire columns, which answers exactly rather than approximately.
"""
import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.v1.links import viewable_url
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


def _attach_urls(results):
    """Point every hit at the link it was ingested from -- the only copy there is."""
    for item in results:
        item.url = viewable_url(item.metadata)
    return results


@router.post("/image", response_model=SearchResponse, status_code=status.HTTP_200_OK, tags=["Search"])
async def search_by_image(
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
    _attach_urls(results)
    return SearchResponse(results=results, total_results=len(results))

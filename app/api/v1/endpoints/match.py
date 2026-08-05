"""API 2 -- find the most similar image in the database."""
import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from app.api.v1.links import image_url, image_url_if_stored
from app.config import get_settings
from app.core.costing import Usage
from app.core.costing import IMAGE_EMBED_TOKENS
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.models.schemas import (
    MatchedImageRef,
    MatchResponse,
    SceneComparison,
    UploadedImageRef,
)
from app.services.embedding_service import EmbeddingService, get_embedding_service, usage_report

router = APIRouter()


def _parse_filter(raw: str) -> Optional[dict]:
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON filter")
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="filter_metadata must be a JSON object")
    return parsed or None


@router.post("", response_model=MatchResponse, status_code=status.HTTP_200_OK, tags=["2. Matching"])
async def match_image(
    request: Request,
    file: UploadFile = File(..., description="The image to look for"),
    alternatives: int = Form(0, ge=0, le=20, description="How many runner-up matches to include"),
    filter_metadata: str = Form("{}", description="Optional JSON metadata filter"),
    store_query: bool = Form(True, description="Persist the uploaded image so it gets a durable link"),
    index_query: bool = Form(False, description="Also add the uploaded image to the searchable index"),
    compare_scene: Optional[bool] = Form(
        None,
        description="Also compare what the vision model reads in each image; "
                    "defaults to MATCH_COMPARE_SCENE. Costs one extra model call.",
    ),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Return the database image most similar to the uploaded one.

    Two comparisons run, not one:

    * the **image vectors** -- do these two pictures look alike, which is what
      this endpoint has always answered; and
    * the **scene answers** -- is this the same kind of site, at the same stage
      of work, with the same equipment and the same number of people, which is
      what the vision probe recorded at ingestion time.

    The image search still chooses the candidates. Scene evidence only re-ranks
    them, so a filter or threshold calibrated on image-to-image scores keeps
    its meaning; `score` remains the image similarity and `comparison.
    combined_score` is the blended figure the list is ordered by. `ranked_by`
    says which of the two did the ordering.

    `store_query` and `index_query` are the caller's call: by default the
    upload is saved (so its link resolves) but is *not* indexed, which keeps
    repeated searching from growing the corpus or matching itself.

    A copy of the upload already sitting in the corpus is returned like any
    other hit, scoring 1.0 -- that a submitted picture is already on file is
    the answer a check is asking for, not noise to hide.
    """
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Invalid file type: {file.content_type}")
    filter_dict = _parse_filter(filter_metadata)
    settings = get_settings()
    with_scene = settings.match_compare_scene if compare_scene is None else compare_scene

    try:
        image_bytes = await read_upload(file)
        validate_image(image_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    uploaded = await service.persist_query_image(
        image_bytes=image_bytes,
        mime_type=file.content_type,
        store_file=store_query,
        index_vector=index_query,
    )
    # Whatever indexing the upload already spent, plus the query embed below.
    usage = uploaded.usage + Usage(image_embed_tokens=IMAGE_EMBED_TOKENS)

    # The row this very request just wrote is not a finding, so when the query
    # was indexed it is excluded from its own results. Copies filed under other
    # ids are left in -- they are what the caller is looking for.
    hits = await service.find_similar(
        image_bytes=image_bytes,
        mime_type=file.content_type,
        top_k=alternatives + 1,
        filter_metadata=filter_dict,
        exclude_ids=[uploaded.image_id] if uploaded.indexed else None,
    )

    query_scene = uploaded.scene
    comparisons = {}
    ranked_by = "image"
    if with_scene:
        if query_scene is None:
            # Not indexed, so nothing has read this upload yet. One probe.
            query_scene, probe_usage = await service.analyse(image_bytes, file.content_type)
            usage = usage + probe_usage
        if query_scene is not None and hits:
            compared, compare_usage = await service.compare_to_scene(query_scene, hits)
            usage = usage + compare_usage
            hits = [item for item, _ in compared]
            comparisons = {item.image_id: comparison for item, comparison in compared}
            ranked_by = "combined"

    async def to_ref(hit) -> MatchedImageRef:
        stored = await service.file_exists(hit.image_id)
        comparison = comparisons.get(hit.image_id)
        return MatchedImageRef(
            image_id=hit.image_id,
            url=image_url_if_stored(request, hit.image_id, stored),
            score=hit.score,
            metadata=hit.metadata,
            scene=hit.scene,
            comparison=SceneComparison(**comparison.to_dict()) if comparison else None,
        )

    refs = [await to_ref(hit) for hit in hits]

    return MatchResponse(
        uploaded_image=UploadedImageRef(
            image_id=uploaded.image_id,
            url=image_url(request, uploaded.image_id) if uploaded.stored else None,
            stored=uploaded.stored,
            indexed=uploaded.indexed,
        ),
        match=refs[0] if refs else None,
        alternatives=refs[1:],
        query_scene=query_scene,
        ranked_by=ranked_by,
        usage=usage_report(usage, settings),
    )

"""The readable side of the index: what the vision model said, per image.

Every row here has a vector in the `scene` namespace with the same
`image_id`. The vector is what ranking runs on; these are the answers
themselves -- browsable, filterable and exportable as the CSV they are stored
in.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse

from app.models.schemas import SceneRecord, SceneRecordsResponse
from app.services.embedding_service import EmbeddingService, get_embedding_service

router = APIRouter()


@router.get("", response_model=SceneRecordsResponse, tags=["Scenes"])
async def list_scenes(
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    scene: Optional[str] = Query(None, description="Only rows with this scene label"),
    construction_state: Optional[str] = Query(None, description="Only rows at this stage of work"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """List the recorded scene answers.

    Filtering happens against `image_scenes` rather than the vectors: this is
    the "what is in my corpus" question, and it is a `WHERE` clause on readable
    columns rather than a scan of 6 KiB rows that have to be decoded first.

    Both filters and the window go into the SQL, so a page of fifty is a query
    for fifty rows. It used to read every row and slice in Python, which was
    free when this was a CSV held in memory and is a full table scan now.
    """
    rows = await service.scene_records(
        limit=limit, offset=offset, scene=scene, construction_state=construction_state
    )
    total = await service.scene_record_count(
        scene=scene, construction_state=construction_state
    )
    # No `url` on a listing. `image_scenes` does not hold the source link -- it is
    # keyed by image_id, and one image can have arrived from several links -- so
    # filling it in would be one query into `image_urls` per row. Ask
    # `GET /main/urls?image_id=` for the links, or open the single-record route
    # below, which pays for one lookup because it is one row.
    records = [SceneRecord(**row) for row in rows]
    return SceneRecordsResponse(
        records=records, total=total, totals=await service.scene_totals()
    )


@router.get("/export.csv", response_class=PlainTextResponse, tags=["Scenes"])
async def export_scenes(service: EmbeddingService = Depends(get_embedding_service)):
    """Download every row as CSV -- the file on disk, served verbatim."""
    body = await service.scene_csv()
    return PlainTextResponse(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="scenes.csv"'},
    )


@router.get("/{image_id}", response_model=SceneRecord, tags=["Scenes"])
async def get_scene(
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """One image's recorded answers, joined by image_id."""
    record = await service.scene_record(image_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No scene record for image_id '{image_id}'")
    # The link it was ingested from, out of `image_urls` -- this service keeps no
    # bytes, so that link is the only place the picture exists. The first row:
    # one image can have arrived from several links and any of them serves it.
    links = await service.urls_for_image(image_id)
    source = next((row.get("source_url") for row in links if row.get("source_url")), None)
    return SceneRecord(**{**record, "url": source})

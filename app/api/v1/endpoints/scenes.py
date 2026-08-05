"""The readable side of the index: what the vision model said, per image.

Every row here has a vector in the `scene` namespace with the same
`image_id`. The vector is what ranking runs on; these are the answers
themselves -- browsable, filterable and exportable as the CSV they are stored
in.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.api.v1.links import image_url
from app.models.schemas import SceneRecord, SceneRecordsResponse
from app.services.embedding_service import EmbeddingService, get_embedding_service

router = APIRouter()


@router.get("", response_model=SceneRecordsResponse, tags=["Scenes"])
async def list_scenes(
    request: Request,
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    scene: Optional[str] = Query(None, description="Only rows with this scene label"),
    construction_state: Optional[str] = Query(None, description="Only rows at this stage of work"),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """List the recorded scene answers.

    Filtering happens over the local rows rather than in Pinecone: this is the
    "what is in my corpus" question, and answering it from the CSV costs
    nothing and needs no query units.
    """
    rows = await service.scene_records()
    if scene:
        rows = [row for row in rows if (row.get("scene") or "").lower() == scene.lower()]
    if construction_state:
        rows = [
            row for row in rows
            if (row.get("construction_state") or "").lower() == construction_state.lower()
        ]

    total = len(rows)
    window = rows[offset : offset + limit]
    records = [
        SceneRecord(**{**row, "url": image_url(request, row["image_id"])}) for row in window
    ]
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
    request: Request,
    image_id: str,
    service: EmbeddingService = Depends(get_embedding_service),
):
    """One image's recorded answers, joined by image_id."""
    record = await service.scene_record(image_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No scene record for image_id '{image_id}'")
    return SceneRecord(**{**record, "url": image_url(request, image_id)})

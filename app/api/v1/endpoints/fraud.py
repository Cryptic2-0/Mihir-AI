"""API 3 -- staged fraud check for a submitted visit selfie."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from app.api.v1.links import image_url_if_stored
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.models.schemas import FraudCheckResponse, FraudFinding, NeighbourRef
from app.services.embedding_service import EmbeddingService, get_embedding_service
from app.services.fraud_service import FraudDetectionService, get_fraud_service

router = APIRouter()


@router.post("/check", response_model=FraudCheckResponse, status_code=status.HTTP_200_OK, tags=["3. Fraud detection"])
async def check_image(
    request: Request,
    file: UploadFile = File(..., description="The visit selfie being submitted"),
    post_user: str = Form(..., description="The field user submitting the visit"),
    latitude: float = Form(..., ge=-90, le=90, description="Latitude of the visit"),
    longitude: float = Form(..., ge=-180, le=180, description="Longitude of the visit"),
    dealer_id: Optional[str] = Form(None, description="Dealer the visit is logged against"),
    entry_timestamp: Optional[str] = Form(None, description="Visit timestamp, as recorded by the app"),
    store: bool = Form(True, description="Index the image after the check runs"),
    top_k: Optional[int] = Form(None, ge=1, le=50, description="Neighbours to retrieve per stage"),
    fraud: FraudDetectionService = Depends(get_fraud_service),
    service: EmbeddingService = Depends(get_embedding_service),
):
    """Run the four staged checks and store the image.

    Stages, in order:

    1. **Same user, same area** -- the picture this user already submitted at
       this spot. At or above the duplicate threshold the verdict is
       `duplicate`.
    2. **Same user, elsewhere** -- the same picture reused at another location.
    3. **Cross user, wider radius** -- another user submitting this picture nearby.
    4. **Whole database** -- any near-identical image, regardless of user or place.

    The stages report; they do not gate storage. Every submission is indexed
    with its coordinates unless `store=false`, so it becomes a comparison point
    for every later submission.
    """
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail=f"Invalid file type: {file.content_type}")

    try:
        image_bytes = await read_upload(file)
        validate_image(image_bytes)
    except UploadValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    report = await fraud.check(
        image_bytes=image_bytes,
        mime_type=file.content_type,
        post_user=post_user,
        latitude=latitude,
        longitude=longitude,
        top_k=top_k,
    )

    # Every submission is indexed, duplicates included -- the verdict records
    # what was found, and a re-used selfie is evidence worth keeping.
    indexed = False
    image_id = ""
    scene = None
    if store:
        result = await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=file.content_type,
            metadata={
                "post_user": post_user,
                "latitude": latitude,
                "longitude": longitude,
                "dealer_id": dealer_id,
                "entry_timestamp": entry_timestamp,
                "has_gps": True,
            },
        )
        image_id = result.image_id
        indexed = result.status == "success"
        scene = result.scene
        if not indexed:
            raise HTTPException(status_code=502, detail=f"Could not index the image: {result.message}")
    else:
        from app.core.image_store import content_id
        image_id = content_id(image_bytes)

    def to_ref(neighbour) -> NeighbourRef:
        return NeighbourRef(
            image_id=neighbour.image_id,
            url=image_url_if_stored(request, neighbour.image_id, True),
            score=neighbour.score,
            distance_m=neighbour.distance_m,
            post_user=neighbour.post_user,
            dealer_id=neighbour.dealer_id,
            entry_timestamp=neighbour.entry_timestamp,
        )

    return FraudCheckResponse(
        verdict=report.verdict.value,
        image_id=image_id,
        url=image_url_if_stored(request, image_id, indexed),
        stored=indexed,
        indexed=indexed,
        findings=[
            FraudFinding(
                code=finding.code.value,
                stage=finding.stage,
                message=finding.message,
                score=finding.score,
                neighbours=[to_ref(n) for n in finding.neighbours],
            )
            for finding in report.findings
        ],
        stages_run=report.stages_run,
        stage_details=report.stage_details,
        scene=scene,
    )

"""The intake step: fetch the photo, describe it, ask the door.

One job in, one `StepResult` out. A photo the corpus already holds is reused by
`ingest_image` without paying again, so a retry of this step is cheap. A failed
ingest carries what it had already spent; a 429 is `RateLimited`, which waits and
uses no attempt.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from app.core.image_fetch import ImageFetchError, fetch_image
from app.core.image_id import content_id
from app.core.intake_gate import STAGE_LOCAL
from app.core.pipeline_record import (
    STATE_HELD,
    STATE_QUEUED_FRAUD,
    STATE_REJECTED_LOCAL,
    get_pipeline_store,
)
from app.core.steps import RateLimited, StepFailure, StepResult
from app.core.uploads import UploadValidationError, validate_image

# How long a 429 waits. The error carries no Retry-After, so Gemini gives no time.
RATE_LIMIT_WAIT_S = 60.0


def _metadata(job: Dict[str, Any], image_bytes: bytes) -> Dict[str, Any]:
    meta = job.get("meta") or {}
    return {
        "source_url": job["source_url"],
        "dh_id": job.get("dh_id"),
        "dealer_id": job.get("dealer_id"),
        "post_user": job.get("post_user"),
        "visit_date": meta.get("visit_date"),
        "latitude": meta.get("latitude"),
        "longitude": meta.get("longitude"),
        "location": meta.get("location"),
        "source": meta.get("source") or "queue",
        "content_sha256": content_id(image_bytes, prefix="sha")[4:],
    }


async def run_intake(job: Dict[str, Any], *, settings=None, service=None) -> StepResult:
    link = job["source_url"]
    meta = job.get("meta") or {}
    expected = meta.get("expected_content_id")
    legacy_id = str(job.get("image_id") or "")
    if not expected and legacy_id.startswith("img-") and len(legacy_id) == 36:
        expected = legacy_id
    try:
        kept = None
        if meta.get("intake_id") and expected:
            from app.core.intake_photo import get_intake_photo_store
            from app.core.record_db import RecordDatabaseError

            try:
                kept = await asyncio.to_thread(
                    lambda: get_intake_photo_store().get(meta["intake_id"], original=True)
                )
            except RecordDatabaseError:
                # The checked hash still protects a fetch when the cache is unavailable.
                pass
        if kept and kept.get("served") == "original":
            image_bytes, mime_type = kept["content"], kept["content_type"]
        else:
            image_bytes, mime_type = await fetch_image(link)
        validate_image(image_bytes)
    except (ImageFetchError, UploadValidationError) as exc:
        raise StepFailure(f"photo could not be downloaded: {exc}") from exc

    if service is None:
        from app.services.embedding_service import EmbeddingService

        service = EmbeddingService()

    if expected and content_id(image_bytes) != expected:
        raise StepFailure("The source photo changed after intake; submit the new photo again.")
    # Legacy jobs without a checked hash must ask the gate again.
    door_answered = bool(meta.get("door_answered") and expected)
    metadata = _metadata(job, image_bytes)
    result = await service.ingest_image(
        image_bytes=image_bytes,
        mime_type=mime_type,
        image_id=job.get("image_id") or None,
        metadata=metadata,
        # An answered door is not asked again; otherwise INTAKE_GATE_INGEST decides,
        # as it did for the watcher. Never True: that would bypass the setting.
        with_intake=False if door_answered else None,
    )
    result.source_url = link
    # Whatever the outcome, the link is logged so it resolves to its image and no
    # feeder or fill treats it as new. A failed download writes nothing (above).
    await service.record_url(link, result, size_bytes=len(image_bytes),
                             mime_type=mime_type, metadata=metadata)
    cost = float(getattr(result.usage, "cost_usd", 0.0) or 0.0) if result.usage else 0.0

    if result.status == "refused":
        local = bool(result.intake and result.intake.stage == STAGE_LOCAL)
        state = STATE_REJECTED_LOCAL if local else STATE_HELD
        return StepResult(None, state, image_id=result.image_id, cost_usd=cost,
                          note=result.message or "")
    if result.status == "success":
        # Off the event loop: a record-database wait must not stall every worker.
        await asyncio.to_thread(
            lambda: get_pipeline_store().mark(
                result.image_id, STATE_QUEUED_FRAUD, source_url=link,
                dealer_id=job.get("dealer_id"), dh_id=job.get("dh_id"),
                post_user=job.get("post_user"),
            )
        )
        return StepResult("verdict", STATE_QUEUED_FRAUD, image_id=result.image_id, cost_usd=cost)
    # The calls made before the failure (the probe, the door, the upright check)
    # were billed, so the failure carries what they cost: the daily cap reads it.
    message = result.message or f"ingest answered {result.status}"
    error = (RateLimited(message, wait_s=RATE_LIMIT_WAIT_S) if result.rate_limited
             else StepFailure(message))
    error.cost_usd = cost
    raise error

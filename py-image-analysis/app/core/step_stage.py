"""The stage step: write one photo's per-floor reading, and finish.

The reading is arithmetic over answers already bought, so this step spends
nothing and calls no model:

    a reading was written        -> `staged`
    the gate refuses the photo   -> `cleared`, no reading, done (never retried)
    a database could not be read -> StepFailure (retried)
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from starlette.concurrency import run_in_threadpool

from app.core.floor_stage_source import refresh_for_image
from app.core.pipeline_record import STATE_CLEARED, STATE_STAGED, get_pipeline_store
from app.core.record_db import RecordDatabaseError
from app.core.stage_db import StageDatabaseError
from app.core.steps import StepFailure, StepResult
from app.core.visit_db import VisitDatabaseError

logger = logging.getLogger(__name__)

__all__ = ["run_stage"]

# `refresh_for_image` swallows a failed write and reports it in `message`.
_WRITE_FAILED = "could not be written"


async def run_stage(job: Dict[str, Any], *, settings=None) -> StepResult:
    """Write the floor reading of one cleared photo. See the module docstring."""
    image_id = str(job.get("image_id") or "").strip()
    try:
        out = await run_in_threadpool(refresh_for_image, image_id)
    except (RecordDatabaseError, StageDatabaseError, VisitDatabaseError) as exc:
        raise StepFailure(f"stage reading: {exc}") from exc

    message = " ".join(str(out.get("message") or "").split())
    if out.get("written"):
        get_pipeline_store().mark(image_id, STATE_STAGED)
        return StepResult(None, STATE_STAGED, image_id=image_id)
    if _WRITE_FAILED in message:
        raise StepFailure(message)
    return StepResult(None, STATE_CLEARED, image_id=image_id,
                      note=message or "no stage reading was written")

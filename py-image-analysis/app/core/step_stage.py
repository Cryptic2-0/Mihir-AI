"""The stage step: write one photo's per-floor reading, and finish.

The reading is arithmetic over answers already bought, so this step spends
nothing and calls no model:

    a reading was written        -> `staged`
    the gate refuses the photo   -> `cleared`, no reading, done (never retried)
    a database could not be read -> StepFailure (retried)
"""
from __future__ import annotations

import logging
from typing import Optional, Any, Dict

from starlette.concurrency import run_in_threadpool

from app.core.floor_stage_source import refresh_for_image
from app.core.pipeline_record import STATE_CLEARED, STATE_STAGED, get_pipeline_store
from app.core.record_db import RecordDatabaseError
from app.core.stage_db import StageDatabaseError
from app.core.steps import StepFailure, StepResult
from app.core.visit_db import VisitDatabaseError

logger = logging.getLogger(__name__)

__all__ = ["run_stage"]


def _visit_of(job) -> Optional[int]:
    """The visit a stage job reads for: a ruling's job names it in
    `review_subject`, any other carries its own `dh_id`. None when neither says."""
    for subject in ((job.get("meta") or {}).get("review_subject"), job.get("subject")):
        text = str(subject or "")
        if text.startswith("dh:") and text[3:].isdigit():
            return int(text[3:])
    dh_id = job.get("dh_id")
    return int(dh_id) if str(dh_id or "").isdigit() else None


async def run_stage(job: Dict[str, Any], *, settings=None) -> StepResult:
    """Write the floor reading of one cleared photo. See the module docstring."""
    image_id = str(job.get("image_id") or "").strip()
    try:
        scope = (job.get("meta") or {}).get("review_subject", job.get("subject") or "")
        out = await run_in_threadpool(refresh_for_image, image_id, subject=scope)
    except (RecordDatabaseError, StageDatabaseError, VisitDatabaseError) as exc:
        raise StepFailure(f"stage reading: {exc}") from exc

    message = " ".join(str(out.get("message") or "").split())
    if out.get("read_failed") or out.get("write_failed"):
        raise StepFailure(message or "the stage reading could not be read or written")
    if out.get("written"):
        visit = _visit_of(job)
        await run_in_threadpool(lambda: get_pipeline_store().mark(
            image_id, STATE_STAGED, **({"dh_id": visit} if visit is not None else {})))
        return StepResult(None, STATE_STAGED, image_id=image_id)
    return StepResult(None, STATE_CLEARED, image_id=image_id,
                      note=message or "no stage reading was written")

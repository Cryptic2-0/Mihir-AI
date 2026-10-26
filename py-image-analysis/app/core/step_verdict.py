"""The verdict step: the one fraud check, and where the photo goes next.

One job in, one `StepResult` out. The check is `ingest_worker.check_fraud` -- the
circle with its own embed allowance, the candidates, the copy checks, the
building check and the judge -- so this file only decides what its answer means
for the queue:

    a store could not be read           -> StepFailure (retried)
    the judge call failed               -> StepFailure, or RateLimited on a 429
    candidates, but no pair row saved   -> StepFailure (retried)
    head office ruled on THIS filing    -> the ruling stands; an approval goes on
                                           to the stage step
    flagged, or challenged by a person  -> a head office review, `in_review`; a
                                           review that could not be written is
                                           retried, unless the queue is off
    otherwise                           -> `cleared`, and on to the stage step

Every routed outcome first writes the filing's verdict to `submission_verdicts`,
zero candidates included, and a failed write is retried: it is what the stage
gate reads (app/core/floor_stage_source.py), so a verdict that is not kept is a
photo that can never be read.

**A ruling belongs to one filing.** Reviews are keyed on the photograph AND the
job's `subject` (the visit), so an approval given to one visit does not clear
another visit that reused the same bytes; that visit gets its own review.

A job with no position (a challenge release, a direct upload) has its visit row's
fix looked up by link, so the circle can still be drawn.

Re-running is safe: the review is keyed on the filing and opens once, the verdict
row is replaced, and the comparison rows are replaced, not duplicated.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from app.config import get_settings
from app.core.ingest_worker import (
    _decided_review,
    _fix_for,
    _open_review,
    _reviews_kept,
    check_fraud,
)
from app.core.pipeline_record import (
    STATE_CLEARED,
    STATE_CLOSED,
    STATE_IN_REVIEW,
    get_pipeline_store,
)
from app.core.record_db import record_db_enabled
from app.core.review_record import REASON_CHALLENGE, REASON_FRAUD
from app.core.submission_verdict import SubmissionVerdictStore
from app.core.steps import RateLimited, StepFailure, StepResult

logger = logging.getLogger(__name__)

__all__ = ["run_verdict"]

# `meta.released_by` on a photo a person challenged through the front door.
RELEASED_BY_CHALLENGE = "challenge"

# The note on a photo the cost ceiling kept from being judged.
CEILING_NOTE = "the per-upload cost ceiling refused the judge"


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _coordinate(value: Any) -> Optional[float]:
    """A latitude or longitude off the job, or None when it carries none."""
    if value is None or _text(value) == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _allowance(job: Dict[str, Any], settings) -> int:
    """The circle's embed allowance: the setting on a first run, none on a re-run.

    A job carrying a last error has run before and bought its neighbours then, so
    a retry judges against what the corpus now holds instead of buying more. Keyed
    on the error and not on attempts, which stay 0 through a run of 429s.
    """
    if _text(job.get("last_error")):
        return 0
    return int(getattr(settings, "auto_watcher_max_embeds", 0) or 0)


def _failure(error: StepFailure, cost_usd: float) -> StepFailure:
    """`error`, carrying what the failed run had already spent."""
    error.cost_usd = cost_usd
    return error


async def run_verdict(job: Dict[str, Any], *, settings=None) -> StepResult:
    """Judge one described photo and route it. See the module docstring."""
    settings = settings or get_settings()
    meta = job.get("meta") or {}
    image_id = _text(job.get("image_id"))
    if not image_id:
        raise StepFailure("the verdict job names no photo")

    link = _text(job.get("source_url"))
    latitude, longitude = _coordinate(meta.get("latitude")), _coordinate(meta.get("longitude"))
    if latitude is None or longitude is None:
        # No position on the job: the visit row's own fix, read off a thread (a
        # cached scan of the CRM). No row, no circle, and the check says so.
        latitude, longitude = await _fix_for(link)

    found = await check_fraud(
        image_id,
        source_url=link,
        dealer_id=_text(job.get("dealer_id")),
        post_user=_text(job.get("post_user")),
        visit_date=_text(meta.get("visit_date")),
        dh_id=job.get("dh_id") or meta.get("dh_id"),
        latitude=latitude,
        longitude=longitude,
        embed_allowance=_allowance(job, settings),
        note=f"verdict step, job {job.get('job_id')}",
        settings=settings,
    )

    if found.read_errors:
        raise _failure(StepFailure(found.message), found.cost_usd)
    if found.judge_failed:
        if found.rate_limited_s:
            raise _failure(RateLimited(found.message, wait_s=found.rate_limited_s),
                           found.cost_usd)
        raise _failure(StepFailure(found.message), found.cost_usd)
    if found.candidates and not found.saved and link and record_db_enabled(settings):
        # No comparison row means the stage gate never passes the photo, so the
        # check is not finished: retried, not cleared with nothing kept.
        raise _failure(StepFailure(
            f"{found.candidates} candidate(s) were compared but no comparison row could "
            f"be saved. {found.message}".strip()), found.cost_usd)

    decided = await asyncio.to_thread(_decided_review, image_id, settings,
                                      subject=_text(job.get("subject")))
    if decided is not None:
        # Head office ruled before this verdict ran (a challenge decided quickly).
        # The ruling stands: nothing is reopened and the row is not moved. An
        # approval has already queued the stage job.
        approved = bool(decided.get("decision"))
        ruled = "approved" if approved else "upheld"
        await _save_verdict(job, found, STATE_CLEARED if approved else STATE_CLOSED)
        return StepResult("stage" if approved else None, STATE_CLEARED if approved else STATE_CLOSED,
                          image_id=image_id, cost_usd=found.cost_usd,
                          note=f"Head office had already {ruled} this photo, so the ruling "
                               f"stands. {found.message}".strip())

    challenged = _text(meta.get("released_by")).lower() == RELEASED_BY_CHALLENGE
    refused = bool(found.ceiling_refused) and not found.flagged
    if not (found.flagged or challenged or refused):
        await _save_verdict(job, found, STATE_CLEARED)
        await asyncio.to_thread(_mark, image_id, STATE_CLEARED, job, challenged, settings)
        return StepResult("stage", STATE_CLEARED, image_id=image_id,
                          cost_usd=found.cost_usd, note=found.message)

    # A challenge is a person overruling the door, so it is reviewed by somebody
    # else even when the verdict is clean. Both grounds go on one row.
    grounds = [REASON_CHALLENGE] if challenged else []
    if found.flagged or refused:
        grounds.append(REASON_FRAUD)
    note = found.message
    if refused:
        # Unjudged: head office looks, the photo is never cleared unseen.
        note = f"{CEILING_NOTE}. {note}".strip()
    opened = await asyncio.to_thread(
        lambda: _open_review(image_id, grounds, found, _text(meta.get("intake_id")),
                             settings=settings, subject=_text(job.get("subject")),
                             source_url=link, dealer_id=_text(job.get("dealer_id")),
                             dh_id=job.get("dh_id"), visit_date=_text(meta.get("visit_date"))))
    if not opened:
        if not _reviews_kept(settings):
            # REVIEW_QUEUE_ENABLED off, or no record database: nothing is reviewed,
            # by choice. Held at `in_review`, never retried -- a retry pays the judge
            # again and still has nowhere to write.
            note = (f"{note} The head office queue is switched off, so this photo is "
                    f"held with nothing queued for a reviewer.")
        else:
            raise _failure(StepFailure(
                "The head office review could not be saved; retrying the verdict transition."
            ), found.cost_usd)
    await _save_verdict(job, found, STATE_IN_REVIEW)
    await asyncio.to_thread(_mark, image_id, STATE_IN_REVIEW, job, challenged, settings)
    return StepResult(None, STATE_IN_REVIEW, image_id=image_id,
                      cost_usd=found.cost_usd, note=note)


async def _save_verdict(job, found, state):
    """A successful check is durable even when there was no comparison pair."""
    meta = job.get("meta") or {}
    try:
        await asyncio.to_thread(SubmissionVerdictStore().put, {
            "image_id": _text(job.get("image_id")), "subject": _text(job.get("subject")),
            "state": state, "fraud": found.fraud, "verdict": found.verdict,
            "comparison_id": found.named_comparison_id,
            "source_url": _text(job.get("source_url")), "dealer_id": _text(job.get("dealer_id")),
            "dh_id": job.get("dh_id"), "visit_date": _text(meta.get("visit_date")),
        })
    except Exception as exc:
        raise _failure(StepFailure(f"The submission verdict could not be saved: {exc}"),
                       found.cost_usd) from exc


def _mark(image_id: str, state: str, job: Dict[str, Any], challenged: bool, settings) -> None:
    """Move the photo's pipeline row, with where it came from. Never fatal.

    The provenance goes on every mark, so a photo whose row no earlier step
    created still says which visit it belongs to. `released` only when the photo
    was challenged through: for that column NULL means "never objected".
    """
    if not bool(getattr(settings, "pipeline_state_enabled", True)):
        return
    if not record_db_enabled(settings):
        return
    meta = job.get("meta") or {}
    fields: Dict[str, Any] = {
        "last_error": "",
        "source_url": _text(job.get("source_url")),
        "dealer_id": _text(job.get("dealer_id")),
        "post_user": _text(job.get("post_user")),
        "visit_date": _text(meta.get("visit_date")),
    }
    if job.get("dh_id") not in (None, ""):
        fields["dh_id"] = job.get("dh_id")
    if challenged:
        fields["released"] = 1
    try:
        get_pipeline_store().mark(image_id, state, **fields)
    except Exception as exc:  # noqa: BLE001 -- `mark` swallows its own; this is the net
        logger.warning("Could not move %s to %s: %s", image_id, state, exc)

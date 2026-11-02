"""What became of one CRM visit's photograph, for the app that filed it.

The Retail CRM app files an IHB OWNER visit through the CRM and keeps the
`dh_id` it got back. It never sends the photograph here: `createFollowUp_v4`
puts it on the `dealerhistory` row, the feeder queues the visit for intake, and
the app asks by `dh_id` what became of it. Since 2026-10-30 the app also says when
the photograph is saved (`POST /intake/visit/{dh_id}`), which queues the visit and
runs its check at once, then answers from these same records.

Two records answer that, in this order:

* the visit's newest intake job (`pipeline_jobs`), which says whether the
  photograph is still waiting, being checked, or failed for good. The jobs a
  challenge put on the queues carry the visit's `dh_id` too and are left out:
  they are a released photograph's run, not the visit's own check;
* the check itself (`image_intake`), found by the job's `image_id` first. A
  photograph whose bytes were checked before, under another visit, is answered
  from that row -- a reused verdict writes no second one -- so a lookup by
  `dh_id` alone would read it as never checked.

With no job (the feeder was off, or the photograph was checked some other way)
the newest check carrying this `dh_id` answers. A finished job with no check row
at all falls back on what the step reported: `held` and `rejected_local` are
refusals, anything else got through.

**A visit can change photograph.** The CRM keeps one row per account a day: a
second filing updates it, keeps the `dh_id` and `createFollowUp_v4` puts the new
photograph on it. Given the row's link now (`current_link`), an answer about a
finished job or a check of another link is not given: the new photograph has
not been queued yet, so the answer is `not_seen` until the feeder's look-back
queues it.
"""
from typing import Any, Dict, List, Optional

from app.core.job_store import STATE_FAILED, STATE_RUNNING, STATE_WAITING
from app.core.pipeline_record import STATE_HELD, STATE_REJECTED_LOCAL

__all__ = ["ACCEPTED", "CHECKING", "FAILED", "NOT_SEEN", "REFUSED", "visit_status"]

STEP = "intake"

NOT_SEEN = "not_seen"
CHECKING = "checking"
ACCEPTED = "accepted"
REFUSED = "refused"
FAILED = "failed"

MESSAGES = {
    NOT_SEEN: "This visit's photo has not reached the check yet.",
    CHECKING: "The photo is waiting to be checked.",
    ACCEPTED: "The photo was accepted.",
    REFUSED: "The photo was not accepted.",
    FAILED: "The photo could not be checked.",
}


def _answer(state: str, row: Optional[Dict[str, Any]] = None,
            ahead: Optional[int] = None) -> Dict[str, Any]:
    return {"state": state, "ahead": ahead, "row": row, "message": MESSAGES[state]}


def _newest(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return rows[0] if rows else None


def visit_status(dh_id: int, jobs, intakes, current_link: Optional[str] = None) -> Dict[str, Any]:
    """`state`, `ahead` (while checking), the check `row` and a `message`.

    `current_link` is the visit's photo link in the CRM now, or None when it
    could not be read (then nothing is compared).
    """
    def another_photo(link: Any) -> bool:
        return bool(current_link) and str(link or "").strip() != str(current_link).strip()

    job = jobs.latest_for_dh(STEP, dh_id)
    if job is not None:
        if job["state"] == STATE_WAITING:
            return _answer(CHECKING, ahead=jobs.ahead(STEP, job["job_id"]))
        if job["state"] == STATE_RUNNING:
            return _answer(CHECKING, ahead=0)
        if another_photo(job.get("source_url")):
            return _answer(NOT_SEEN)
        if job["state"] == STATE_FAILED:
            return _answer(FAILED)

    row = None
    if job is not None and job.get("image_id"):
        row = _newest(intakes.all(limit=1, image_id=job["image_id"]))
    if row is None:
        row = _newest(intakes.all(limit=1, dh_id=dh_id))
        if row is not None and job is None and another_photo(row.get("source_url")):
            return _answer(NOT_SEEN)
        if row is not None and job is not None:
            # A refiled visit keeps its dh_id: the newest check of the visit may be of
            # the photograph the job replaced, and must not speak for the new one.
            row_link, job_link = str(row.get("source_url") or "").strip(), str(job.get("source_url") or "").strip()
            if row_link and job_link and row_link != job_link:
                row = None
    if row is not None:
        verdict = str(row.get("verdict") or "").lower()
        if verdict == "accept":
            return _answer(ACCEPTED, row)
        if verdict == "reupload":
            return _answer(REFUSED, row)
        if job is None:
            # A check that could not run, and nothing queued since.
            return _answer(FAILED, row)

    if job is not None:
        outcome = str(job.get("outcome") or "")
        return _answer(REFUSED if outcome in (STATE_HELD, STATE_REJECTED_LOCAL) else ACCEPTED, row)
    return _answer(NOT_SEEN)

"""Reupload attempts, what is left and until when, for one visit.

A reupload is the app refiling the same visit (same `dh_id`) with a new photo, so
the attempts are the visit's distinct photo links across the intake jobs and the
intake checks. The first photo is not a reupload. The clock starts at the visit's
FIRST refusal, so a retake cannot extend the window.

Advisory only: the CRM filing belongs to the Node retail app and is not changed
here, so this reports `allowed` and the app decides whether to offer the retake.
Nothing is written.
"""
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from app.core.visit_check import REFUSED, STEP

__all__ = ["reupload_state"]

FORMAT = "%Y-%m-%d %H:%M:%S"


def _when(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.strptime(str(value or "")[:19], FORMAT)
    except ValueError:
        return None


def reupload_state(dh_id: int, state: str, jobs, intakes, settings,
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """`is_reupload`, `used`, `max`, `remaining`, `deadline` and `allowed` for a visit.

    `state` is the visit's current state from `visit_status`.
    """
    limit = max(0, int(getattr(settings, "reupload_max_attempts", 3)))
    window = timedelta(minutes=max(0, int(getattr(settings, "reupload_window_minutes", 60))))
    rows = intakes.all(limit=200, dh_id=dh_id)

    links = list(jobs.photo_links_for_dh(STEP, dh_id))
    for row in rows:
        link = str(row.get("source_url") or "").strip()
        if link and link not in links:
            links.append(link)
    used = max(0, len(links) - 1)

    refusals = [t for t in (_when(row.get("checked_at")) for row in rows
                            if str(row.get("verdict") or "").lower() == "reupload") if t]
    deadline = (min(refusals) + window) if refusals else None
    remaining = max(0, limit - used)
    allowed = (state == REFUSED and remaining > 0 and deadline is not None
               and (now or datetime.now()) < deadline)
    return {
        "is_reupload": used > 0,
        "used": used,
        "max": limit,
        "remaining": remaining,
        "deadline": deadline.strftime(FORMAT) if deadline else None,
        "allowed": allowed,
    }

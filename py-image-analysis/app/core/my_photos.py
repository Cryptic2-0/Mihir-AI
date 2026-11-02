"""A field executive's submitted photographs, with what became of each.

Behind `GET /api/v1/intake/mine`, for the Retail CRM app's Photo checks screen.

A photograph still being checked has no row in `image_intake` -- that table is
written when the check finishes -- so the list cannot be read from it alone. The
intake job (`pipeline_jobs`) exists from the moment the visit is queued and
carries `post_user`, so the visits come from both: the user's jobs and the user's
checks. Each is then answered by `visit_status`, the same read
`GET /intake/visit/{dh_id}` makes, so a photograph has one status vocabulary on
every screen and a refiled visit is one item, not two.
"""
from typing import Any, Dict, List, Optional

from app.core.intake_model import REUPLOAD_RULES
from app.core.intake_photo import get_intake_photo_store
from app.core.visit_check import NOT_SEEN, REFUSED, STEP, visit_status

__all__ = ["list_for_user"]


def _item(dh_id: int, answer: Dict[str, Any], job: Optional[Dict[str, Any]], with_photo: set,
          worded: Dict[str, str]) -> Dict[str, Any]:
    row = answer["row"]
    intake_id = row["intake_id"] if row else None
    link = (row or {}).get("source_url") or (job or {}).get("source_url") or ""
    if intake_id and intake_id in with_photo:
        photo_url: Optional[str] = f"/api/v1/intake/{intake_id}/photo"
    else:
        photo_url = link or None
    refused = answer["state"] == REFUSED and row is not None
    return {
        "dh_id": dh_id,
        "state": answer["state"],
        "ahead": answer["ahead"],
        "submitted_at": (job or {}).get("queued_at") or (row or {}).get("checked_at"),
        "photo_url": photo_url,
        "reasons": [{"rule": name, "message": worded.get(name, "")}
                    for name in (row.get("reasons") or [])] if refused else [],
        "intake_id": intake_id,
        "challenged": None,
    }


def list_for_user(post_user: str, since: str, limit: int, jobs, intakes,
                  photos=None) -> List[Dict[str, Any]]:
    """The user's photographs since `since`, newest first, one item per visit.

    `challenged` is left for the route to fill from the challenge store, which
    this module has no reason to know about.
    """
    user = str(post_user or "").strip()
    if not user:
        return []
    ids = list(jobs.dh_ids_for_user(STEP, user, since, limit))
    seen = set(ids)
    for row in intakes.all(limit=limit, since=since, post_user=user):
        if row.get("dh_id") and row["dh_id"] not in seen:
            seen.add(row["dh_id"])
            ids.append(row["dh_id"])

    answers = [(dh_id, visit_status(dh_id, jobs, intakes)) for dh_id in ids[:limit]]
    answers = [(dh_id, answer) for dh_id, answer in answers if answer["state"] != NOT_SEEN]
    intake_ids = [a["row"]["intake_id"] for _, a in answers if a["row"]]
    with_photo = (photos or get_intake_photo_store()).have(intake_ids)
    worded = {rule.name: rule.message for rule in REUPLOAD_RULES}
    return [_item(dh_id, answer, jobs.latest_for_dh(STEP, dh_id), with_photo, worded)
            for dh_id, answer in answers]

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

from app.config import get_settings
from app.core.intake_model import REUPLOAD_RULES
from app.core.intake_photo import get_intake_photo_store
from app.core.reupload import reupload_state
from app.core.visit_check import NOT_SEEN, REFUSED, STEP, visit_status

__all__ = ["list_for_user"]


def _item(dh_id: int, answer: Dict[str, Any], job: Optional[Dict[str, Any]], with_photo: set,
          worded: Dict[str, str]) -> Dict[str, Any]:
    row = answer["row"]
    intake_id = row["intake_id"] if row else None
    # The job's link first: a check reused from another visit carries that visit's.
    link = (job or {}).get("source_url") or (row or {}).get("source_url") or ""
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
                  photos=None, settings=None) -> List[Dict[str, Any]]:
    """The user's photographs since `since`, newest first, one item per visit.

    `challenged` is left for the route to fill from the challenge store, which
    this module has no reason to know about.
    """
    user = str(post_user or "").strip()
    if not user:
        return []
    # When each visit last moved, from either record, so the page is newest first
    # and `limit` cuts the oldest rather than whichever source was read second.
    # Checks are read three times over: repeat checks of one visit and checks with
    # no visit use up rows without adding a visit.
    when: Dict[int, str] = dict(jobs.dh_ids_for_user(STEP, user, since, limit))
    for row in intakes.all(limit=limit * 3, since=since, post_user=user):
        if row.get("dh_id"):
            when[row["dh_id"]] = max(when.get(row["dh_id"], ""), str(row.get("checked_at") or ""))

    answers = []
    # `dh_id` breaks a tie: the CRM numbers visits in the order they were filed.
    for dh_id in sorted(when, key=lambda one: (when[one], one), reverse=True):
        answer = visit_status(dh_id, jobs, intakes)
        if answer["state"] != NOT_SEEN:
            answers.append((dh_id, answer))
        if len(answers) >= limit:
            break
    intake_ids = [a["row"]["intake_id"] for _, a in answers if a["row"]]
    with_photo = (photos or get_intake_photo_store()).have(intake_ids)
    worded = {rule.name: rule.message for rule in REUPLOAD_RULES}
    settings = settings or get_settings()
    items = [_item(dh_id, answer, jobs.latest_for_dh(STEP, dh_id), with_photo, worded)
             for dh_id, answer in answers]
    for item in items:
        item["reupload"] = reupload_state(item["dh_id"], item["state"], jobs, intakes, settings)
    return items

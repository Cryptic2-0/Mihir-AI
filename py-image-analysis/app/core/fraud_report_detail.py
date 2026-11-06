"""The fraud report's case details, in the words the business reads.

`app/core/fraud_employees.py` decides WHICH rulings count. This module shapes what
each confirmed fraud says: a headline that claims no more than the data supports,
what ties the two photographs together, what the CRM's own reviewer did with the
photo, and how much of each detail is actually on file. See
`docs/superpowers/specs/2026-11-06-fraud-report-details-design.md`.

Pure: nothing here opens a database. The route reads the rows and hands them in.
"""
import re
from typing import Any, Dict, List, Optional

from app.core.near_copy import hamming

__all__ = [
    "build_detail",
    "differences_text",
    "EDITED_COPY_BITS",
    "FILE_EDITED",
    "FILE_IDENTICAL",
    "FILE_NEW",
    "crm_review",
    "file_check",
    "headline",
    "note_is_default",
    "plain_reason",
    "remarks_text",
    "time_filed",
    "WRONG_PLACE",
]

FILE_IDENTICAL = "identical_file"
FILE_EDITED = "edited_copy"
FILE_NEW = "new_photograph"

# Perceptual hashes this many bits apart or fewer are one picture, edited. Measured
# on this corpus: edits sit at 10 or under, unrelated photographs at 15 or more.
EDITED_COPY_BITS = 10

# `dealerhistory.selfie_status`: 1 approved, 2 rejected, 0 pending -- the CRM's own
# reviewer, a person. An approval is shown even when head office ruled fraud.
_CRM_WORDS = {
    2: "Rejected in the CRM",
    1: "Approved in the CRM",
    0: "Not yet reviewed in the CRM",
}

_TAG = re.compile(r"<[^>]*>")

# The judge's own sentences are written for the console: "Candidate 2 ... similarity
# of 0.9768", "503 points line up", "Gemini set it beside ...". None of that belongs
# on a page the business reads, so a sentence is kept only when it carries none of it.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
_CONSOLE_WORDS = ("candidate", "gemini", "model", "overruled", "similarity", "points line up")
_SCORE = re.compile(r"\d\.\d|%")
_CODE_TOKEN = re.compile(r"\b\w+_\w+\b")

WRONG_PLACE = "wrong_place"

# What the check concluded, in one fixed plain sentence, when no stored sentence is plain.
_KIND_SENTENCE = {
    "reused_photograph": "This photograph matches one filed before.",
    WRONG_PLACE: "The photograph shows a different place from the IHB it was filed for.",
}

# `pair_reason` is the judge's reason for its answer, whichever way it went: for a pair it
# cleared it says why the pair is NOT fraud. Only these two answers make it a reason to flag.
_FLAGGING_ANSWERS = ("fraud", "suspected")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _items(value: Any) -> List[str]:
    """A stored cell as its non-empty items: a list-kind column arrives as a list, a prose one as a string."""
    if isinstance(value, (list, tuple)):
        return [one for one in (_text(item) for item in value) if one]
    return [one for one in (_text(value),) if one]


def file_check(
    left_sha: str, right_sha: str, left_phash: Optional[int], right_phash: Optional[int]
) -> Optional[str]:
    """Whether the two photographs are one file, one picture edited, or two photographs.

    Equal content hashes are the only proof of an identical file. Without two
    prints, two different files cannot be told apart as edited or new: None.
    """
    left, right = _text(left_sha), _text(right_sha)
    if left and left == right:
        return FILE_IDENTICAL
    if left_phash is None or right_phash is None:
        return None
    return FILE_EDITED if hamming(int(left_phash), int(right_phash)) <= EDITED_COPY_BITS else FILE_NEW


def headline(same_ihb: Optional[bool], file_kind: Optional[str], fraud_kind: Optional[str] = None) -> str:
    """One sentence for the top of a case. "The same photograph" only for one file.

    A `wrong_place` finding against the IHB's OWN photographs (the stored pair is on the same
    IHB, or on none we can tell) is the opposite claim: the photograph is unlike them, so it
    never says "the same place". A `wrong_place` whose pair is on ANOTHER IHB is the
    `shared_between_accounts` rule ("the same view filed on another account") and keeps the
    ordinary headline, which is what its reason says.
    """
    if _text(fraud_kind) == WRONG_PLACE and same_ihb is not False:
        return "The photo does not match this IHB's earlier photos"
    if file_kind == FILE_IDENTICAL:
        return "The same photograph was filed twice"
    if same_ihb is False:
        return "A photo of the same place was filed for two different IHBs"
    if same_ihb is True:
        return "A photo of the same place was filed again for the same IHB"
    return "A photo of the same place was filed twice"


def crm_review(
    status: Any, by: Optional[str], on: Optional[str], remark: Optional[str]
) -> Optional[Dict[str, Any]]:
    """What the CRM's reviewer did with the photograph, or None when it says nothing."""
    try:
        code = int(status)
    except (TypeError, ValueError):
        return None
    words = _CRM_WORDS.get(code)
    if words is None:
        return None
    return {"status": code, "words": words, "by": by, "on": on, "remark": remark}


def time_filed(entry_timestamp: Any, visit_date: Any) -> Optional[str]:
    """`HH:MM` the visit was filed, only when the timestamp is on the visit's own day.

    The stage CRM rewrote `entry_timestamp` on 2026-10-13 for rows going back to
    2023, so a timestamp from another day is not when it was filed.
    """
    stamp, day = _text(entry_timestamp), _text(visit_date)[:10]
    if len(stamp) < 16 or not day or stamp[:10] != day:
        return None
    return stamp[11:16]


def remarks_text(raw: Any, limit: int = 300) -> Optional[str]:
    """What the employee typed into the visit form, without the form's HTML."""
    text = _TAG.sub(" ", _text(raw)).replace("&nbsp;", " ")
    return " ".join(text.split())[:limit] or None


def _is_plain(sentence: str) -> bool:
    low = sentence.lower()
    return (
        0 < len(sentence) <= 200
        and not sentence.endswith(("…", "..."))
        and not any(word in low for word in _CONSOLE_WORDS)
        and not _SCORE.search(sentence)
        and not _CODE_TOKEN.search(sentence)
    )


def plain_reason(row: Dict[str, Any]) -> Optional[str]:
    """Why the pair was flagged, in a sentence the business can read.

    The first sentence of each item of `fraud_reasons` (a list as stored, or a string),
    in order, then of `pair_reason`, that carries no console wording or score; else the
    fixed sentence for the check's `fraud_kind`; else None. `pair_reason` counts only
    when the judge's answer was `fraud` or `suspected`: on a pair it cleared it is the
    reason it is NOT fraud. `summary` is not a source: its first sentence is the scene
    reading, not a reason.
    """
    sources = [row.get("fraud_reasons")]
    if _text(row.get("fraud")).lower() in _FLAGGING_ANSWERS:
        sources.append(row.get("pair_reason"))
    for source in sources:
        for item in _items(source):
            first = _SENTENCE_BREAK.split(item, maxsplit=1)[0].strip()
            if _is_plain(first):
                return first
    return _KIND_SENTENCE.get(_text(row.get("fraud_kind")))


def note_is_default(note: Any) -> bool:
    """Head office's note says nothing when it is blank or the word the button writes."""
    return _text(note).lower() in ("", "fraud")


def differences_text(raw: Any) -> Optional[str]:
    """`people_activity; lighting_condition`, or the list `["people_activity", "lighting_condition"]`
    the store hands back, as "People activity, lighting condition"."""
    if isinstance(raw, (list, tuple)):
        pieces = _items(raw)
    else:
        pieces = re.split(r"[;,]", _text(raw))
    parts = [one.strip().replace("_", " ") for one in pieces if one.strip()]
    joined = ", ".join(parts)
    return joined[:1].upper() + joined[1:] if joined else None


def _day(value: Any) -> Optional[str]:
    return _text(value)[:10] or None


def _number(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


# What counts as "on file" for each popup row, over one employee's cases.
_PRESENT = {
    "strength": lambda c: c["similarity_pct"] is not None,
    "days": lambda c: c["days_apart"] is not None,
    "distance": lambda c: c["distance_m"] is not None,
    "copy": lambda c: c["file_check"] is not None,
    "reason": lambda c: bool(c["reason"]),
    "differs": lambda c: bool(c["differs"]),
    "shows": lambda c: bool(c["shows"]),
    "ihb": lambda c: bool(c["filed"]["area"] or c["filed"]["pin_no"]),
    "steel": lambda c: c["steel"] is not None,
    "crm": lambda c: c["crm_review"] is not None,
    "visit": lambda c: c["dh_id"] is not None,
    "remarks": lambda c: bool(c["remarks"]),
    "ruling": lambda c: True,
    "note": lambda c: not c["ruling"]["note_is_default"],
    "objection": lambda c: bool(c["objection"]),
}


def _case(item, *, emp_id, comparisons, files, prints, scenes, turns, visits, places, steel, names, challenges):
    row = comparisons.get(_text(item.get("comparison_id"))) or {}
    left_id, right_id = _text(row.get("left_image_id")), _text(row.get("right_image_id"))
    left_ihb = _text(row.get("left_dealer_id")) or _text(item.get("ihb_id"))
    right_ihb = _text(row.get("right_dealer_id")) or _text(item.get("matched_ihb_id"))
    same_ihb = (left_ihb == right_ihb) if left_ihb and right_ihb else None
    matched_emp = _text(row.get("right_post_user"))
    same_employee = (matched_emp == emp_id) if matched_emp else None
    kind = file_check(files.get(left_id), files.get(right_id), prints.get(left_id), prints.get(right_id))
    fraud_kind = _text(row.get("fraud_kind")) or None
    # A wrong-place finding against the IHB's own photographs says the photo is unlike them. A
    # match percentage and "a fresh photograph of the same place" would claim the opposite.
    # (Across two IHBs it is "the same view filed on another account": see `headline`.)
    wrong_place = fraud_kind == WRONG_PLACE and same_ihb is not False
    visit = visits.get(item.get("dh_id")) or {}
    similarity = _number(row.get("similarity"))
    days_apart = row.get("days_apart")
    return {
        "dh_id": item.get("dh_id"),
        "comparison_id": item.get("comparison_id"),
        "fraud_kind": fraud_kind,
        "headline": headline(same_ihb, kind, fraud_kind),
        "filed": {
            "url": item.get("photo_url"),
            "turn": turns.get(left_id),
            "date": _day(item.get("visit_date")),
            "ihb_id": item.get("ihb_id"),
            "ihb_name": item.get("ihb_name"),
            "area": (places.get(left_ihb) or {}).get("area"),
            "pin_no": (places.get(left_ihb) or {}).get("pin_no"),
            "visit_time": time_filed(visit.get("entry_timestamp"), visit.get("visit_date") or item.get("visit_date")),
        },
        "matched": {
            "url": _text(row.get("right_url")) or item.get("matched_url"),
            "turn": turns.get(right_id),
            "date": _day(row.get("right_visit_date")),
            "ihb_id": right_ihb or None,
            "ihb_name": item.get("matched_ihb_name"),
            "area": (places.get(right_ihb) or {}).get("area"),
            "pin_no": (places.get(right_ihb) or {}).get("pin_no"),
            "employee_id": matched_emp or None,
            "employee_name": names.get(matched_emp),
        },
        "same_employee": same_employee,
        "same_ihb": same_ihb,
        "similarity_pct": None if similarity is None or wrong_place else round(similarity * 100),
        "days_apart": None if days_apart is None else int(days_apart),
        # One IHB has one stored point: both sides carry it, so "0 m apart" is not evidence.
        "distance_m": None if same_ihb is True else _number(row.get("distance_m")),
        "file_check": None if wrong_place else kind,
        "reason": plain_reason(row),
        "differs": differences_text(row.get("scene_differences")),
        "shows": _text((scenes.get(left_id) or {}).get("summary")) or None,
        "steel": steel.get(left_ihb) or None,
        "crm_review": crm_review(
            visit.get("selfie_status"), names.get(_text(visit.get("approve_by"))),
            _day(visit.get("action_date")), _text(visit.get("action_remarks")) or None,
        ) if visit else None,
        "remarks": remarks_text(visit.get("remarks")),
        "ruling": {
            "reviewer": item.get("reviewer"),
            "decided_at": item.get("decided_at"),
            "note": item.get("note"),
            "note_is_default": note_is_default(item.get("note")),
        },
        "objection": _text(challenges.get(_text(item.get("intake_id")))) or None,
    }


def build_detail(
    person: Dict[str, Any],
    *,
    comparisons: Dict[str, Dict[str, Any]],
    files: Dict[str, str],
    prints: Dict[str, int],
    scenes: Dict[str, Dict[str, Any]],
    turns: Dict[str, Optional[int]],
    visits: Dict[int, Dict[str, Any]],
    places: Dict[str, Dict[str, Any]],
    steel: Dict[str, Dict[str, Any]],
    names: Dict[str, str],
    challenges: Dict[str, str],
    employee: Optional[Dict[str, Any]],
    activity: Optional[Dict[str, Any]],
    crm_ok: bool,
) -> Dict[str, Any]:
    """One employee's report: every confirmed fraud as a case, the refusals, a summary,
    and how many cases carry each detail.

    `person` is one entry of `fraud_employees.build_report(...)["employees"]`. Every
    other argument is a lookup the route has already read, keyed by the id its name
    says; a missing key is a detail that is not on file, never an error.
    """
    emp_id = _text(person.get("emp_id"))
    items = person.get("items") or []
    cases = [
        _case(one, emp_id=emp_id, comparisons=comparisons, files=files, prints=prints, scenes=scenes,
              turns=turns, visits=visits, places=places, steel=steel, names=names, challenges=challenges)
        for one in items if one.get("kind") == "fraud"
    ]
    filed = [c["filed"]["date"] for c in cases if c["filed"]["date"]]
    ruled = [d for d in (_day(c["ruling"]["decided_at"]) for c in cases) if d]
    coverage = {key: {"have": sum(1 for c in cases if present(c)), "of": len(cases)}
                for key, present in _PRESENT.items()}
    shown_employee = None if employee is None else {
        "code": employee.get("code"),
        "active": employee.get("active"),
        "state": employee.get("state"),
        "manager": names.get(_text(employee.get("manager_id"))),
        "joined": _day(employee.get("joined")),
    }
    coverage["emp"] = {"have": int(shown_employee is not None), "of": 1}
    coverage["empmore"] = {"have": int(bool(shown_employee and any(
        shown_employee[key] for key in ("state", "manager", "joined")))), "of": 1}
    coverage["activity"] = {"have": int(bool(activity and any(v is not None for v in activity.values()))), "of": 1}
    coverage["summary"] = {"have": 1, "of": 1}
    return {
        "emp_id": emp_id,
        "name": person.get("name"),
        "employee": shown_employee,
        "activity": activity,
        "summary": {
            "frauds": len(cases),
            "different_ihb": sum(1 for c in cases if c["same_ihb"] is False),
            "same_ihb": sum(1 for c in cases if c["same_ihb"] is True),
            "first_filed": min(filed) if filed else None,
            "last_filed": max(filed) if filed else None,
            "first_ruled": min(ruled) if ruled else None,
            "last_ruled": max(ruled) if ruled else None,
        },
        "frauds": cases,
        "refusals": [dict(one) for one in items if one.get("kind") == "refusal"],
        "coverage": coverage,
        "sources": {"crm": "ok" if crm_ok else "unavailable"},
    }

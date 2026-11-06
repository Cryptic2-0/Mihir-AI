"""The fraud employee report: head office's upheld rulings, per field employee.

Only a person's word puts anybody on it. A ruling counts when head office UPHELD
it (`image_reviews.decision` = 0, "Fraud" on the Verdict screen) and somebody
made it:

* grounds containing `fraud` are **confirmed frauds** -- the fraud check flagged
  the photograph and head office agreed;
* `challenge` alone is a **refusal upheld** -- the intake door refused the
  photograph, the employee objected, and head office kept the refusal. Not
  fraud: how often that person had to upload again.

Left out, because they are not head office's word: approvals and open rows, an
objection the employee withdrew (closed with a blank reviewer), test rulings by a
reviewer on the excluded list (`FRAUD_REPORT_EXCLUDED_REVIEWERS`), and decoys --
visits filed by the Decoy screen to be caught, recognised by their photograph
living on this service's own decoy routes.

The employee is whoever filed the CRM visit (`dealerhistory.post_user` by
`dh_id`), else the upload side of the pair, else the intake check's filer. A
ruling none of them can name is counted in `untied` rather than dropped quietly.

`build_report` is pure: the route reads the rows and the lookups and hands them in.
"""
from typing import Any, Dict, Iterable, List, Optional

from app.core.review_record import REASON_CHALLENGE, REASON_FRAUD, reason_tokens

__all__ = ["DECOY_PATH", "build_report"]

DECOY_PATH = "/api/v1/decoy/"
FRAUD = "fraud"
REFUSAL = "refusal"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _kind(ruling: Dict[str, Any]) -> Optional[str]:
    grounds = reason_tokens(ruling.get("reason"))
    if REASON_FRAUD in grounds:
        return FRAUD
    if REASON_CHALLENGE in grounds:
        return REFUSAL
    return None


def build_report(
    rulings: Iterable[Dict[str, Any]],
    *,
    filers: Dict[Any, Dict[str, Any]],
    pairs: Optional[Dict[str, Dict[str, Any]]] = None,
    intakes: Optional[Dict[str, Dict[str, Any]]] = None,
    excluded: Iterable[str] = ("smoke-test",),
) -> Dict[str, Any]:
    """`{"employees": [...], "untied": n}`, employees with the most frauds first.

    Each employee: `emp_id`, `frauds`, `refusals_upheld`, `last_ruling_at`, and
    `items` newest first -- one per ruling, with what was found or why it was
    refused, the matched photograph for a fraud with a pair, and head office's
    note, reviewer and date.
    """
    pairs = pairs or {}
    intakes = intakes or {}
    skip = {_text(name).lower() for name in excluded if _text(name)}
    people: Dict[str, Dict[str, Any]] = {}
    untied = 0
    for ruling in rulings:
        if ruling.get("decision") is not False:
            continue
        reviewer = _text(ruling.get("reviewer"))
        if not reviewer or reviewer.lower() in skip:
            continue
        if DECOY_PATH in _text(ruling.get("source_url")):
            continue
        kind = _kind(ruling)
        if kind is None:
            continue
        dh_id = ruling.get("dh_id")
        pair = pairs.get(_text(ruling.get("comparison_id"))) or {}
        intake = intakes.get(_text(ruling.get("intake_id"))) or {}
        filer = (filers.get(dh_id) or filers.get(_text(dh_id)) or {}) if dh_id is not None else {}
        emp_id = _text(filer.get("post_user")) or _text(pair.get("left_post_user")) or _text(intake.get("post_user"))
        if not emp_id:
            untied += 1
            continue
        flags = pair.get("flags") or []
        item = {
            "kind": kind,
            "dh_id": dh_id,
            "visit_date": _text(ruling.get("visit_date")) or None,
            "ihb_id": _text(ruling.get("dealer_id")) or _text(filer.get("dealer_id")) or None,
            "photo_url": _text(ruling.get("source_url")) or None,
            "matched_url": _text(pair.get("right_url")) or None,
            "matched_ihb_id": _text(pair.get("right_dealer_id")) or None,
            "finding": " · ".join(_text(flag.get("label")) for flag in flags if _text(flag.get("label"))) or None,
            "detail": next((_text(flag.get("detail")) for flag in flags if _text(flag.get("detail"))), None),
            "why_refused": "; ".join(intake.get("reasons") or []) or None,
            "note": _text(ruling.get("note")) or None,
            "reviewer": reviewer,
            "decided_at": _text(ruling.get("decided_at")) or None,
            # What the per-employee report reads its stored pair and intake check back by.
            "comparison_id": _text(ruling.get("comparison_id")) or None,
            "intake_id": _text(ruling.get("intake_id")) or None,
        }
        person = people.setdefault(emp_id, {"emp_id": emp_id, "frauds": 0, "refusals_upheld": 0,
                                            "last_ruling_at": None, "items": []})
        person["frauds" if kind == FRAUD else "refusals_upheld"] += 1
        person["items"].append(item)
        if item["decided_at"] and (person["last_ruling_at"] or "") < item["decided_at"]:
            person["last_ruling_at"] = item["decided_at"]
    for person in people.values():
        person["items"].sort(key=lambda one: one["decided_at"] or "", reverse=True)
    employees: List[Dict[str, Any]] = sorted(
        people.values(),
        key=lambda one: (one["frauds"], one["refusals_upheld"], one["last_ruling_at"] or ""),
        reverse=True,
    )
    return {"employees": employees, "untied": untied}

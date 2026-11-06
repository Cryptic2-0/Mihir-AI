"""The fraud report's case details, in the words the business reads.

`app/core/fraud_employees.py` decides WHICH rulings count. This module shapes what
each confirmed fraud says: a headline that claims no more than the data supports,
what ties the two photographs together, what the CRM's own reviewer did with the
photo, and how much of each detail is actually on file. See
`docs/superpowers/specs/2026-11-06-fraud-report-details-design.md`.

Pure: nothing here opens a database. The route reads the rows and hands them in.
"""
import re
from typing import Any, Dict, Optional

from app.core.near_copy import hamming

__all__ = [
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

# What the check concluded, in one fixed plain sentence, when no stored sentence is plain.
_KIND_SENTENCE = {
    "reused_photograph": "This photograph matches one filed before.",
    "wrong_place": "The photograph shows a different place from the IHB it was filed for.",
}


def _text(value: Any) -> str:
    return str(value or "").strip()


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


def headline(same_ihb: Optional[bool], file_kind: Optional[str]) -> str:
    """One sentence for the top of a case. "The same photograph" only for one file."""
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

    The first sentence of `fraud_reasons`, then of `pair_reason`, that carries no
    console wording or score; else the fixed sentence for the check's `fraud_kind`;
    else None. `summary` is not a source: its first sentence is the scene reading,
    not a reason.
    """
    for field in ("fraud_reasons", "pair_reason"):
        first = _SENTENCE_BREAK.split(_text(row.get(field)), maxsplit=1)[0].strip()
        if _is_plain(first):
            return first
    return _KIND_SENTENCE.get(_text(row.get("fraud_kind")))


def note_is_default(note: Any) -> bool:
    """Head office's note says nothing when it is blank or the word the button writes."""
    return _text(note).lower() in ("", "fraud")

"""The named facts about one upload, read off its brief. Nothing here decides anything.

`app/core/verdict_rules.py` says what a rule may test; this module is where each
of those facts comes from. One function, `collect`, returns every name in
`FACTS` every time -- a rule that tests a fact must never meet a missing key --
and `source` says which earlier photograph a fact is about, so a verdict raised
on it can be filed against a real pair.

**Where each comes from.**

  * The copy facts read what `candidates.gather` already settled per candidate:
    `same_image` is the byte hash, `near_copy` is the pixel line-up. A copy on
    "another account" needs the account to be provably different; an account
    that could not be read counts as the same account, which is how
    `judgement.by_identity` has always read it -- suspected, not fraud.
  * The own-account facts are `scene_verdict.derive_dealer_match` over the
    account's other photographs, identical files left out: a file is not
    evidence about itself.
  * The photo facts are the stored questionnaire. `ai_shape` is handed in,
    because it lives in `image_tamper_checks` and this module does no I/O.
  * `gemini_same_building` is Gemini's answer, asked with the pictures by
    `same_building.ask` and left on the brief; "not_asked" when it was not.
  * The judge facts are the judge's answer and the candidate it named, read
    after the two reuse guards (`judgement.apply_rules` says why) and before
    anything raises it.

**An empty number is None, never zero.** "No own photograph was compared" and
"the best own photograph is 0.0 alike" are different facts, and a rule reading
the first as the second would flag every account's first visit.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.core.scene_verdict import DealerMatch, derive_dealer_match
from app.core.verdict_rules import FACTS

__all__ = ["collect", "copies", "source"]

_JUDGE_VERDICTS = tuple(FACTS["judge_verdict"]["choices"])
_JUDGE_KINDS = tuple(FACTS["judge_kind"]["choices"])
_SAME_BUILDING = tuple(FACTS["gemini_same_building"]["choices"])


def _other_account(one) -> bool:
    return one.same_dealer is False


def _worst_first(group: List[Any]) -> List[Any]:
    """A different field user first, then the furthest away: the order
    `judgement.by_identity` names a duplicate in."""
    return sorted(group, key=lambda one: (one.same_user is not False, -(one.distance_m or 0.0)))


def copies(brief) -> Dict[str, List[Any]]:
    """Each copy fact's candidates, worst first. Empty lists for the facts that are false."""
    files = [one for one in brief.candidates if one.same_image]
    shots = [one for one in brief.candidates if one.same_frame and not one.same_image]
    views = [one for one in brief.candidates if one.near_copy == "same_view"]
    found: Dict[str, List[Any]] = {}
    for name, group in (("same_file", files), ("same_shot", shots), ("same_view", views)):
        found[f"{name}_other_account"] = _worst_first([one for one in group if _other_account(one)])
        found[f"{name}_same_account"] = _worst_first([one for one in group if not _other_account(one)])
    return found


def _own(brief) -> DealerMatch:
    """The upload against its account's other photographs, identical files left out."""
    return derive_dealer_match(
        brief.upload.fields,
        [
            (one.index, one.similarity, one.fields)
            for one in brief.candidates
            if one.same_dealer is True and not one.same_image
        ],
    )


def _best_other(brief):
    """The closest match filed on another account, or None."""
    scored = [one for one in brief.candidates if _other_account(one) and one.similarity is not None]
    return max(scored, key=lambda one: one.similarity) if scored else None


def _named(brief, answer: Optional[Dict[str, Any]]):
    """The candidate the judge named, or None."""
    if not answer:
        return None
    try:
        wanted = int(answer.get("candidate"))
    except (TypeError, ValueError):
        return None
    return next((one for one in brief.candidates if one.index == wanted), None)


def _judge(brief, answer: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if answer is None:
        return {"judge_asked": False, "judge_verdict": "none", "judge_kind": "none",
                "judge_says_reused": False, "judge_similarity": None,
                "judge_same_account": "unknown"}
    verdict = str(answer.get("fraud") or "").strip().lower()
    kind = str(answer.get("fraud_kind") or "").strip().lower()
    named = _named(brief, answer)
    same = "unknown" if named is None else {True: "yes", False: "no"}.get(named.same_dealer, "unknown")
    return {
        "judge_asked": True,
        "judge_verdict": verdict if verdict in _JUDGE_VERDICTS else "none",
        "judge_kind": kind if kind in _JUDGE_KINDS else "none",
        "judge_says_reused": answer.get("pair") == "same_photo" or kind == "reused_photograph",
        "judge_similarity": None if named is None or named.similarity is None
        else float(named.similarity),
        "judge_same_account": same,
    }


def _same_building(brief) -> str:
    """Gemini's word on the building, or not_asked."""
    word = str(getattr(getattr(brief, "same_building", None), "answer", "") or "")
    return word if word in _SAME_BUILDING else "not_asked"


def _building_work(fields: Dict[str, Any]) -> str:
    seen = (fields or {}).get("construction_present")
    return "unknown" if seen is None else ("yes" if seen else "no")


def collect(brief, answer: Optional[Dict[str, Any]] = None, *, ai_shape: bool = False,
            door_selfie: bool = False) -> Dict[str, Any]:
    """Every fact in `FACTS` for this upload. `answer` is the judge's raw answer, or
    None when the judge was not asked."""
    # Imported here: `judgement` imports this module.
    from app.core.judgement import _has_face

    fields = brief.upload.fields or {}
    groups = copies(brief)
    own = _own(brief)
    other = _best_other(brief)
    facts: Dict[str, Any] = {name: bool(group) for name, group in groups.items()}
    facts.update({
        "photos_compared": len(brief.candidates),
        "own_photos_compared": own.photos,
        "own_best_similarity": own.similarity,
        "own_best_agreement": own.scene_agreement,
        "gemini_same_building": _same_building(brief),
        "other_best_similarity": None if other is None else float(other.similarity),
        "other_best_distance_km": None if other is None or other.distance_m is None
        else round(float(other.distance_m) / 1000.0, 3),
        "building_work": _building_work(fields),
        "selfie": _has_face(fields),
        "screen_photo": fields.get("rephotograph_suspected") is True,
        "ai_shape": bool(ai_shape),
        "door_selfie": bool(door_selfie),
    })
    facts.update(_judge(brief, answer))
    return facts


def source(brief, fact: str, answer: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """The candidate index a fact is about, or None for a fact about the upload alone."""
    groups = copies(brief)
    if fact in groups:
        return groups[fact][0].index if groups[fact] else None
    if fact in ("own_best_similarity", "own_best_agreement", "own_photos_compared"):
        return _own(brief).closest
    if fact == "gemini_same_building":
        compared = getattr(getattr(brief, "same_building", None), "compared", None) or []
        return compared[0] if compared else None
    if fact in ("other_best_similarity", "other_best_distance_km"):
        other = _best_other(brief)
        return None if other is None else other.index
    if fact.startswith("judge_"):
        named = _named(brief, answer)
        return None if named is None else named.index
    return None

"""Layer three: one text call per upload, and one verdict out of it.

`app/core/comparison.py` is layer two. It reads two stored vectors, takes a
cosine, and turns one number into one word against three configured bars. This
module is what replaced the bars -- and what it sends has changed completely.

**What the model is given: the scenes, and the match numbers. Nothing else.**
`app/core/candidates.py` picks what one upload is set against, four ways at once,
and reads back what was already bought: all fifty-five questionnaire fields for
the upload, all fifty-five for every candidate, and per candidate the cosine, the
metres, the days, whether one account and one field user filed both, and whether
the two are byte-for-byte one file.

**What it is NOT given.** No photographs. No `dealerhistory` row beyond the match
numbers derived from it. No `dealer_master` block. No second lookup of nearby
photographs inside the call -- the candidates *are* the neighbours. All four used
to be assembled fresh for every pair, up to fifteen times per upload, including a
four-second unindexed scan of 3.3 million rows each time.

**What it is asked.** Six fields, in `verdict_model.ASKED_FIELDS`: which
candidate drove the verdict, the pair word, the fraud call, its kind, a
confidence, and one sentence pointing at something a reviewer can check. The
other eighteen answers on the row are properties of one image, were written to
`image_scenes` at ingest, and are derived from there by
`app/core/scene_verdict.py` for nothing.

**What it costs.** One `generateContent`. Measured: about 2,300 tokens in and 60
out for a single pair ($0.0009), and about 14,300 in for twenty candidates whose
questionnaires are fully populated ($0.0045). Against $0.042 for the fifteen
per-pair calls with two inline images each that this replaced, and $0.002828 to
ingest one image. `JUDGE_MAX_COST` is a ceiling checked *before* the call.

**And the case that costs nothing at all.** `image_id` is a hash of the bytes, so
a candidate sharing one with the upload is literally the same photograph filed
against a second visit. That is `same_photo` / `reused_photograph` by identity,
it is the single commonest finding this service exists for, and it is decided in
Python without opening a call.

**What the model is not allowed to say.** Two things. `_bound_identity`: it may
not claim two files are ONE photograph where the stored readings will not carry
even one place. `_spare_same_dealer`: it may not call a photograph reused because
it resembles another photograph of the SAME dealer, since one dealer's visits
photograph one house -- only a byte-for-byte identical file is reuse there.
Everything else -- `same_place` at 0.80, `close` at 0.99, any fraud kind that rests
on the dates, the fixes or the questionnaires rather than on the bytes -- is its
call at any similarity, because a model bound to the bars would be the bars.

**And what it is not allowed to miss.** A photograph that looks like none of its
dealer's other photographs, by image and by scene, is raised to `suspected` by
`_raise_too_different` whatever the model said. Neither guard is a prompt rule:
an exculpatory clause in the prompt generalises past its case and was measured
collapsing duplicate detection everywhere, cross-dealer reuse included.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.candidates import Candidate, CandidateSet
from app.core.costing import Usage, from_usage_metadata, reserved_output_tokens, usage_for
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient
from app.core.image_fields import MODEL_FIELDS, salvage_json
from app.core import verdict_facts, verdict_rules
from app.core.scene_verdict import DealerMatch, derive, derive_dealer_match
from app.core.verdict_model import (
    ASKED,
    ASKED_FIELDS,
    DECISION_FIELDS,
    PROMPT,
    STRUCTURAL_CALCULATION_BASIS,
    VERDICT_FIELDS,
    clip_reason,
    merge,
    validate_asked,
)
from app.core.verdict_model import FIELDS as _VERDICT_SPEC
from app.core.verdict_model import FRAUD_KINDS
from app.core.verdict_rule_store import active_rule_set

logger = logging.getLogger(__name__)

__all__ = [
    "Brief",
    "Judgement",
    "GeminiJudgeClient",
    "apply_rules",
    "build_brief",
    "flagging_rules",
    "in_force",
    "get_judge_client",
    "judge_enabled",
    "judge_pair",
    "judge_upload",
    "reset_judge_client",
    "worst_case_cost",
]

# The questionnaire fields that go into the prompt verbatim. **All of them**, and
# the ordering is `MODEL_FIELDS`' own. The point of this layer is that the
# decision sees everything the observation layer wrote, so a subset chosen here
# would be this module deciding in advance which evidence matters -- and the
# fifty-five fields are not where the money was. They are sent once per upload
# now rather than fifteen times, which is the whole saving.
BRIEF_FIELDS: Tuple[str, ...] = tuple(MODEL_FIELDS)

# Which of the layer-three answers are lists, read off the questionnaire itself
# rather than listed here. See `Judgement.to_dict`.
_LIST_FIELDS = frozenset(
    spec["name"] for spec in _VERDICT_SPEC if spec["kind"] == "list"
)

# A rendered 55-field questionnaire and its match block, measured against a row
# with **every** field populated -- 628 tokens a side, rounded up. Used only to
# price a call before it is made; the bill itself comes off `usageMetadata`.
#
# Deliberately the dense case and not the typical one. Most stored rows carry a
# good many nulls and render at half this, but `worst_case_cost` is what
# `JUDGE_MAX_COST` and the watcher's ceiling are checked against, and an estimate
# that can come in *under* the real bill is not a ceiling at all.
_TOKENS_PER_QUESTIONNAIRE = 640
_TOKENS_PER_MATCH_BLOCK = 60
# One photograph inlined, at any size this corpus has: 258 tokens flat (measured
# 2026-08-28, countTokens). JUDGE_IMAGES adds one per photograph shown.
_TOKENS_PER_IMAGE = 258
_TOKENS_PROMPT = 1200


def judge_enabled(settings=None) -> bool:
    """Whether layer three runs at all.

    False leaves `POST /compare` exactly as it was -- the cosine, the three bars,
    a verdict and no spend -- which is what an install with no Gemini reachable
    needs. The response says which layer answered either way, so a screen never
    has to infer it.

    "Reachable" is the key of the provider the judge's own model needs: the
    Anthropic key for a `claude-*` model, the Gemini key otherwise. (The Gemini
    key is always present in a running service -- embeddings need it -- so
    checking it alone would say yes to a Claude judge with no Claude key.)
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    model = settings.judge_model or settings.gemini_vision_model
    key = settings.anthropic_api_key if str(model).startswith("claude-") else settings.gemini_api_key
    return bool(settings.judge_enabled) and bool(key)


# --- the brief -------------------------------------------------------------------


@dataclass
class Brief:
    """One upload, everything picked to set against it, and what is missing.

    A thin wrapper over `CandidateSet` whose whole job is `render`. Held apart
    from the selection because what to pick and how to word it are two decisions,
    and the second changes far more often than the first.
    """

    upload: Candidate
    candidates: List[Candidate] = field(default_factory=list)
    thresholds: Dict[str, float] = field(default_factory=dict)
    # Named absences. Rendered into the prompt AND returned on the response: a
    # `no_evidence` reached without the questionnaire is a weaker finding than
    # one reached with it, and a reviewer has to be able to tell.
    gaps: List[str] = field(default_factory=list)
    dropped_unread: int = 0
    # The rule set in force for this verdict, its version (None for the starting
    # rules in code), and whether the picture has an AI tool's shape. Set by
    # `judge_upload`. Never rendered: the prompt is load-bearing and the rules
    # are applied to the answer, not put to the model.
    rule_set: Optional[Dict[str, Any]] = None
    rule_version: Optional[int] = None
    ai_shape: bool = False
    # Whether the front door read the upload as a selfie (and let it through).
    door_selfie: bool = False
    # Gemini's word on whether it is the account's building, a
    # `same_building.SameBuilding`; None when it was not asked.
    same_building: Any = None
    # The photographs the judge is shown, `(label, jpeg bytes)`, upload first.
    # Empty unless JUDGE_IMAGES is set; see `_attach_photos`.
    images: List[Any] = field(default_factory=list)

    def render(self) -> str:
        """The brief as the one text part of the request.

        Labelled lines rather than JSON, and rather than prose. JSON of a
        fifty-five-field questionnaire spends a third of its tokens on braces and
        quotes; prose makes the model read a paragraph to find one date. Labels
        are what a questionnaire already is.

        A null is written as `null` and never omitted, for the reason the
        questionnaire itself gives: an absent key reads as "not applicable" and a
        null reads as "asked, and there is nothing there", and the difference is
        what this whole schema exists to preserve.
        """
        blocks: List[str] = []
        if self.gaps:
            blocks.append(
                "WHAT IS MISSING FROM THIS EVIDENCE -- do not treat any of it as a negative "
                "finding:\n" + "\n".join(f"  - {gap}" for gap in self.gaps)
            )
        blocks.append(self._upload_block())
        blocks.extend(self._candidate_block(one) for one in self.candidates)
        if not self.candidates:
            blocks.append(
                "THE CANDIDATES\n  none. Nothing else the corpus holds was picked by any of "
                "the four ways of looking, so there is nothing to set this photograph "
                "against."
            )
        return "\n\n".join(block for block in blocks if block)

    # --- the blocks ----------------------------------------------------------

    def _upload_block(self) -> str:
        lines = ["THE UPLOAD -- the visit photograph being checked"]
        lines.append(f"  visit date: {_text(self.upload.visit_date)}")
        lines.append(f"  account: {_text(self.upload.dealer_id)}")
        lines.append(f"  field user: {_text(self.upload.post_user)}")
        lines.extend(_questionnaire(self.upload, "  "))
        return "\n".join(lines)

    def _candidate_block(self, one: Candidate) -> str:
        lines = [f"CANDIDATE [{one.index}]"]
        lines.append(f"  why it is here: {one.why() or 'unlabelled'}")
        lines.append("  HOW IT MATCHED THE UPLOAD")
        lines.append(
            f"    similarity (cosine between the two stored readings): {_num(one.similarity, 4)}"
        )
        lines.append(f"    metres between the two visit fixes: {_num(one.distance_m, 1)}")
        lines.append(f"    days between the two visit dates: {_text(one.days_apart)}")
        lines.append(f"    both filed against one account: {_tri(one.same_dealer)}")
        lines.append(f"    both logged by one field user: {_tri(one.same_user)}")
        if one.same_image:
            lines.append(
                "    THIS IS BYTE-FOR-BYTE THE SAME FILE as the upload, filed against a "
                "different visit."
            )
        lines.append(f"  visit date: {_text(one.visit_date)}")
        lines.append(f"  account: {_text(one.dealer_id)}")
        lines.append(f"  field user: {_text(one.post_user)}")
        lines.extend(_questionnaire(one, "  "))
        return "\n".join(lines)


def _questionnaire(one: Candidate, indent: str) -> List[str]:
    """All fifty-five, or one line saying there are none. Never a subset."""
    if not one.read:
        return [
            f"{indent}the questionnaire: NOT RECORDED for this photograph. Only its "
            f"similarity is evidence here."
        ]
    lines = [f"{indent}what the questionnaire read off it when it was ingested:"]
    lines.extend(f"{indent}  {name}: {_value(one.fields.get(name))}" for name in BRIEF_FIELDS)
    return lines


def build_brief(found: CandidateSet, settings=None) -> Brief:
    """A `CandidateSet` in the shape the request wants. No I/O; nothing spends."""
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    return Brief(
        upload=found.upload,
        candidates=list(found.candidates),
        thresholds={
            "same": float(settings.comparison_same_threshold),
            "place": float(settings.comparison_place_threshold),
            "close": float(settings.comparison_close_threshold),
        },
        gaps=list(found.gaps),
        dropped_unread=found.dropped_unread,
    )


# --- rendering helpers -----------------------------------------------------------


def _value(value: Any) -> str:
    """One questionnaire value, rendered so null and empty stay distinguishable."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value) if value else "(empty list)"
    text = str(value).strip()
    return text if text else "(blank)"


def _text(value: Any) -> str:
    if value is None:
        return "null"
    text = str(value).strip()
    return text if text else "null"


def _num(value: Any, places: int) -> str:
    if value is None:
        return "null"
    try:
        return f"{float(value):.{places}f}"
    except (TypeError, ValueError):
        return "null"


def _tri(value: Optional[bool]) -> str:
    """A three-state answer. `unknown` is not `no`, and the difference is a finding."""
    if value is None:
        return "unknown (one of the two visit rows could not be read)"
    return "yes" if value else "NO"


# --- the judgement ---------------------------------------------------------------

# How long a 429 waits when Gemini names no time (the error carries no Retry-After).
RATE_LIMIT_DEFAULT_WAIT_S = 60.0


@dataclass
class Judgement:
    """What layer three decided, or why it did not.

    `answered` false is a first-class outcome and not an error: the layer is
    switched off, there was nothing to judge, the ceiling refused the call, or
    Gemini could not be reached. In every one of those the comparison still has
    its cosine and its band, and `unavailable` says which happened -- so a screen
    reports "no judgement, and here is why" rather than showing an empty verdict.
    """

    answered: bool = False
    unavailable: str = ""
    fields: Dict[str, Any] = field(default_factory=dict)
    model: str = ""
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))
    cost_usd: float = 0.0
    elapsed_ms: float = 0.0
    temperature: float = 0.0
    truncated: bool = False
    schema_problems: List[str] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)
    # Always 0. Kept because `image_comparisons.judge_images_sent` is a column and
    # a reader has to be able to tell "no pictures were sent" from "the column is
    # not written" -- this layer does not send photographs at all any more.
    images_sent: int = 0
    # How many candidates were in front of the model. The batch size.
    neighbours_read: int = 0
    # Which candidate the model named, 1-based, or None. The pair this verdict is
    # about; every other candidate keeps its own cosine band.
    candidate: Optional[int] = None
    # Picked by a bucket, never ingested, so not in front of the model.
    dropped_unread: int = 0
    structural_basis: str = STRUCTURAL_CALCULATION_BASIS
    # True when the answer came from identity rather than from a model: a
    # byte-identical `image_id`, or -- with `by_pixels` -- a candidate whose
    # pixels show it is the same exposure edited. A real finding, and a free one.
    by_identity: bool = False
    by_pixels: bool = False
    # Every rule that fired, in rule order, with its outcome and its reason; the
    # facts they were read against; and the rule set's version, None for the
    # starting rules in code. See `app/core/verdict_rules.py`.
    rules: List[Dict[str, Any]] = field(default_factory=list)
    facts: Dict[str, Any] = field(default_factory=dict)
    rule_version: Optional[int] = None
    # True only when the judge CALL failed (Gemini error or crash): the work was
    # not done and a queue should retry it. A declined judgement -- unusable
    # photo, nothing to compare, cost ceiling -- is thin evidence, never failed.
    failed: bool = False
    # Set when that failure was a 429: seconds to wait before asking again.
    rate_limited_s: Optional[float] = None

    def get(self, name: str, default=None):
        return self.fields.get(name, default)

    @property
    def pair(self) -> Optional[str]:
        """The verdict, in `comparison.VERDICTS`' own vocabulary.

        `indeterminate` is mapped to `not_comparable` here rather than in the
        schema, because the two mean the same thing to a reviewer and the record,
        the index and the screen's filters are all written against the second.
        """
        found = self.fields.get("pair")
        if not found:
            return None
        return "not_comparable" if found == "indeterminate" else found

    @property
    def fraud(self) -> Optional[str]:
        return self.fields.get("fraud")

    @property
    def flagged(self) -> bool:
        """Whether this row is one a reviewer has to look at."""
        return self.fields.get("fraud") in ("fraud", "suspected")

    def to_dict(self) -> Dict[str, Any]:
        """The judgement as a response carries it. Never the raw usage block.

        A list field comes back as `[]` and never as None, on an unanswered
        judgement as much as on an answered one. That is the questionnaire's own
        rule -- a list is never null -- and it is also what the response model
        declares, so a `None` here is a 500 at serialisation time rather than an
        empty chip on a screen.
        """
        return {
            "answered": self.answered,
            "unavailable": self.unavailable,
            **{
                name: (self.fields.get(name) or [] if name in _LIST_FIELDS
                       else self.fields.get(name))
                for name in VERDICT_FIELDS
            },
            "structural_basis": self.structural_basis,
            "model": self.model,
            "cost_usd": round(self.cost_usd, 8),
            "elapsed_ms": round(self.elapsed_ms, 3),
            "temperature": self.temperature,
            "truncated": self.truncated,
            "schema_problems": list(self.schema_problems),
            "gaps": list(self.gaps),
            "images_sent": self.images_sent,
            "neighbours_read": self.neighbours_read,
            "candidate": self.candidate,
            "dropped_unread": self.dropped_unread,
            "by_identity": self.by_identity,
            "by_pixels": self.by_pixels,
            "rules": [dict(one) for one in self.rules],
            "rule_version": self.rule_version,
            "total_tokens": self.usage.total_tokens,
        }


def unavailable(reason: str, brief: Optional[Brief] = None) -> Judgement:
    """A judgement that did not happen, with the reason a screen can print."""
    return Judgement(
        answered=False,
        unavailable=reason,
        gaps=list(brief.gaps) if brief is not None else [],
        neighbours_read=len(brief.candidates) if brief is not None else 0,
        dropped_unread=brief.dropped_unread if brief is not None else 0,
    )


# --- the free answer -------------------------------------------------------------


def by_identity(brief: Brief, settings=None, *, rule_set=None) -> Optional[Judgement]:
    """The verdict an identical candidate settles without a model.

    `image_id` is a content hash. A candidate carrying the upload's own id is not
    similar to it -- it *is* it, filed against a second visit. There is no
    judgement to make and nothing a model could add, so this returns the finding
    and the call is never opened.

    **And a candidate whose pixels say the same**, since 2026-09-25. A copy that
    was recoloured, straightened, cropped, stickered, screenshotted or turned has
    new bytes and the same exposure, and `near_copy.match` tells the two apart
    from a second photograph of the same view -- which a model shown both
    pictures did not. It is decided here exactly as the byte-identical file is,
    one notch less certain, and it is NOT spared for being the same dealer's:
    `_spare_same_dealer` exists because one dealer's photographs look alike, and
    this is not a finding that two photographs look alike.

    **With a rule set, the copy rules say which copies settle and what they are
    called.** A copy settles only when a rule that `settles` fired on it, and the
    verdict is the worst of every rule that fired -- so switching
    `own_photo_repeated` off sends an account's own duplicate to the judge, and
    making it `fraud` makes it fraud. Only the identical-file and edited-copy
    facts settle: a second photograph of the same view is not one photograph,
    and a settling rule over anything else fires but is left to the judge.
    `rule_set=None` is the behaviour from before the rules.

    None when no candidate is identical, which is the ordinary case.
    """
    if rule_set is None:
        duplicates = [one for one in brief.candidates if one.same_image or one.same_frame]
        fired: List[Dict[str, Any]] = []
        facts: Dict[str, Any] = {}
    else:
        facts = verdict_facts.collect(brief, ai_shape=brief.ai_shape, door_selfie=brief.door_selfie)
        fired = verdict_rules.evaluate(rule_set, facts)
        duplicates = _settling(brief, rule_set, fired)
    if not duplicates:
        return None
    # The one that makes it worst: a different account first, then a different
    # user, then whichever is furthest away. A picture filed twice against one
    # account on one day is a filing duplicate; the same picture on two accounts
    # is the finding. Between two equally bad, the byte-identical file, which
    # needs no explaining.
    duplicates.sort(
        key=lambda one: (
            one.same_dealer is not False,
            one.same_user is not False,
            not one.same_image,
            -(one.distance_m or 0.0),
        )
    )
    named = duplicates[0]
    by_pixels = not named.same_image
    reason = _pixels_reason(brief.upload, named) if by_pixels else _identity_reason(brief.upload, named)
    fraud = "fraud" if named.same_dealer is False else "suspected"
    if rule_set is not None:
        fraud = verdict_rules.worst(fired) or fraud
    asked = {
        "candidate": named.index,
        "pair": "same_photo",
        "fraud": fraud,
        # Not 1.0: the bars behind a pixel match were measured, not proved.
        "fraud_confidence": 0.95 if by_pixels else 1.0,
        "fraud_kind": "reused_photograph",
        "reason": reason,
    }
    derived = derive(
        brief.upload.fields,
        named.fields,
        left_date=brief.upload.visit_date,
        right_date=named.visit_date,
        pair="same_photo",
        reason=reason,
        distance_m=named.distance_m,
        similarity=named.similarity,
        dealer=_dealer_match(brief, rule_set, fired if rule_set is not None else None),
    )
    return Judgement(
        answered=True,
        fields=merge(asked, derived),
        model="identity",
        usage=Usage(estimated=False),
        cost_usd=0.0,
        gaps=list(brief.gaps),
        neighbours_read=len(brief.candidates),
        candidate=named.index,
        dropped_unread=brief.dropped_unread,
        by_identity=True,
        by_pixels=by_pixels,
        rules=fired,
        facts=facts,
        rule_version=brief.rule_version,
    )


# The copy facts that may settle a verdict without the judge.
_SETTLING_FACTS = ("same_file_other_account", "same_file_same_account",
                   "same_shot_other_account", "same_shot_same_account")


def _settling(brief: Brief, rule_set: Dict[str, Any], fired: List[Dict[str, Any]]) -> List[Candidate]:
    """The candidates a fired settling rule is about, in no particular order."""
    groups = verdict_facts.copies(brief)
    picked: List[Candidate] = []
    seen: set = set()
    for one in fired:
        if not one.get("settles"):
            continue
        whole = verdict_rules.rule(rule_set, one.get("id")) or {}
        for condition in whole.get("when") or []:
            fact = condition.get("fact")
            if fact not in _SETTLING_FACTS:
                continue
            for candidate in groups.get(fact) or []:
                if id(candidate) not in seen:
                    seen.add(id(candidate))
                    picked.append(candidate)
    return picked


def _identity_reason(upload: Candidate, named: Candidate) -> str:
    return _filed(upload, named, f"Candidate {named.index} is byte-for-byte this same file")


def _pixels_reason(upload: Candidate, named: Candidate) -> str:
    agreement = named.frame_agreement
    lead = (
        f"Candidate {named.index} is this same photograph, edited: {named.frame_points or 0} "
        f"points line up under a turn, zoom or crop"
        + (f" and {agreement:.0%} of the picture agrees" if agreement is not None else "")
    )
    return _filed(upload, named, lead)


def _filed(upload: Candidate, named: Candidate, lead: str) -> str:
    parts = [lead]
    if named.dealer_id and upload.dealer_id and named.same_dealer is False:
        parts.append(f"filed against account {named.dealer_id} and account {upload.dealer_id}")
    elif named.dealer_id:
        parts.append(f"filed against account {named.dealer_id}")
    if named.days_apart is not None:
        parts.append(
            "on the same day" if named.days_apart == 0 else f"{named.days_apart} day(s) apart"
        )
    if named.distance_m is not None and named.distance_m >= 1:
        parts.append(f"{named.distance_m:,.0f} m apart")
    return ", ".join(parts)[:300] + "."


# --- the one claim the number refutes --------------------------------------------
#
# The model is handed the cosine and is deliberately NOT bound by it. That is the
# whole reason this layer exists: two photographs of one house, one from the gate
# and one from the road, read 0.80 and are the same place, and no threshold
# recovers that. A model that never departed from the bars would be the bars.
#
# **One claim is not like the others.** `same_photo` and `reused_photograph` do
# not say two pictures resemble each other -- they say the two files are ONE
# PHOTOGRAPH, filed twice. That is a statement about the bytes: `image_id`
# settles it for free when it is true, and where the readings will not support
# even *one place* they cannot support one photograph.
#
# **`COMPARISON_PLACE_THRESHOLD` and not the same bar, and the difference is the
# point.** 0.94 on two accounts three weeks and forty kilometres apart is the
# finding this service exists for -- `comparison.py`'s own docstring says so --
# and a guard drawn at 0.95 would strike exactly it. This one draws the line
# where resemblance stops meaning anything at all: below the bar that says "the
# same place, photographed twice", a reuse call is not a judgement the model made
# over the cosine, it is a judgement made against it.
#
# It was being said constantly. On the corpus as it stands the model called
# `reused_photograph` at cosines from 0.71 up, on pairs six hundred kilometres
# apart, and every one of those rows sat on a reviewer's worklist under the word
# fraud -- two men posing at one structural frame reading 0.82 against two other
# men posing at another. So the claim is bounded here and nothing else is:
# `same_place`, `close`, `wrong_time`, `wrong_place` and `staged_or_unrelated` are
# the model's to make at any similarity it likes.
#
# The override is written onto the answer BEFORE `merge`, so the record, the
# screen's filters, `fraud_reasons` and the summary all say one thing -- and it is
# named in `gaps`, because a verdict that was overruled has to look overruled.

_IDENTITY_KIND = "reused_photograph"

# Which bar a claim of identity has to clear. See above on why it is not "same".
_IDENTITY_BAR = "place"

# The pair word each bar draws, highest first -- `comparison.BANDS` in the
# vocabulary `Brief.thresholds` already carries, so the downgrade lands on the
# same word layer two would have given the same number.
_BAND_KEYS: Tuple[Tuple[str, str], ...] = (
    ("same_photo", "same"),
    ("same_place", "place"),
    ("close", "close"),
)


def _band_for(similarity: Optional[float], thresholds: Dict[str, float]) -> str:
    """The pair word the cosine alone supports. The same three bars layer two uses."""
    if similarity is None:
        return "indeterminate"
    score = float(similarity)
    for word, key in _BAND_KEYS:
        bar = thresholds.get(key)
        if bar is not None and score >= float(bar):
            return word
    return "different"


# The capture conditions -- what the light, the sky and the ground were like when
# the shutter went. Two filings of ONE photograph read the same on all of them,
# because they are one photograph; a difference means two different moments.
#
# Named here and reported, never used to overrule. Measured over 20 known
# duplicates: at least one of these disagreed on 7 of them, because the vision
# probe reads a re-encoded copy slightly differently. A guard that struck a
# verdict on this would lose a third of the real findings, so what it does
# instead is put the disagreement in front of the reviewer.
_CAPTURE_FIELDS: Tuple[str, ...] = (
    "lighting_condition",
    "time_of_day_estimate",
    "sky_condition",
    "weather_signs",
    "ground_surface",
)


def _has_face(fields: Dict[str, Any]) -> bool:
    """Whether this photograph is somebody's face rather than a site."""
    if not fields:
        return False
    if int(fields.get("faces_visible_count") or 0) > 0:
        return True
    return fields.get("primary_subject") in ("person_only", "person_with_site")


def _note_selfie(
    answer: Dict[str, Any], named: Optional[Candidate], brief: Brief
) -> List[str]:
    """Say when a reuse claim rests on two selfies of one person.

    **This corpus is visit selfies, and the face is most of the frame.** Two
    photographs of one field user at one site on two different days score as
    high as 0.95 against each other, because the face is most of what the
    embedding and the questionnaire describe -- and 0.95 is above every bar this
    service has. Measured: every wrongly-flagged honest pair in a 64-pair run had
    a face in frame, and not one site-only pair was wrongly flagged.

    It does NOT overrule, and that is deliberate. A genuinely reused selfie is a
    real finding and the commonest one there is; striking every same_photo with a
    face in it would throw those away. What this adds is the caveat a reviewer
    needs to read the verdict properly, in the same `gaps` list that already
    carries "the visit table could not be read".
    """
    pair = str(answer.get("pair") or "")
    kind = str(answer.get("fraud_kind") or "")
    if pair != "same_photo" and kind != _IDENTITY_KIND:
        return []
    # The hash settles it. Nothing here is worth saying about a file that is
    # byte-for-byte the same file.
    if named is None or named.same_image:
        return []
    if not (_has_face(brief.upload.fields) and _has_face(named.fields)):
        return []

    notes = [
        "both of these are selfies with a face in frame, and in this corpus the face is "
        "most of what the reading describes -- two photographs of one person at one place "
        "on two days score as high as 0.95 against each other without being one photograph"
    ]
    differing = [
        f"{name} ({brief.upload.fields.get(name)} against {named.fields.get(name)})"
        for name in _CAPTURE_FIELDS
        if brief.upload.fields.get(name) is not None
        and named.fields.get(name) is not None
        and brief.upload.fields.get(name) != named.fields.get(name)
    ]
    if differing:
        notes.append(
            "and the two were captured under different conditions -- "
            + "; ".join(differing)
            + " -- which one photograph filed twice cannot be"
        )
    return notes


def _note_pixels(
    answer: Dict[str, Any], named: Optional[Candidate], brief: Brief
) -> List[str]:
    """Say what the pixels showed when the model claims one photograph. Never overrules.

    A candidate that reached the model was not the same exposure -- `by_identity`
    answers those -- so a reuse claim against a candidate whose pixels were
    checked is a claim the pixels did not bear out. Two different shirts at one
    site, or two back-to-back shots from where the camera stood, read "the same
    photograph" to a model; the reviewer is told what lined up and what did not,
    and decides. Nothing is struck, for the reason `_note_selfie` gives.
    """
    pair = str(answer.get("pair") or "")
    kind = str(answer.get("fraud_kind") or "")
    if pair != "same_photo" and kind != _IDENTITY_KIND:
        return []
    if named is None or named.same_image or named.frame_points is None:
        return []
    if named.near_copy == "same_view":
        agreement = named.frame_agreement
        return [
            f"the pixels of candidate {named.index} line up with the upload's only in part -- "
            f"{named.frame_points} points under a turn, zoom or crop, but "
            + (f"{agreement:.0%} of the picture agrees" if agreement is not None else "the rest does not")
            + ", where an edited copy agrees almost everywhere -- which reads as a second "
              "photograph of the same view, not this photograph filed twice"
        ]
    return [
        f"the pixels of candidate {named.index} were lined up against the upload's and do not "
        f"match ({named.frame_points} points), which an edited copy of one photograph would"
    ]


# --- the stored reason -----------------------------------------------------------
#
# Only the text kept on the row and shown on the screen. Nothing here reaches the
# prompt, which is load-bearing and stays as it is.

# The longest reason kept on a row.
_REASON_LIMIT = 300
# How the model's own sentence is introduced once a rule or guard has overruled
# it, so it is not read as the finding.
_OVERRULED = "The model said (overruled):"


def _clip_reason(text: Any, limit: int = _REASON_LIMIT) -> str:
    """`verdict_model.clip_reason`, at the reason column's length by default."""
    return clip_reason(text, limit)


def _with_model(lead: str, was: Any, *, overruled: bool, limit: int = _REASON_LIMIT) -> str:
    """Our sentence, then the model's, within `limit`.

    `overruled` labels the model's sentence as such: once a rule or guard has
    changed the call, that sentence no longer describes the row. The model's text
    is the part that is cut; when there is no room left for it, it is left out.
    """
    lead = str(lead or "").strip()
    was = str(was or "").strip()
    if not was:
        return _clip_reason(lead, limit)
    head = " ".join(part for part in (lead, _OVERRULED if overruled else "") if part)
    room = limit - len(head) - 1
    if room < 20:
        return _clip_reason(lead, limit)
    return f"{head} {_clip_reason(was, room)}"


@dataclass
class _Said:
    """The model's own reason and call, taken before any guard or rule touched the
    answer, and the sentences the guards and rules have written since, newest first.

    `apply_rules` takes one at the top and hands it to every guard, so the reason
    on the row always quotes the MODEL's words -- never a guard's sentence a later
    rule found in `answer["reason"]` -- and is labelled overruled only when the
    flag on the row differs from the model's. A guard called on its own takes one
    from the answer as it stands.
    """

    reason: str
    flagged: bool
    ours: List[str] = field(default_factory=list)

    @classmethod
    def of(cls, answer: Dict[str, Any]) -> "_Said":
        return cls(str(answer.get("reason") or "").strip(),
                   str(answer.get("fraud") or "") in _RANK)


def _reword(answer: Dict[str, Any], said: _Said, lead: str, *, replace: bool = False) -> None:
    """Our sentence first, the model's own sentence last. Mutates `answer`.

    `replace` drops the sentences written before: a raise from a clean row makes
    what a strike said ("no rule takes the model's call") stale. The verdict is a
    flag and a reason, so "overruled" means the flag now differs from the model's.
    """
    if replace:
        said.ours.clear()
    said.ours.insert(0, str(lead or "").strip())
    flagged = str(answer.get("fraud") or "") in _RANK
    answer["reason"] = _with_model(" ".join(one for one in said.ours if one), said.reason,
                                   overruled=flagged != said.flagged)


def _raise_without_construction(
    answer: Dict[str, Any], brief: Brief, settings=None, said: Optional[_Said] = None,
) -> List[str]:
    """No building work in the picture is a finding. Mutates `answer`.

    An IHB OWNER is one house going up. A visit photograph filed against one that
    the questionnaire read as having no construction in it -- a shop counter, an
    office, a person against a blank wall -- is not "nothing wrong": it is a
    photograph that does not show what the visit says it shows. So the pair is
    raised to `suspected` whatever the cosine did, and the reason says which
    reading carried it.

    **Only ever raises.** A `fraud` the model reached on its own stands, with the
    kind it gave. This is a floor under the fraud call, not a replacement for it.

    **A missing reading is not a negative one.** `construction_present` null, or
    no questionnaire at all, means the question was never reached -- 40 of the
    332 verdicts stored when this was written -- and those are left alone and
    said out loud in `gaps`. Flagging them would make "we did not look"
    indistinguishable from "we looked and there was nothing there", which is the
    one confusion this whole schema exists to prevent.

    Returns the sentences for `gaps`: empty when construction was seen, one when
    it could not be established.
    """
    said = said or _Said.of(answer)
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    if not bool(settings.suspect_without_construction):
        return []

    fields = brief.upload.fields or {}
    if not fields or "construction_present" not in fields:
        return [
            "whether there is any building work in this photograph was never read, so the "
            "absence of construction could not be weighed either way"
        ]
    seen = fields.get("construction_present")
    if seen is None:
        return [
            "the questionnaire did not answer whether there is building work in this "
            "photograph, so its absence is not counted against the visit"
        ]
    if seen:
        return []

    # Raised, not set: `fraud` outranks `suspected` and the model may have got
    # there on stronger evidence than this.
    raised = str(answer.get("fraud") or "") not in ("fraud", "suspected")
    if raised:
        answer["fraud"] = "suspected"
        if not str(answer.get("fraud_kind") or "").strip() or answer.get("fraud_kind") == "none":
            # The nearest of the kinds the schema offers: the photograph is not of
            # the thing the visit claims. It is not a reuse and not a wrong place.
            answer["fraud_kind"] = "staged_or_unrelated"
    # A deterministic reading, so the confidence is not invented -- but it is
    # confidence that the picture shows no building work, not that somebody lied,
    # so it does not go above the halfway mark on its own.
    try:
        existing = float(answer.get("fraud_confidence") or 0.0)
    except (TypeError, ValueError):
        existing = 0.0
    answer["fraud_confidence"] = max(existing, 0.5)

    subject = str(fields.get("primary_subject") or "").strip() or "nothing identifiable"
    note = (
        f"The questionnaire read no building work in this photograph "
        f"(primary_subject: {subject}), and the visit is filed against a house being built."
    )
    # Raised off a clean row: whatever a strike wrote before no longer describes it.
    _reword(answer, said, note, replace=raised)
    return []


def _bound_identity(
    answer: Dict[str, Any], named: Optional[Candidate], brief: Brief, *,
    bar: Optional[float] = None, said: Optional[_Said] = None,
) -> List[str]:
    """Strike a reuse claim the stored readings do not support. Mutates `answer`.

    Returns the sentences for `gaps` -- empty when nothing was overruled, which is
    the ordinary outcome. A byte-identical candidate is never touched: the hash is
    the strongest evidence in the service and no cosine overturns it.

    `bar` is the number the `judge_reused` rule holds a reuse claim to; None is
    the place threshold, which is what it was before the rules.
    """
    said = said or _Said.of(answer)
    pair = str(answer.get("pair") or "")
    kind = str(answer.get("fraud_kind") or "")
    if pair != "same_photo" and kind != _IDENTITY_KIND:
        return []
    if named is not None and named.same_image:
        return []

    limit = float(brief.thresholds.get(_IDENTITY_BAR) or 0.0) if bar is None else float(bar)
    similarity = None if named is None else named.similarity
    if similarity is not None and float(similarity) >= limit:
        return []

    seen = (
        "no candidate was named to be the same photograph as it"
        if similarity is None
        else f"the two stored readings are {float(similarity):.0%} alike, below the "
             f"{limit:.0%} that two photographs of one place read, let alone one photograph "
             f"filed twice"
    )
    notes: List[str] = []
    if pair == "same_photo":
        answer["pair"] = _band_for(similarity, brief.thresholds)
        notes.append(
            f"the model answered same_photo and {seen}; the pair reads "
            f"{answer['pair']} here, which is what the number supports"
        )
    if kind == _IDENTITY_KIND:
        answer["fraud"] = "no_evidence"
        answer["fraud_kind"] = "none"
        answer["fraud_confidence"] = 0.0
        notes.append(
            f"the model called this a reused photograph and {seen}; the fraud call reads "
            f"no_evidence here, which is not a finding that the visit was sound"
        )
    if notes:
        # Labelled overruled only when the fraud call changed, not the pair word alone.
        _reword(answer, said, f"These are not one photograph filed twice: {seen}.")
    return notes


# --- one dealer: resemblance is expected, difference is the finding ----------------
#
# Every visit to one IHB owner photographs the same house, so a photograph that
# looks like the dealer's earlier ones is the visit working. The prompt still
# reads a high cosine as reuse -- deliberately left alone, see the module
# docstring -- so these two correct the answer in code, where the correction
# reaches only the case it is about.


def _spare_same_dealer(
    answer: Dict[str, Any], named: Optional[Candidate], brief: Brief,
    said: Optional[_Said] = None,
) -> List[str]:
    """Strike a reuse claim resting on resemblance to the same dealer. Mutates `answer`.

    Only when the named candidate is PROVABLY the same dealer: an unreadable
    account is not one account, and a photograph filed against two accounts is
    still the finding. A byte-identical file is never spared -- identity is not
    resemblance, and `by_identity` has already answered it.
    """
    said = said or _Said.of(answer)
    pair = str(answer.get("pair") or "")
    kind = str(answer.get("fraud_kind") or "")
    if pair != "same_photo" and kind != _IDENTITY_KIND:
        return []
    if named is None or named.same_image or named.same_dealer is not True:
        return []

    notes: List[str] = []
    if pair == "same_photo":
        answer["pair"] = "same_place"
        notes.append(
            f"the model answered same_photo against candidate {named.index}, another "
            f"photograph of this same dealer; one dealer's photographs are expected to look "
            f"alike, so the pair reads same_place here"
        )
    if kind == _IDENTITY_KIND:
        answer["fraud"] = "no_evidence"
        answer["fraud_kind"] = "none"
        answer["fraud_confidence"] = 0.0
        notes.append(
            f"the model called this a reused photograph on its resemblance to candidate "
            f"{named.index}, filed against this same dealer; only a byte-for-byte identical "
            f"file is reuse between one dealer's photographs, so the fraud call reads "
            f"no_evidence here, which is not a finding that the visit was sound"
        )
        _reword(answer, said, (
            f"Candidate {named.index} is another photograph of this same dealer, and looking "
            f"like it is expected."
        ))
    return notes


def _dealer_match(brief: Brief, rule_set: Optional[Dict[str, Any]] = None,
                  fired: Optional[List[Dict[str, Any]]] = None) -> DealerMatch:
    """The upload against every other photograph of its dealer in the brief.

    With a rule set the two bars are `different_building`'s own numbers, and the
    rule switched off is both bars at 0 -- the reading the environment's own off
    switch has always given. Without one they are the environment's. A rule that
    reads `gemini_same_building` takes Gemini's word instead: too_different when
    it said different, the two numbers reported beside it and deciding nothing.

    `fired`, when given, is the rules that fired: a reading of too_different the
    rule did not fire on -- an edited minimum the account does not meet -- is
    read as with the rule off, because the row's flag is drawn from this reading
    and must not say what the rule set does not.
    """
    similarity_bar = scene_bar = None
    gemini = False
    if rule_set is not None:
        held = verdict_rules.rule(rule_set, "different_building")
        quiet = fired is not None and not any(one.get("id") == "different_building" for one in fired)
        if held is None or not held.get("enabled", True) or quiet:
            similarity_bar = scene_bar = 0.0
        elif verdict_rules.has_condition(rule_set, "different_building", "gemini_same_building"):
            # Gemini's word decides, below; the two numbers are only reported.
            similarity_bar = scene_bar = 0.0
            gemini = True
        else:
            similarity_bar = verdict_rules.bar(rule_set, "different_building", "own_best_similarity", None)
            scene_bar = verdict_rules.bar(rule_set, "different_building", "own_best_agreement", None)
    if not brief.upload.dealer_id:
        return DealerMatch(
            note="The upload's dealer is not known, so it could not be set against a dealer's "
                 "photographs. That is missing evidence, not a finding.",
        )
    found = derive_dealer_match(
        brief.upload.fields,
        [
            (one.index, one.similarity, one.fields)
            for one in brief.candidates
            if one.same_dealer is True and not one.same_image
        ],
        similarity_bar=similarity_bar,
        scene_bar=scene_bar,
    )
    said = brief.same_building
    # Whatever Gemini answered, the photos it was shown go on the row, so the
    # screen can put them beside its answer.
    by_index = {one.index: one for one in brief.candidates}
    for index in getattr(said, "compared", None) or []:
        shown = by_index.get(index)
        if shown is not None and shown.source_url:
            found.compared.append(f"{str(shown.visit_date or '')[:10] or '?'} {shown.source_url}")
    if gemini and getattr(said, "answer", None) == "different":
        found.reading = "too_different"
        if said.compared:
            found.closest = said.compared[0]
        shown = len(said.compared) or said.photos
        reason = str(said.reason or "").strip()
        found.note = _clip_reason(
            f"Gemini set it beside this account's {shown} most recent photo(s) and says it "
            f"shows a different building" + (f": {reason}" if reason else ".")
        )
    return found


def _raise_too_different(
    answer: Dict[str, Any], brief: Brief, dealer: DealerMatch,
    said: Optional[_Said] = None,
) -> List[str]:
    """A photograph unlike all of its dealer's photographs is suspected. Mutates `answer`.

    **Only ever raises**, like `_raise_without_construction`: a fraud call the
    model reached on its own stands, with its kind. When the model named no
    candidate, the dealer's closest photograph is named, so the verdict is filed
    against that pair rather than against no row at all.
    """
    said = said or _Said.of(answer)
    if dealer.reading != "too_different":
        return []

    raised = str(answer.get("fraud") or "") not in ("fraud", "suspected")
    if raised:
        answer["fraud"] = "suspected"
        if not str(answer.get("fraud_kind") or "").strip() or answer.get("fraud_kind") == "none":
            answer["fraud_kind"] = "wrong_place"
    try:
        existing = float(answer.get("fraud_confidence") or 0.0)
    except (TypeError, ValueError):
        existing = 0.0
    # Two measured signals, not a sighting: see the table over
    # `scene_verdict.derive_dealer_match`. Not above halfway on its own.
    answer["fraud_confidence"] = max(existing, 0.5)
    if _named(brief, answer.get("candidate")) is None and dealer.closest is not None:
        answer["candidate"] = dealer.closest

    # Raised off a clean row, the model's sentence said nothing was wrong: it is
    # quoted as overruled, and whatever a strike wrote before is dropped.
    _reword(answer, said, str(dealer.note or "").strip(), replace=raised)
    return []


# --- the rules ---------------------------------------------------------------------
#
# What the guards above do is what the rule set in force says. `apply_rules` is
# the one place an answer meets it: the two reuse guards run with the numbers
# `judge_reused` holds them to, the facts are read, the rules are evaluated, a
# judge's call no rule takes is struck, and every other rule that flagged raises
# the verdict -- the two raises above for their own rules, one plain raise for
# the rest. Nothing here lowers a call a rule took.
#
# The facts are read AFTER the two reuse guards. A reuse claim the bar strikes is
# then no longer a reuse claim, and what the judge said besides it -- a wrong
# date, a wrong place -- is read as the call it is, which is how it stood before
# the rules.

_RANK = {"fraud": 2, "suspected": 1}

# The kinds a rule may write onto a verdict: the judge's own vocabulary.
_KINDS = tuple(kind for kind in FRAUD_KINDS if kind and kind != "none")


def in_force(rule_set: Dict[str, Any], settings=None) -> Dict[str, Any]:
    """The rule set with the environment's two off switches applied.

    `DEALER_MISMATCH_SIMILARITY` or `DEALER_MISMATCH_SCENE_AGREEMENT` at 0, and
    `SUSPECT_WITHOUT_CONSTRUCTION` off, are older than the rules and still switch
    their rule off, so an install that set them sees no change. Changing a rule
    is done in the console; these only ever turn one off.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    off = []
    if not bool(settings.suspect_without_construction):
        off.append("no_building_work")
    try:
        bars = (float(settings.dealer_mismatch_similarity),
                float(settings.dealer_mismatch_scene_agreement))
    except (TypeError, ValueError):
        bars = (0.75, 0.70)
    if min(bars) <= 0:
        off.append("different_building")
    live = [rule_id for rule_id in off
            if (verdict_rules.rule(rule_set, rule_id) or {"enabled": False}).get("enabled", True)]
    if not live:
        return rule_set
    copied = copy.deepcopy(rule_set)
    for rule_id in live:
        verdict_rules.rule(copied, rule_id)["enabled"] = False
    return copied


def _rules_of(brief: Brief, settings=None) -> Dict[str, Any]:
    """The rule set this brief is judged under. The starting rules when no caller set one."""
    if brief.rule_set is not None:
        return brief.rule_set
    return in_force(verdict_rules.STARTING_RULE_SET, settings)


def _ai_shape(image_id: str, settings=None) -> bool:
    """Whether the tamper check found an AI tool's picture shape. Never raises.

    Read off the row the check wrote at intake. A row that cannot be read is
    read as no finding, on the house rule that a lookup never costs a verdict.
    """
    if not image_id:
        return False
    try:
        from app.core.record_db import record_db_enabled

        if not record_db_enabled(settings):
            return False
        from app.core.tamper_record import get_tamper_record_store

        row = get_tamper_record_store().latest(image_id)
    except Exception as exc:  # noqa: BLE001 -- the verdict must not fail on it
        logger.warning("Could not read the tamper check for %s: %s", image_id, exc)
        return False
    return bool(row) and "ai_shape" in (row.get("flags") or [])


def _door_selfie(image_id: str, settings=None) -> bool:
    """Whether the front door's latest reading of this photo called it a selfie. Never raises."""
    if not image_id:
        return False
    try:
        from app.core.record_db import record_db_enabled

        if not record_db_enabled(settings):
            return False
        from app.core.intake_record import get_intake_record_store

        rows = get_intake_record_store().history(image_id)
    except Exception as exc:  # noqa: BLE001 -- the verdict must not fail on it
        logger.warning("Could not read the front door's answer for %s: %s", image_id, exc)
        return False
    return bool(rows) and str(rows[-1].get("selfie_framing") or "") == "selfie"


def _reads(rule_set: Dict[str, Any], fact: str) -> bool:
    """Whether any rule switched on tests this fact."""
    return any(
        one.get("enabled", True) and any(c.get("fact") == fact for c in one.get("when") or [])
        for one in (rule_set or {}).get("rules") or []
    )


def _enabled(rule_set: Dict[str, Any], rule_id: str) -> bool:
    held = verdict_rules.rule(rule_set, rule_id)
    return held is not None and bool(held.get("enabled", True))


def _strike_unaccepted(
    answer: Dict[str, Any], rule_set: Dict[str, Any], fired: List[Dict[str, Any]],
    said: Optional[_Said] = None,
) -> List[str]:
    """Strike a fraud or suspected call that no rule in force takes. Mutates `answer`."""
    said = said or _Said.of(answer)
    call = str(answer.get("fraud") or "")
    if call not in _RANK:
        return []
    takes = {one.get("id") for one in (rule_set or {}).get("rules") or []
             if one.get("outcome") == "judge"}
    if any(one.get("id") in takes for one in fired):
        return []
    kind = str(answer.get("fraud_kind") or "none")
    answer["fraud"] = "no_evidence"
    answer["fraud_kind"] = "none"
    answer["fraud_confidence"] = 0.0
    _reword(answer, said, "No rule in force takes the model's call.")
    return [
        f"the model answered {call} ({kind}), and no rule in force takes that call; the fraud "
        f"call reads no_evidence here, which is not a finding that the visit was sound"
    ]


def _raise_for(answer: Dict[str, Any], brief: Brief, one: Dict[str, Any],
               rule_set: Dict[str, Any], said: Optional[_Said] = None) -> None:
    """Raise the verdict to one fired rule's outcome. Mutates `answer`. Only ever raises."""
    said = said or _Said.of(answer)
    word = one.get("outcome")
    if word not in _RANK:
        return
    was_flagged = str(answer.get("fraud") or "") in _RANK
    if _RANK[word] > _RANK.get(str(answer.get("fraud") or ""), 0):
        answer["fraud"] = word
    kind = str(answer.get("fraud_kind") or "").strip()
    if (not kind or kind == "none") and one.get("kind") in _KINDS:
        answer["fraud_kind"] = one.get("kind")
    try:
        existing = float(answer.get("fraud_confidence") or 0.0)
    except (TypeError, ValueError):
        existing = 0.0
    # A rule is a reading, not a sighting: not above halfway on its own.
    answer["fraud_confidence"] = max(existing, 0.5)
    if _named(brief, answer.get("candidate")) is None:
        whole = verdict_rules.rule(rule_set, one.get("id")) or {}
        for condition in whole.get("when") or []:
            index = verdict_facts.source(brief, condition.get("fact"))
            if index is not None:
                answer["candidate"] = index
                break
    # Raised off a clean row: what a strike wrote before is stale, and the model's
    # sentence is quoted as overruled when its call differs from the row's.
    _reword(answer, said, str(one.get("reason") or "").strip(), replace=not was_flagged)


def apply_rules(
    answer: Dict[str, Any], brief: Brief, *, judged: bool = True, settings=None,
) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any], DealerMatch]:
    """Read the rule set in force over one answer. Mutates `answer`.

    `judged` false is the verdict the rules give alone, when the judge was not
    asked or did not answer: `answer` starts clean and only a rule raises it.

    Returns the sentences for `gaps`, the rules that fired, the facts they read,
    and the dealer reading `derive` writes beside the verdict.
    """
    rule_set = _rules_of(brief, settings)
    notes: List[str] = []
    # The model's own reason and call, before anything below rewrites them: every
    # guard quotes these, never a sentence an earlier guard left in the answer.
    said = _Said.of(answer)
    if judged:
        named = _named(brief, answer.get("candidate"))
        # `judge_reused`'s own conditions at work, with its own numbers. A rule
        # edited to drop one simply stops that guard.
        if verdict_rules.has_condition(rule_set, "judge_reused", "judge_similarity"):
            notes += _bound_identity(
                answer, named, brief,
                bar=verdict_rules.bar(rule_set, "judge_reused", "judge_similarity", None),
                said=said,
            )
        # Resemblance to the SAME dealer's photographs is expected, not reuse.
        if verdict_rules.has_condition(rule_set, "judge_reused", "judge_same_account"):
            notes += _spare_same_dealer(answer, named, brief, said=said)
        # After the strikes: what is worth saying about a reuse claim depends on
        # whether the claim survived.
        notes += _note_selfie(answer, named, brief)
        notes += _note_pixels(answer, named, brief)

    facts = verdict_facts.collect(brief, answer if judged else None, ai_shape=brief.ai_shape,
                                  door_selfie=brief.door_selfie)
    fired = verdict_rules.evaluate(rule_set, facts)
    ids = {one.get("id") for one in fired}
    model_call = str(answer.get("fraud") or "")
    if judged:
        notes += _strike_unaccepted(answer, rule_set, fired, said=said)
    # The model's flag survived the strike: the photo it named is its evidence.
    stands = judged and model_call in _RANK and str(answer.get("fraud") or "") == model_call

    # The raises, last, because they only raise. The two with sentences of their
    # own first, as before the rules; then every other rule that flagged, last
    # rule first so the first rule's reason leads.
    handled = {"no_building_work"}
    if _enabled(rule_set, "no_building_work") and (
        "no_building_work" in ids or facts.get("building_work") != "no"
    ):
        # Also says out loud when the question was never answered.
        notes += _raise_without_construction(answer, brief, settings, said=said)
    dealer = _dealer_match(brief, rule_set, fired)
    if "different_building" in ids and dealer.reading == "too_different":
        notes += _raise_too_different(answer, brief, dealer, said=said)
        handled.add("different_building")
    takes = {one.get("id") for one in rule_set.get("rules") or [] if one.get("outcome") == "judge"}
    for one in reversed(fired):
        if one.get("id") in handled or one.get("id") in takes:
            continue
        _raise_for(answer, brief, one, rule_set, said=said)
    if not stands:
        _point_at_rule_evidence(answer, brief, rule_set, fired, takes)
    return notes, fired, facts, dealer


def _point_at_rule_evidence(answer: Dict[str, Any], brief: Brief, rule_set: Dict[str, Any],
                            fired: List[Dict[str, Any]], takes: set) -> None:
    """Name the photo the leading fired rule read, when the rules carry the flag.

    The pair shown is `answer["candidate"]`. When the model's own call was struck,
    the photo it named is no longer evidence for anything, and a flag a rule
    raised must sit beside the photo its reason is about (stage f109c0af: a 0.65
    photo shown under "lines up with ... another account", which was a 0.83 one).
    Rules about the upload alone name no photo and change nothing. Mutates `answer`.
    """
    for one in fired:
        if one.get("id") in takes or one.get("outcome") not in _RANK:
            continue
        whole = verdict_rules.rule(rule_set, one.get("id")) or {}
        for condition in whole.get("when") or []:
            index = verdict_facts.source(brief, condition.get("fact"))
            if index is not None:
                answer["candidate"] = index
                return


def _unasked(brief: Brief, reason: str, settings=None, *, failed: bool = False) -> Judgement:
    """The verdict when the judge was not asked, or did not answer.

    The rules that read only the photograph and the copies still run. When one
    of them flags, that is the verdict, answered by the rules alone and saying
    so; when none does, the judgement is `unavailable` as it always was, with
    any notes and the facts attached.
    """
    answer: Dict[str, Any] = {
        "candidate": None, "pair": "indeterminate", "fraud": "no_evidence",
        "fraud_kind": "none", "fraud_confidence": 0.0, "reason": "",
    }
    notes, fired, facts, dealer = apply_rules(answer, brief, judged=False, settings=settings)
    if not verdict_rules.worst(fired):
        found = unavailable(reason, brief)
        found.rules, found.facts, found.rule_version = fired, facts, brief.rule_version
        found.failed = failed
        return found

    named = _named(brief, answer.get("candidate"))
    if named is not None:
        answer["pair"] = _band_for(named.similarity, brief.thresholds)
    said = str(answer.get("reason") or "").strip()
    derived = derive(
        brief.upload.fields,
        named.fields if named else {},
        left_date=brief.upload.visit_date,
        right_date=named.visit_date if named else None,
        pair=answer.get("pair"),
        reason=said,
        distance_m=named.distance_m if named else None,
        similarity=named.similarity if named else None,
        dealer=dealer,
    )
    judgement = Judgement(
        answered=True,
        fields=merge(answer, derived),
        model="rules",
        usage=Usage(estimated=False),
        cost_usd=0.0,
        gaps=list(brief.gaps),
        neighbours_read=len(brief.candidates),
        candidate=named.index if named else None,
        dropped_unread=brief.dropped_unread,
        rules=fired,
        facts=facts,
        rule_version=brief.rule_version,
        failed=failed,
    )
    lead = "the AI judge did not answer" if failed else "the AI judge was not asked"
    judgement.gaps.append(f"{lead}: {reason.rstrip('.')}; this verdict is the rules' alone")
    judgement.gaps.extend(notes)
    return judgement


def flagging_rules(judgement: Optional[Judgement]) -> str:
    """The names of the rules that flagged a verdict, for a sentence. Blank for none."""
    names = [str(one.get("name") or one.get("id") or "")
             for one in getattr(judgement, "rules", None) or []
             if one.get("outcome") in _RANK]
    return ", ".join(name for name in names if name)


def _log(judgement: Judgement, brief: Brief, settings=None) -> None:
    """Write the verdict to `image_verdicts`. Never fatal: a log is never worth an answer."""
    try:
        from app.core.record_db import record_db_enabled

        if not record_db_enabled(settings):
            return
        from app.core.verdict_record import get_verdict_record_store, to_row

        get_verdict_record_store().save(to_row(judgement, brief))
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        logger.warning("Could not log the verdict on %s: %s",
                       brief.upload.image_id or brief.upload.source_url, exc)


# --- the client ------------------------------------------------------------------


class GeminiJudgeClient(GeminiHTTPClient):
    """One `generateContent` per upload, against the six-field ask.

    Deliberately a sibling of `GeminiVisionClient` rather than a method on it.
    They ask different questions of different inputs with different schemas, and
    the one thing they share -- the retry policy and the sanitised errors -- is
    already shared, in `GeminiHTTPClient`.
    """

    def __init__(self, settings=None):
        if settings is None:
            from app.config import get_settings

            settings = get_settings()
        super().__init__(settings.judge_model or settings.gemini_vision_model)
        self.prompt = PROMPT
        # Built fresh, for the reason GeminiVisionClient gives: `_drop_array_bounds`
        # edits it in place and the module-level copy is read elsewhere.
        from app.core.image_fields import schema_for

        self.schema = schema_for(ASKED_FIELDS)
        self.temperature = float(settings.judge_temperature)
        self.max_output_tokens = int(settings.judge_max_output_tokens)
        self.thinking = _thinking_config(str(settings.judge_thinking))
        self.retry_temperatures = _ladder(str(settings.judge_retry_temperatures))

    async def judge(self, brief: Brief) -> Judgement:
        """Ask, retrying hotter only if the answer truncated.

        The same ladder `GeminiVisionClient.analyse_image` climbs and for the same
        measured reason: greedy decoding at temperature 0 can fall into a
        repetition loop inside a free-text field, and a hotter retry is the one
        thing known to break it. Everything else -- a 400, a block, an
        unreachable host -- is final, because asking again at 0.5 will not fix it.
        """
        started = time.perf_counter()
        spent: List[Dict[str, Any]] = []
        cut_off: Optional[Dict[str, Any]] = None
        ladder = [self.temperature, *self.retry_temperatures]

        for attempt, temperature in enumerate(ladder):
            body = None
            try:
                body = await self._call(brief, temperature)
                return self._parse(body, brief, temperature, spent, started)
            except GeminiAPIError as exc:
                if exc.usage:
                    spent.append(exc.usage)
                if exc.status_code == 400 and self._drop_array_bounds():
                    # Guarded, unlike before: a second 400 here used to escape
                    # `judge()` entirely and skip the salvage below, turning one
                    # recoverable schema complaint into a lost verdict.
                    try:
                        body = await self._call(brief, temperature)
                        return self._parse(body, brief, temperature, spent, started)
                    except GeminiAPIError as retried:
                        if retried.usage:
                            spent.append(retried.usage)
                        exc = retried
                if "MAX_TOKENS" not in str(exc):
                    exc.usage = _sum_usage(spent)
                    raise
                # Kept only if this rung actually produced a body. A later rung
                # failing some other way must not discard an earlier salvageable
                # one.
                cut_off = body or cut_off
                if attempt < len(ladder) - 1:
                    logger.warning(
                        "Judgement truncated at temperature %s; retrying hotter", temperature
                    )

        salvaged = self._salvage(cut_off, brief, ladder[-1], spent, started)
        if salvaged is not None:
            return salvaged
        raise GeminiAPIError(
            f"The judge model '{self.model}' truncated at every temperature and nothing "
            f"could be salvaged",
            usage=_sum_usage(spent),
        )

    def _drop_array_bounds(self) -> bool:
        """Strip `maxItems` and say whether anything changed. See the vision client."""
        properties = self.schema.get("properties", {})
        dropped = [
            name for name, node in properties.items() if node.pop("maxItems", None) is not None
        ]
        if dropped:
            logger.warning(
                "The judge model '%s' rejected the schema; retrying without maxItems on %d "
                "array(s)", self.model, len(dropped),
            )
        return bool(dropped)

    async def _call(self, brief: Brief, temperature: float) -> Dict[str, Any]:
        generation_config: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseSchema": self.schema,
            # One upload, one answer, every time. A sampled judgement cannot be
            # compared with the band it disagreed with, which is the whole
            # instrument for telling whether this layer is any good.
            "temperature": temperature,
            "maxOutputTokens": self.max_output_tokens,
        }
        if self.thinking is not None:
            generation_config["thinkingConfig"] = self.thinking

        # The evidence first, then the photographs it names (when JUDGE_IMAGES
        # is set), each under the label its text block carries, then the
        # instruction that says how to answer -- which is where an instruction
        # following a long body of evidence belongs.
        parts = [{"text": _labelled(brief)}]
        for label, data in brief.images:
            parts.append({"text": label})
            parts.append({"inlineData": {"mimeType": "image/jpeg",
                                         "data": base64.b64encode(data).decode("ascii")}})
        parts.append({"text": self.prompt})
        return await self.post("generateContent", {
            "contents": [{"parts": parts}],
            "generationConfig": generation_config,
        })

    def _parse(
        self,
        body: Dict[str, Any],
        brief: Brief,
        temperature: float,
        wasted: List[Dict[str, Any]],
        started: float,
    ) -> Judgement:
        usage = body.get("usageMetadata") or {}
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"The judge model '{self.model}' returned nothing ({reason})", usage=usage
            )
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"The judge model '{self.model}' returned no text part "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            )
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            raise GeminiAPIError(
                f"The judge model '{self.model}' returned malformed JSON "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            ) from None
        if not isinstance(parsed, dict):
            raise GeminiAPIError(
                f"The judge model '{self.model}' did not return an object", usage=usage
            )
        return self._build(parsed, brief, temperature,
                           _sum_usage([*wasted, usage]), started, truncated=False)

    def _salvage(
        self,
        body: Optional[Dict[str, Any]],
        brief: Brief,
        temperature: float,
        spent: List[Dict[str, Any]],
        started: float,
    ) -> Optional[Judgement]:
        """Recover the complete fields from a judgement cut off mid-write.

        The fields are written in `propertyOrdering`, and the order was chosen so
        the decisions come before the prose: an answer that died inside `reason`
        still carries the candidate number, the pair verdict and the whole fraud
        block. What is lost is the sentence.
        """
        if not body:
            return None
        candidate = (body.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        answer = salvage_json(text or "")
        if answer is None:
            return None
        logger.warning(
            "Judgement truncated at every temperature; salvaged %d of %d fields",
            len(answer), len(ASKED),
        )
        return self._build(answer, brief, temperature, _sum_usage(spent), started,
                           truncated=True)

    def _build(
        self,
        answer: Dict[str, Any],
        brief: Brief,
        temperature: float,
        usage: Dict[str, Any],
        started: float,
        *,
        truncated: bool,
    ) -> Judgement:
        problems = validate_asked(answer)
        spent = from_usage_metadata(usage)
        if problems:
            logger.info(
                "The judgement had %d off-schema field(s): %s",
                len(problems), "; ".join(problems[:5]),
            )

        # Before anything reads the answer: the rule set in force strikes what
        # no rule takes and raises what a rule flagged. `answer` is what `merge`
        # writes to the row, so this has to happen here and not on the way out.
        overruled, fired, facts, dealer = apply_rules(answer, brief)
        # A raise may have named the photograph its rule is about as the pair, so
        # the verdict is filed against a row that exists.
        named = _named(brief, answer.get("candidate"))
        reason = str(answer.get("reason") or "").strip()
        derived = derive(
            brief.upload.fields,
            named.fields if named else {},
            left_date=brief.upload.visit_date,
            right_date=named.visit_date if named else None,
            pair=answer.get("pair"),
            reason=reason,
            distance_m=named.distance_m if named else None,
            similarity=named.similarity if named else None,
            dealer=dealer,
        )
        judgement = Judgement(
            answered=True,
            fields=merge(answer, derived),
            model=self.model,
            usage=spent,
            cost_usd=spent.cost_usd(),
            elapsed_ms=_ms(started),
            temperature=temperature,
            truncated=truncated,
            schema_problems=problems,
            gaps=list(brief.gaps),
            neighbours_read=len(brief.candidates),
            candidate=named.index if named else None,
            dropped_unread=brief.dropped_unread,
            rules=fired,
            facts=facts,
            rule_version=brief.rule_version,
        )
        judgement.gaps.extend(overruled)
        if truncated:
            # A salvaged row is real but short: the fields after the cut are null
            # because they were never written, not because they were answered
            # null, and a reviewer must not read the second into the first.
            judgement.gaps.append(
                "the judgement was cut off by the output cap; the fields after the cut are "
                "blank because they were never written, not because they were answered blank"
            )
        # A decision field the model failed to give is worse than a missing
        # sentence, so it is named rather than left to `coerce`'s fallback. Only
        # the ones the model was actually asked for: a derived field is never
        # absent, and reporting it here would be reporting `scene_verdict` for
        # something it did answer.
        blank = [name for name in DECISION_FIELDS if name in ASKED and name not in answer]
        if blank:
            judgement.gaps.append(
                "the model did not answer " + ", ".join(blank)
                + "; those read indeterminate here because nothing was said, "
                  "not because nothing could be told"
            )
        if named is None and answer.get("candidate") is not None:
            judgement.gaps.append(
                f"the model named candidate {answer.get('candidate')}, which is not one of "
                f"the {len(brief.candidates)} it was shown; the verdict is recorded without "
                f"a named pair"
            )
        return judgement


def _named(brief: Brief, index: Any) -> Optional[Candidate]:
    """The candidate the model pointed at, or None. Never raises on a bad number."""
    try:
        wanted = int(index)
    except (TypeError, ValueError):
        return None
    return next((one for one in brief.candidates if one.index == wanted), None)


def _labelled(brief: Brief) -> str:
    return "THE EVIDENCE\n\n" + brief.render()


def _thinking_config(setting: str) -> Optional[Dict[str, Any]]:
    """Map one setting onto whichever thinking field the model understands.

    Identical to `vision_client._thinking_config`, and duplicated rather than
    imported so the judge does not import the probe: they are two independent
    asks and a circular dependency between them would be the first thing a
    refactor of either tripped over. Gemini 2.5 takes `thinkingBudget`, 3.x
    replaced it with `thinkingLevel`, and the old field is a flat 400 on the new
    models.
    """
    value = (setting or "").strip()
    if not value:
        return None
    try:
        return {"thinkingBudget": int(value)}
    except ValueError:
        return {"thinkingLevel": value.upper()}


def _ladder(setting: str) -> List[float]:
    rungs: List[float] = []
    for part in (setting or "").split(","):
        try:
            rungs.append(float(part.strip()))
        except ValueError:
            continue
    return rungs


_USAGE_KEYS = (
    "promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount", "totalTokenCount",
)


def _sum_usage(reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Add several `usageMetadata` blocks. One upload, several attempts, all billed."""
    blocks = [report for report in reports if report]
    if not blocks:
        return {}
    if len(blocks) == 1:
        return blocks[0]
    summed = {key: sum(int(block.get(key) or 0) for block in blocks) for key in _USAGE_KEYS}
    # The mark that says which provider billed the counts. Without it a sum of
    # Claude attempts reads as Gemini and is priced at Gemini's rates.
    provider = blocks[0].get("provider")
    if provider and all(block.get("provider") == provider for block in blocks):
        summed["provider"] = provider
    return summed


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 3)


_judge: Optional[GeminiJudgeClient] = None


def get_judge_client() -> GeminiJudgeClient:
    global _judge
    if _judge is None:
        _judge = GeminiJudgeClient()
    return _judge


def reset_judge_client() -> None:
    """Drop the cached client. Used by tests and on config change."""
    global _judge
    _judge = None


# --- the orchestrator ------------------------------------------------------------
#
# What one upload runs, in order:
#
#   1. is the layer even on.
#   2. the identity check. Free, and it answers the commonest finding outright.
#   3. the quality gate. An upload the questionnaire called unusable is refused
#      rather than judged -- the gate acts at ingest and at /match, and this was
#      the one place it observed and did nothing.
#   4. the ceiling. Before anything is sent, because a request in flight cannot
#      be recalled.
#   5. one generateContent.
#
# Only step 5 spends, and it is the only one whose failure is reported as "no
# judgement" rather than as an error.


def worst_case_cost(settings=None, candidates: int = 1) -> float:
    """What one judgement could cost if the answer ran to the cap.

    Checked before the call rather than after, which is `app/core/budget.py`'s
    whole argument: a request already in flight cannot be recalled. The input
    side is the measured shape of this prompt -- about 1,200 tokens of
    instruction, and about 460 per photograph for its rendered questionnaire and
    its match block -- and the output side is the cap, times the rungs of the
    temperature ladder, because a truncated answer is billed in full and then
    asked again.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    rungs = 1 + len(_ladder(str(settings.judge_retry_temperatures)))
    sides = 1 + max(0, int(candidates))
    per_call_input = _TOKENS_PROMPT + sides * (
        _TOKENS_PER_QUESTIONNAIRE + _TOKENS_PER_MATCH_BLOCK
    )
    shown = min(max(0, int(settings.judge_images or 0)), max(0, int(candidates)))
    if shown:
        per_call_input += _TOKENS_PER_IMAGE * (1 + shown)
    model = settings.judge_model or settings.gemini_vision_model
    return usage_for(
        model,
        per_call_input * rungs,
        reserved_output_tokens(model, settings.judge_max_output_tokens) * rungs,
        estimated=True,
    ).cost_usd(settings)


async def judge_upload(
    found: CandidateSet,
    *,
    max_cost: Optional[float] = None,
    settings=None,
    client=None,
) -> Judgement:
    """Layer three over one upload and everything picked to set against it.

    Never raises. Every failure comes back as `answered: false` with the reason,
    because the comparisons in hand are real answers already: the cosines
    happened, the bands were computed, and losing the judgement must not lose
    them. A caller that wants the exception can call `GeminiJudgeClient.judge`.

    **The rule set in force decides.** It is read once here; the copy rules
    settle what they can, the judge is asked about the rest, and the rules are
    applied to its answer. When the judge is not asked or does not answer, a
    rule that reads only the photograph can still flag it. Every verdict is
    logged to `image_verdicts` with its facts and the rules that fired.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()

    brief = build_brief(found, settings)

    if not judge_enabled(settings):
        return unavailable(
            "JUDGE_ENABLED is off (or no GEMINI_API_KEY is set), so the verdict is the "
            "similarity read against the three fixed bars, as it was before layer three.",
            brief,
        )

    # A store that could not be read hands back the starting rules and one
    # sentence. The sentence goes on the verdict and never into the brief,
    # whose wording is load-bearing. The record-database reads and the log write
    # run on a thread: a pool wait must not stall the event loop.
    rule_set, version, store_gap = await asyncio.to_thread(active_rule_set, settings)
    brief.rule_set = in_force(rule_set, settings)
    brief.rule_version = version
    # Read only when a live rule asks: parked, the AI check costs no lookup.
    if _reads(brief.rule_set, "ai_shape"):
        brief.ai_shape = await asyncio.to_thread(_ai_shape, brief.upload.image_id, settings)
    if _reads(brief.rule_set, "door_selfie"):
        brief.door_selfie = await asyncio.to_thread(
            _door_selfie, brief.upload.image_id, settings)

    judgement = await _decide(brief, max_cost=max_cost, settings=settings, client=client)
    judgement.rule_version = version
    if store_gap:
        judgement.gaps.append(store_gap)
    _bill_same_building(judgement, brief, settings)
    await asyncio.to_thread(_log, judgement, brief, settings)
    return judgement


def judge_free(found: CandidateSet, *, settings=None) -> Optional[Judgement]:
    """Only the free answer: what the copy rules settle, with no model call at all.

    For a caller whose cost ceiling refuses the paid verdict. `_decide` settles
    identity before any ceiling and so does this; the rest of `_decide` (the
    building check, the judge) is never reached. None when no copy settles it.
    Never raises.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    try:
        brief = build_brief(found, settings)
        rule_set, version, store_gap = active_rule_set(settings)
        brief.rule_set = in_force(rule_set, settings)
        brief.rule_version = version
        if _reads(brief.rule_set, "ai_shape"):
            brief.ai_shape = _ai_shape(brief.upload.image_id, settings)
        if _reads(brief.rule_set, "door_selfie"):
            brief.door_selfie = _door_selfie(brief.upload.image_id, settings)
        settled = by_identity(brief, settings, rule_set=brief.rule_set)
        if settled is None:
            return None
        settled.rule_version = version
        if store_gap:
            settled.gaps.append(store_gap)
        _log(settled, brief, settings)
        return settled
    except Exception as exc:  # noqa: BLE001 -- the free path must not end the check
        logger.warning("The free copy check failed: %s", exc)
        return None


async def _ask_same_building(brief: Brief, settings) -> None:
    """Gemini's word on the building, when a rule switched on reads it. Never raises."""
    if not _reads(_rules_of(brief, settings), "gemini_same_building"):
        return
    from app.core import same_building

    try:
        brief.same_building = await same_building.ask(brief, settings)
    except Exception as exc:  # noqa: BLE001 -- the verdict must not fail on it
        logger.warning("The building check failed on %s: %s",
                       brief.upload.image_id or brief.upload.source_url, exc)
        return
    said = brief.same_building
    if said.answer != "not_asked":
        logger.info("Building check on %s: %s against %d photo(s) -- %s",
                    brief.upload.image_id or brief.upload.source_url, said.answer, said.photos,
                    said.reason or said.error)


def _bill_same_building(judgement: Judgement, brief: Brief, settings) -> None:
    """Add the building check's call to the verdict's usage and cost, and say when it failed."""
    said = brief.same_building
    if said is None:
        return
    if said.prompt_tokens or said.output_tokens or said.thought_tokens:
        judgement.usage = judgement.usage + said.usage()
        judgement.cost_usd = round(float(judgement.cost_usd or 0.0) + said.cost_usd(settings), 8)
    if said.error:
        judgement.gaps.append(f"Gemini's building check did not answer: {said.error}"[:300])


def _shown(brief: Brief, count: int) -> List[Candidate]:
    """The candidates to show as photographs: those the copy check matched by
    their pixels first -- the match a reviewer must be able to check by eye --
    then the most similar, which are the ones the judge is likeliest to name."""
    def similarity(one: Candidate) -> float:
        return float(one.similarity) if one.similarity is not None else -1.0

    matched = sorted((one for one in brief.candidates if getattr(one, "near_copy", None)),
                     key=similarity, reverse=True)
    rest = sorted((one for one in brief.candidates if not getattr(one, "near_copy", None)),
                  key=similarity, reverse=True)
    return [*matched, *rest][:count]


async def _attach_photos(brief: Brief, settings) -> None:
    """Fetch the photographs JUDGE_IMAGES asks for onto `brief.images`. Never raises.

    The upload's first: a candidate's picture with nothing to set it beside
    answers nothing, so an upload that cannot be fetched sends none and says so
    among the gaps. A candidate that cannot be fetched is left out and named.
    """
    count = max(0, int(settings.judge_images or 0))
    if not count or not brief.candidates:
        return
    from app.core import image_fetch
    from app.core.same_building import _shrink

    px = max(64, int(settings.judge_image_px or 512))
    chosen = _shown(brief, count)

    async def one(url: str) -> Optional[bytes]:
        try:
            data, _ = await image_fetch.fetch_image(url)
            return await asyncio.to_thread(_shrink, data, px)
        except Exception as exc:  # noqa: BLE001 -- a missing picture is a gap, not a failure
            logger.info("Could not fetch %s for the judge: %s", url, exc)
            return None

    pictures = await asyncio.gather(one(brief.upload.source_url), *(one(c.source_url) for c in chosen))
    upload, rest = pictures[0], pictures[1:]
    if upload is None:
        brief.gaps.append("the upload's photograph could not be fetched, so no photograph was "
                          "shown and the judge read only the text")
        return
    brief.images = [("PHOTOGRAPH OF THE UPLOAD", upload)]
    for candidate, data in zip(chosen, rest):
        if data is None:
            brief.gaps.append(f"candidate [{candidate.index}]'s photograph could not be fetched, "
                              "so it was not shown")
            continue
        brief.images.append((f"PHOTOGRAPH OF CANDIDATE [{candidate.index}]", data))


async def _decide(brief: Brief, *, max_cost: Optional[float], settings, client) -> Judgement:
    """`judge_upload` past the switch: settle, refuse, or ask."""
    # Free, and it answers the case the product exists for. Before the ceiling,
    # because a finding that costs nothing must not be refused by a cost ceiling.
    settled = by_identity(brief, settings, rule_set=brief.rule_set)
    if settled is not None:
        logger.info(
            "Upload %s matched candidate %s %s; answered without a call",
            brief.upload.image_id or brief.upload.source_url, settled.candidate,
            "by its pixels" if settled.by_pixels else "byte-for-byte",
        )
        return settled

    if not brief.candidates:
        return _unasked(
            brief,
            "there is nothing to judge: no other photograph the corpus holds was picked by "
            "any of the four ways of looking.",
            settings,
        )

    if brief.upload.fields.get("image_usable") is False:
        return _unasked(
            brief,
            "the upload's own questionnaire recorded nothing in the picture to read, so "
            "there is no evidence to judge it on and nothing was asked.",
            settings,
        )
    # Past the free answers and the unusable picture, and before the judge's own
    # refusals: it reads the pictures, not the questionnaires.
    await _ask_same_building(brief, settings)
    if not brief.upload.read and not any(one.read for one in brief.candidates):
        return _unasked(
            brief,
            "there is nothing to judge: neither the upload nor any candidate has a stored "
            "questionnaire, so only similarities would have been in front of the model.",
            settings,
        )

    ceiling = float(max_cost if max_cost is not None else settings.judge_max_cost)
    worst = worst_case_cost(settings, candidates=len(brief.candidates))
    if ceiling > 0 and worst > ceiling:
        return _unasked(
            brief,
            f"one judgement over {len(brief.candidates)} candidate(s) could cost up to "
            f"${worst:.4f} and the ceiling for this call is ${ceiling:.4f}, so nothing was "
            f"asked. Raise it, or lower CANDIDATE_MAX.",
            settings,
        )

    await _attach_photos(brief, settings)
    try:
        judge = client or get_judge_client()
        judgement = await judge.judge(brief)
        judgement.images_sent = len(brief.images)
        return judgement
    except GeminiAPIError as exc:
        logger.warning("The judge could not answer: %s", exc)
        billed = from_usage_metadata(exc.usage)
        answer = _unasked(brief, str(exc), settings, failed=True)
        # A refused call is often a billed call. Reporting it as free would make
        # the failures look like the cheap outcome, when a runaway answer is the
        # most expensive thing this layer does.
        answer.usage = billed
        answer.cost_usd = billed.cost_usd(settings)
        if getattr(exc, "status_code", None) == 429:
            # GeminiAPIError carries no Retry-After, so the default wait.
            answer.rate_limited_s = RATE_LIMIT_DEFAULT_WAIT_S
        return answer
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("The judge failed unexpectedly")
        return _unasked(brief, f"the judgement failed: {type(exc).__name__}", settings,
                        failed=True)


async def judge_pair(
    comparison,
    *,
    max_cost: Optional[float] = None,
    settings=None,
    client=None,
    scene_store=None,
    visit_db=None,
    url_store=None,
    vector_store=None,
) -> Judgement:
    """Layer three over one hand-picked pair. What `POST /compare` calls.

    A batch of one: the left photograph is the upload and the right is its only
    candidate. The same call, the same schema and the same derivation as an
    upload with twenty candidates -- there is no second code path for the
    interactive case, because a screen and a watcher disagreeing about what a
    verdict is would be worse than either being wrong.
    """
    from starlette.concurrency import run_in_threadpool

    if settings is None:
        from app.config import get_settings

        settings = get_settings()

    if not judge_enabled(settings):
        return unavailable(
            "JUDGE_ENABLED is off (or no GEMINI_API_KEY is set), so the verdict is the "
            "similarity read against the three fixed bars, as it was before layer three."
        )

    try:
        found = await run_in_threadpool(
            _pair_set,
            comparison,
            settings,
            scene_store,
            visit_db,
            url_store,
            vector_store,
        )
    except Exception as exc:
        logger.warning("Could not assemble the evidence for a pair: %s", exc)
        return unavailable(f"the evidence could not be assembled: {type(exc).__name__}")

    return await judge_upload(found, max_cost=max_cost, settings=settings, client=client)


def _pair_set(
    comparison, settings, scene_store, visit_db, url_store, vector_store
) -> CandidateSet:
    """One `Comparison` as a one-candidate `CandidateSet`. Blocking.

    Everything it needs is already on the comparison: `compare_pair` resolved both
    image ids, read both visit rows and computed the cosine, the metres and the
    days. The only thing read here is the two questionnaires.
    """
    from app.core.candidates import Candidate as _Candidate

    upload = _Candidate(
        index=0,
        source_url=comparison.left_url,
        image_id=comparison.left_image_id or "",
        visit_date=comparison.left_visit_date,
        dealer_id=comparison.left_dealer_id or comparison.dealer_id,
        post_user=comparison.left_post_user,
    )
    other = _Candidate(
        index=1,
        source_url=comparison.right_url,
        image_id=comparison.right_image_id or "",
        buckets=["nearest_match"],
        similarity=comparison.similarity,
        distance_m=comparison.distance_m,
        days_apart=comparison.days_apart,
        same_dealer=comparison.same_dealer,
        same_user=comparison.same_user,
        same_image=bool(comparison.left_image_id)
        and comparison.left_image_id == comparison.right_image_id,
        visit_date=comparison.right_visit_date,
        dealer_id=comparison.right_dealer_id,
        post_user=comparison.right_post_user,
    )

    found = CandidateSet(upload=upload, candidates=[other])
    if scene_store is None:
        from app.core.scene_record import get_scene_record_store

        scene_store = get_scene_record_store()
    from app.core.candidates import _attach_scenes, frame_check

    _attach_scenes([other], upload, scene_store, found.gaps)
    if not other.same_image:
        # An edited copy is identity, here as on the watcher's path.
        found.candidates = frame_check(upload, found.candidates, settings, found.gaps)
    if not comparison.visits_read:
        found.gaps.append(
            "the visit table could not be read for this pair, so the dates, the accounts and "
            "the distance between the two fixes are not in front of the model"
        )
    return found

"""Side by side, saved: two photographs, one verdict, kept.

    POST   /compare              compare two links, judge them, save it, return it
    GET    /compare              the saved verdicts, newest first
    GET    /compare/{id}         one of them
    DELETE /compare/{id}         remove one
    POST   /compare/{id}/approve a reviewer's own tick or cross on it
    DELETE /compare/{id}/approve take that decision off, back to undecided

The Side by side screen could not answer its own question until now. What it
showed was each photograph's similarity to the **reference** -- and two numbers
against a third picture say nothing about each other. Two photographs both
scoring 0.88 against the dealer's own selfie can be the same picture or two
different walls of the same building. `POST /compare` scores the two against each
other, which is the comparison a reviewer is actually making.

**Three layers answer it, and the third is the one that decides.**

  1. `app/core/image_quality.py` -- the free local look at the bytes: decode,
     blur, exposure. Sub-millisecond and it costs nothing.
  2. `app/core/comparison.py` -- the cosine between the two stored vectors, and
     the three configured bars read against it. Both vectors were paid for at
     ingestion, so this is one local query and a dot product.
  3. `app/core/judgement.py` -- one `generateContent` over the two stored
     questionnaires and the match numbers between them. **No pictures are sent.**
     It answers six things -- the pair verdict, the fraud call, its kind, a
     confidence, one sentence, and which candidate drove it -- and the other
     eighteen fields on the row are derived from those same stored
     questionnaires by `app/core/scene_verdict.py` for nothing.

Layer two's band is no longer the verdict. It is still computed and still on
every row -- `band`, `band_bar` -- because it is the arithmetic baseline the
judgement is checked against, and `decided_by` says which of the two produced
`verdict`. With `JUDGE_ENABLED` off, the band decides and this endpoint behaves
exactly as it did before layer three: no download, no `generateContent`, and
`cost_usd` of zero.

**With it on, `POST /compare` spends** -- about $0.0009 for one pair, which is
two rendered questionnaires and a small answer. It used to be $0.0025, because
it re-billed both photographs as input at 258 tokens each and asked for
twenty-four fields including four free-text paragraphs. `JUDGE_MAX_COST` refuses
a call before it is made, and `judge=false` on the request skips the layer for
one press.

**And a pair of identical files costs nothing at all.** `image_id` is a hash of
the bytes, so two links resolving to one id are one photograph filed twice. That
is decided by identity, in Python, and no call is opened.

**These responses carry the finding and the processing, and nothing else.** No
image ids, no URL hashes, no vector widths, and none of the 55-field vision
questionnaire. That last exclusion changed its reason and not its rule when layer
three arrived: the questionnaire is now read in full by the model that decides,
but what belongs here is the conclusion rather than the evidence, and those
readings are already on screen in the Side by side table. See the note above
`ComparisonVerdict` in app/models/schemas.py; a test asserts it by name against
the questionnaire's own field list.
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core import cache
from app.core.approval_record import get_approval_record_store
from app.core.comparison import (
    Comparison,
    ComparisonError,
    apply_judgement,
    compare_pair,
    save_comparison,
)
from app.core.comparison_record import get_comparison_record_store
from app.core.judgement import judge_enabled, judge_pair
from app.core.dealer_search import (
    dealers_in_states,
    names_for,
    places_for,
    resolve as resolve_dealer,
    states_present,
)
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.verdict_model import FLAG_KEYS, VERDICT_FIELDS, flags_for
from app.models.schemas import (
    ComparisonJudgement,
    ComparisonThresholds,
    ComparisonVerdict,
    ComparisonVerdictsResponse,
    EmployeeCountsResponse,
    VerdictFlag,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _pct(similarity: Optional[float]) -> Optional[int]:
    return None if similarity is None else round(similarity * 100)


def _judgement_model(judgement) -> ComparisonJudgement:
    """A fresh `Judgement` as the response model.

    Built from `to_dict` rather than field by field, because that method is
    generated from `verdict_model.VERDICT_FIELDS` -- so a field added to the
    layer-three questionnaire reaches the response without an edit here, and a
    field removed from it fails loudly at the model rather than quietly at a
    screen.
    """
    if judgement is None:
        return ComparisonJudgement(
            answered=False,
            unavailable="layer three did not run for this comparison",
        )
    return ComparisonJudgement(**judgement.to_dict())


def _judgement_from_row(row: Dict[str, Any]) -> ComparisonJudgement:
    """The stored judgement, back as the response model.

    `judged` is three-state in the table and two-state here, and the mapping is
    the interesting part: NULL means layer three never ran against this row --
    every row saved before it existed -- and 0 means it ran and could not answer.
    Both are `answered: false`, and only the second has a reason to print.
    """
    judged = row.get("judged")
    if judged is None:
        return ComparisonJudgement(
            answered=False,
            unavailable="this verdict was recorded before layer three, or with it switched off",
        )
    # Every field as stored. A row saved while the stage fields were still on
    # this questionnaire carries them in columns nothing reads any more; they are
    # not lifted out, because a rung read off one pair is not the answer the Stage
    # detection screen gives for the same site.
    fields = {name: row.get(name) for name in VERDICT_FIELDS}
    return ComparisonJudgement(
        answered=bool(judged),
        unavailable=row.get("judge_unavailable") or "",
        **fields,
        structural_basis=_structural_basis(),
        model=row.get("judge_model") or "",
        cost_usd=float(row.get("judge_cost_usd") or 0.0),
        elapsed_ms=float(row.get("judge_elapsed_ms") or 0.0),
        truncated=bool(row.get("judge_truncated")),
        gaps=list(row.get("judge_gaps") or []),
        images_sent=int(row.get("judge_images_sent") or 0),
        neighbours_read=int(row.get("judge_neighbours") or 0),
        total_tokens=int(row.get("judge_tokens") or 0),
    )


def _flags(judgement: ComparisonJudgement) -> list:
    """Every reason, read off whichever judgement is in hand.

    Off the response model rather than the row or the dataclass, so a fresh
    comparison and a stored one are flagged by one call over one shape. A
    judgement that did not answer raises nothing — which is right, and is not the
    same as raising nothing after looking.
    """
    if not judgement.answered:
        return []
    return [VerdictFlag(**flag) for flag in flags_for(judgement.model_dump())]


def _structural_basis() -> str:
    """The refusal, read from the one place it is written.

    Not stored per row: it is a property of what this service will and will not
    do, and a copy on ten thousand rows is ten thousand chances for the stored
    sentence to be the old one.
    """
    from app.core.verdict_model import STRUCTURAL_CALCULATION_BASIS

    return STRUCTURAL_CALCULATION_BASIS


def _from_comparison(
    result: Comparison,
    *,
    saved: bool,
    record: Optional[Dict[str, Any]] = None,
    approval: Optional[Dict[str, Any]] = None,
) -> ComparisonVerdict:
    """A fresh comparison as the response model.

    `record` is the row as written, when it was written, so the answer carries
    the same `comparison_id` and `first_saved_at` a later `GET` will return
    rather than a value the caller has to go and look up.

    `approval` is whatever was already decided about this PAIR, not this press
    -- re-comparing two photographs re-judges them but must not silently erase
    a reviewer's earlier tick or cross, so it is read back and carried onto the
    fresh answer rather than left null.
    """
    row = record or {}
    judgement = _judgement_model(result.judgement)
    flags = _flags(judgement)
    approval = approval or {}
    return ComparisonVerdict(
        comparison_id=row.get("comparison_id") or "",
        compared_at=result.compared_at,
        first_saved_at=row.get("first_saved_at"),
        saved=saved,
        flags=flags,
        flagged=bool(flags),
        verdict=result.verdict,
        label=result.label,
        tone=result.tone,
        comparable=result.comparable,
        decided_by=result.decided_by,
        band=result.band,
        band_bar=result.band_bar,
        similarity=result.similarity,
        similarity_pct=_pct(result.similarity),
        bar=result.bar,
        thresholds=ComparisonThresholds(**result.thresholds),
        judgement=judgement,
        message=result.message,
        reasons=list(result.reasons),
        left_url=result.left_url,
        right_url=result.right_url,
        dealer_id=result.dealer_id,
        left_dealer_id=result.left_dealer_id,
        right_dealer_id=result.right_dealer_id,
        left_visit_date=result.left_visit_date,
        right_visit_date=result.right_visit_date,
        left_post_user=result.left_post_user,
        right_post_user=result.right_post_user,
        distance_m=result.distance_m,
        days_apart=result.days_apart,
        same_dealer=result.same_dealer,
        same_user=result.same_user,
        method=result.method,
        elapsed_ms=result.elapsed_ms,
        cost_usd=result.cost_usd,
        reviewer=row.get("reviewer") or None,
        note=row.get("note") or None,
        approved=approval.get("approved"),
        approved_by=approval.get("reviewer"),
        approved_at=approval.get("decided_at"),
    )



def _projects_for(rows: list) -> dict:
    """The CRM site behind each row's upload, keyed by link. Never raises.

    `image_projects` is filled by `scripts/map_image_projects.py`, so an install
    that has not run it holds no rows and every verdict simply carries no
    project. That is the honest state -- absent, not wrong -- and it must not
    take a worklist down.
    """
    try:
        from app.core.image_project import get_image_project_store

        return get_image_project_store().for_urls(
            [row.get("left_url") for row in rows if row.get("left_url")]
        )
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.debug("Could not read the image-to-project mapping: %s", exc)
        return {}


# The old way of guessing the turn, for photographs read before `upright_turn`
# existed. `image_orientation` names a direction, and a direction is what the model
# gets wrong -- it said `rotated_90ccw` for 16 of 21 photographs turned clockwise --
# so this is a first guess the screen's turn button corrects, not an answer.
_GUESSED_TURN = {"rotated_90ccw": 90, "upside_down": 180, "rotated_90cw": 270}


def _turn(found: Dict[str, Any]) -> Optional[int]:
    """Degrees clockwise to draw the filed photograph upright, or None."""
    measured = found.get("upright_turn")
    if measured is not None:
        try:
            return int(measured) % 360
        except (TypeError, ValueError):
            pass
    return _GUESSED_TURN.get(str(found.get("image_orientation") or ""))


def _orientations(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Which way round every photograph on these rows is, in one query.

    Read so the screen can turn a sideways photograph upright: about a fifth of
    the CRM's photographs are saved on their side with no EXIF tag, and the scene
    row is the only place that says so -- `upright_turn` where the photograph was
    stood upright at ingest, `image_orientation` before that. Never raises -- a
    label must not fail a list.
    """
    ids = sorted({
        str(row.get(side) or "").strip()
        for row in rows
        for side in ("left_image_id", "right_image_id")
    } - {""})
    if not ids:
        return {}
    try:
        from app.core.scene_record import get_scene_record_store

        placeholders = ", ".join(["%s"] * len(ids))
        found = get_scene_record_store().db.select(
            f"SELECT image_id, image_orientation, upright_turn FROM image_scenes "
            f"WHERE image_id IN ({placeholders})",
            ids,
        )
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.debug("Could not read the photographs' orientation: %s", exc)
        return {}
    return {
        str(one["image_id"]): {
            "orientation": str(one.get("image_orientation") or "") or None,
            "turn": _turn(one),
        }
        for one in found
    }


def _photo_ids(rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """The LEFT photograph's `image_id` for each row, keyed by comparison.

    `left_image_id` is the column, and on the watcher's path it is blank -- 180 of
    570 rows on this corpus -- so the link is the fallback: `image_urls` is keyed
    by the link and carries the id the corpus actually holds. One batched lookup
    for the rows that need it, never one per row.
    """
    found = {
        str(row.get("comparison_id") or ""): str(row.get("left_image_id") or "").strip()
        for row in rows
    }
    missing = {
        key: str(row.get("left_url") or "").strip()
        for key, row in zip(found, rows)
        if not found[key] and str(row.get("left_url") or "").strip()
    }
    if not missing:
        return {key: value for key, value in found.items() if value}
    try:
        from app.core.url_record import get_url_record_store

        by_link = get_url_record_store().image_ids_for_urls(list(set(missing.values())))
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.debug("Could not resolve the links to image ids: %s", exc)
        by_link = {}
    for key, link in missing.items():
        found[key] = str(by_link.get(link) or "")
    return {key: value for key, value in found.items() if value}


def _reviews(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """What the head office queue says about each row's photograph, in one read.

    Keyed by `comparison_id` on the way out so `_from_row` needs no second
    resolution. Two batched lookups at most: the reviews by `image_id`, and the
    objections behind whichever of them came from a challenge.

    Never raises. The queue is context beside a verdict, and a screen that cannot
    read it should still draw the verdict rather than fail.
    """
    if not rows:
        return {}
    ids = _photo_ids(rows)
    if not ids:
        return {}
    try:
        from app.core.review_record import get_review_store

        filings = get_review_store().for_filings(set(ids.values()))
        by_photo = {}
        for filing in filings:
            by_photo.setdefault(filing["image_id"], []).append(filing)
        reviews = {}
        for row in rows:
            comparison = str(row.get("comparison_id") or "")
            image_id = ids.get(comparison)
            scoped = [one for one in by_photo.get(image_id, []) if one.get("subject")]
            matching = []
            for one in scoped:
                named = str(one.get("comparison_id") or "").strip()
                source = str(one.get("source_url") or "").strip()
                if named and named != comparison:
                    continue
                if source and source != str(row.get("left_url") or "").strip():
                    continue
                if not named and not source:
                    continue
                dealer = str(row.get("left_dealer_id") or "").strip()
                day = str(row.get("left_visit_date") or "")[:10]
                if one.get("dealer_id") and dealer and one["dealer_id"] != dealer:
                    continue
                if one.get("visit_date") and day and str(one["visit_date"])[:10] != day:
                    continue
                matching.append(one)
            if len(matching) == 1:
                reviews[comparison] = matching[0]
            elif not scoped:
                legacy = [one for one in by_photo.get(image_id, []) if not one.get("subject")]
                if len(legacy) == 1:
                    reviews[comparison] = legacy[0]
            # No arbitrary choice between two filings of the same pair. Their
            # exact review items remain independently accessible by subject.

    except Exception as exc:  # noqa: BLE001 -- the queue must not fail a list
        logger.debug("Could not read the head office queue for this page: %s", exc)
        return {}
    if not reviews:
        return {}

    # The objector's own sentence, for the reviews that have one. `intake_id` is
    # on the review row precisely so this join does not have to guess.
    intake_ids = {
        str(one.get("intake_id") or "").strip()
        for one in reviews.values()
        if str(one.get("intake_id") or "").strip()
    }
    objections: Dict[str, Dict[str, Any]] = {}
    if intake_ids:
        try:
            from app.core.intake_challenge import get_intake_challenge_store

            objections = get_intake_challenge_store().for_ids(intake_ids)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not read the objections behind this page: %s", exc)

    # The review is on the photograph, which is in many pairs: it sits on the one
    # it names, or, naming none, on the photograph's most similar pair -- the rule
    # `_AWAITING_SQL` filters the worklist by, so the two cannot disagree.
    keys = {str(row.get("comparison_id") or ""): str(row.get("left_url_sha256") or "").strip()
            for row in rows}
    unnamed = [keys.get(comparison, "") for comparison, image_id in ids.items()
               if comparison in reviews
               and not str(reviews[comparison].get("comparison_id") or "").strip()]
    lead: Dict[str, str] = {}
    if unnamed:
        try:
            lead = get_comparison_record_store().lead_pairs(unnamed)
        except Exception as exc:  # noqa: BLE001 -- the queue must not fail a list
            logger.debug("Could not find the pairs these reviews sit on: %s", exc)

    answer: Dict[str, Dict[str, Any]] = {}
    for comparison, image_id in ids.items():
        review = reviews.get(comparison)
        if review is None:
            continue
        named = str(review.get("comparison_id") or "").strip()
        if comparison != (named or lead.get(keys.get(comparison, ""))):
            continue
        objection = objections.get(str(review.get("intake_id") or "").strip()) or {}
        answer[comparison] = {**review, "image_id": image_id, "objection": objection}
    return answer


# `decision` as the screen says it. NULL is the open queue and is the only one of
# the three that is work -- see `app/core/review_record.py`.
_REVIEW_STATE = {None: "awaiting", True: "approved", False: "upheld"}


def _fired_rules(rows: List[Dict[str, Any]], store=None) -> Dict[str, List[Dict[str, Any]]]:
    """The rules that fired on each row's upload, off the verdict log. One query.

    Keyed by `comparison_id`, through `_photo_ids`: `left_image_id` is blank on
    the watcher's rows, and the link is how those find their photograph.

    Decoration, so never fatal: a log that cannot be read leaves the rows without
    their rule names rather than failing the page.
    """
    if not rows or not record_db_enabled():
        return {}
    ids = _photo_ids(rows)
    if not ids:
        return {}
    try:
        from app.core.verdict_record import VerdictRecordStore, get_verdict_record_store

        # Through the list's own database when there is one: the log the
        # fraud-type filter reads is the log these come from.
        log = VerdictRecordStore(store.db) if store is not None else get_verdict_record_store()
        found = log.for_ids(set(ids.values()))
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        logger.warning("Could not read the verdict log for a page of verdicts: %s", exc)
        return {}
    return {
        comparison: [
            # `reason` is the rule's own sentence, filled in from the facts: the
            # popup's evidence for a row the older flag list has no word for.
            {key: one.get(key) for key in ("id", "name", "family", "outcome", "kind", "reason")}
            for one in found[image_id].get("rules") or []
        ]
        for comparison, image_id in ids.items()
        if image_id in found
    }


def _from_row(row: Dict[str, Any], *, approval: Optional[Dict[str, Any]] = None,
              dealer_name: Optional[str] = None,
              dealer_place: Optional[str] = None,
              project=None,
              orientations: Optional[Dict[str, Dict[str, Any]]] = None,
              review: Optional[Dict[str, Any]] = None,
              reviews: Optional[Dict[str, Dict[str, Any]]] = None,
              rules: Optional[List[Dict[str, Any]]] = None) -> ComparisonVerdict:
    """A stored row as the response model.

    Built field by field rather than by spreading the row, and that is the point:
    `left_image_id`, `right_image_id` and the two URL hashes are columns of that
    row and must not reach a screen. Spreading it would carry them the first time
    somebody added a column.

    `approval` is the matching row of `image_approvals`, when the caller has
    already read one -- `list_verdicts` reads a page of them in one query rather
    than one lookup per row.
    """
    from app.core.comparison import _LABEL, _TONE

    verdict = (row.get("verdict") or "not_comparable").strip()
    similarity = row.get("similarity")
    same_dealer = _pair_agrees(row.get("left_dealer_id"), row.get("right_dealer_id"))
    same_user = _pair_agrees(row.get("left_post_user"), row.get("right_post_user"))
    judgement = _judgement_from_row(row)
    flags = _flags(judgement)
    approval = approval or {}
    if orientations is None:
        # A single row: its own two lookups. A page passes one read for the lot.
        orientations = _orientations([row])
    left = orientations.get(str(row.get("left_image_id") or "")) or {}
    right = orientations.get(str(row.get("right_image_id") or "")) or {}
    if review is None:
        # A page hands the whole read in; a single row does its own.
        found = reviews if reviews is not None else _reviews([row])
        review = found.get(str(row.get("comparison_id") or "")) or {}
    objection = review.get("objection") or {}
    decision = review.get("decision") if review else None
    state = _REVIEW_STATE.get(decision) if review else None
    return ComparisonVerdict(
        comparison_id=row.get("comparison_id") or "",
        compared_at=row.get("compared_at"),
        first_saved_at=row.get("first_saved_at"),
        saved=True,
        rules=list(rules or []),
        flags=flags,
        flagged=bool(flags),
        verdict=verdict,
        label=_LABEL.get(verdict, verdict),
        tone=_TONE.get(verdict, "none"),
        comparable=verdict != "not_comparable",
        # A row written before layer three has neither column, and `thresholds`
        # is the truth about it: the bars did decide it.
        decided_by=(row.get("decided_by") or "thresholds").strip(),
        band=(row.get("band") or verdict).strip(),
        band_bar=row.get("band_bar"),
        similarity=similarity,
        similarity_pct=_pct(similarity),
        bar=row.get("bar"),
        thresholds=ComparisonThresholds(
            same=row.get("same_threshold") or 0.0,
            place=row.get("place_threshold") or 0.0,
            close=row.get("close_threshold") or 0.0,
        ),
        judgement=judgement,
        message=row.get("message") or "",
        left_url=row.get("left_url") or "",
        right_url=row.get("right_url") or "",
        left_orientation=left.get("orientation"),
        right_orientation=right.get("orientation"),
        left_turn=left.get("turn"),
        right_turn=right.get("turn"),
        dealer_id=row.get("dealer_id") or None,
        dealer_name=dealer_name or None,
        dealer_place=dealer_place or None,
        # Which CRM site the UPLOAD is of. The basis rides along because the
        # id alone cannot be trusted -- see app/core/image_project.py.
        project_id=getattr(project, "project_id", None),
        project_basis=getattr(project, "basis", None),
        project_trustworthy=bool(getattr(project, "trustworthy", False)),
        left_dealer_id=row.get("left_dealer_id") or None,
        right_dealer_id=row.get("right_dealer_id") or None,
        left_visit_date=row.get("left_visit_date") or None,
        right_visit_date=row.get("right_visit_date") or None,
        left_post_user=row.get("left_post_user") or None,
        right_post_user=row.get("right_post_user") or None,
        distance_m=row.get("distance_m"),
        days_apart=row.get("days_apart"),
        same_dealer=same_dealer,
        same_user=same_user,
        method=row.get("method") or "",
        elapsed_ms=float(row.get("elapsed_ms") or 0.0),
        cost_usd=float(row.get("cost_usd") or 0.0),
        reviewer=row.get("reviewer") or None,
        note=row.get("note") or None,
        approved=approval.get("approved"),
        approved_by=approval.get("reviewer"),
        approved_at=approval.get("decided_at"),
        # The head office queue. `challenged` is the objection itself, which
        # outlives the ruling; `needs_approval` is true only while nobody has
        # ruled. A row whose photograph never reached the queue answers null and
        # false to all of it, which is not the same as "nothing was wrong".
        # `reasons` is the list; `reason` is the joined cell, which `list()` would
        # split into single characters.
        challenged=bool(objection.get("challenged"))
        or "challenge" in list(review.get("reasons") or []),
        challenger=objection.get("challenger") or None,
        challenge_reason=objection.get("reason") or None,
        review_reason=list(review.get("reasons") or []),
        review_state=state,
        needs_approval=state == "awaiting",
        review_image_id=review.get("image_id") or None,
        review_subject=review.get("subject") or "",
        review_decided_by=review.get("reviewer") or None,
        review_decided_at=review.get("decided_at"),
        review_note=review.get("note") or None,
    )


def _pair_agrees(left: Any, right: Any) -> Optional[bool]:
    """Whether two stored values match, with None for "one of them is blank".

    Blank is not disagreement: a visit row that could not be read is a different
    state from two visits genuinely filed against different accounts, and only
    the second is a finding.
    """
    a, b = (str(left or "").strip(), str(right or "").strip())
    if not a or not b:
        return None
    return a == b


@router.post(
    "",
    response_model=ComparisonVerdict,
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def compare(
    background: BackgroundTasks,
    left_url: str = Form(..., description="The first photograph's link"),
    right_url: str = Form(..., description="The second photograph's link"),
    dealer_id: Optional[str] = Form(
        None, description="The account the comparison was made under. Filled in from the two "
                          "visits when they agree, so it is only needed to override that."
    ),
    reviewer: Optional[str] = Form(None, description="Who decided, if anyone is signed in"),
    note: Optional[str] = Form(None, description="The reviewer's own words about this pair"),
    save: bool = Form(True, description="False answers without keeping the verdict"),
    judge: bool = Form(
        True,
        description="False skips layer three for this one press, so the three fixed bars "
                    "decide and nothing is spent. Has no effect when JUDGE_ENABLED is off.",
    ),
    max_cost: Optional[float] = Form(
        None,
        description="A ceiling on this one judgement, in dollars, checked before the call is "
                    "made. Overrides JUDGE_MAX_COST; 0 means no ceiling.",
    ),
):
    """Compare two photographs, have the pair judged, and keep the verdict.

    **Layer two costs nothing.** The similarity is a cosine between the two
    stored readings: one local query and a dot product, repeatable as often as
    anyone likes.

    **Layer three costs about $0.0009**: one `generateContent` over the two
    stored questionnaires and the match numbers, with no photographs attached. It
    answers the pair verdict and the fraud determination, and it is what sets
    `verdict` when it does. Everything else on `judgement` -- the quality
    assessment, whether the site has moved on, the safety and activity readings,
    what is visible of the structure -- is derived from the same
    stored questionnaires, which were paid for when each image was ingested. `judge=false`, `JUDGE_ENABLED=false` or a
    `max_cost` the call cannot fit under all leave the bars deciding, and the
    response says so in `decided_by` and in `judgement.unavailable`.

    **A pair is one row.** The key hashes the two links *sorted*, so putting the
    same photographs in the opposite slots is the same comparison, and pressing
    Save twice updates rather than filling the table with copies of one decision.
    Pressing it again also re-judges: the pictures have not changed but the
    corpus around them has, and a pair whose neighbour was ingested last week is
    a pair with new evidence.

    **`not_comparable` is not a low score.** A photograph nobody has ingested has
    no stored reading to compare, and `reasons` says which of the two it was.
    Reporting that as "different" would be a finding where there is none.

    Saving is best-effort. A verdict that could not be written comes back with
    `saved: false` and the answer intact -- the record database being down is not
    a reason to withhold a comparison that has already been made, still less one
    that has just been paid for.
    """
    try:
        result = await run_in_threadpool(
            compare_pair,
            left_url,
            right_url,
            dealer_id=dealer_id,
        )
    except ComparisonError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    # Layer three. Awaited rather than backgrounded: the verdict IS the judgement
    # when it answers, and returning the band first and the real answer later
    # would put a word on screen that a refresh then contradicts.
    if judge and judge_enabled():
        judgement = await judge_pair(result, max_cost=max_cost)
        apply_judgement(result, judgement)
    elif judge_enabled():
        result.reasons.append(
            "this press asked for the fixed bars rather than a model verdict, so nothing "
            "was spent on it"
        )

    if not save or not record_db_enabled():
        return _from_comparison(result, saved=False)

    try:
        row = await run_in_threadpool(save_comparison, result, reviewer, note)
        # Whatever a reviewer already decided about THIS PAIR, not this press --
        # re-comparing re-judges the photographs but must not erase an earlier
        # tick or cross. Best-effort: a failed lookup here must not lose the
        # verdict that was just paid for.
        try:
            approval = await run_in_threadpool(
                get_approval_record_store().get, row["comparison_id"]
            )
        except RecordDatabaseError:
            approval = None
        # A saved comparison is the OTHER way into the stage gate: a photograph
        # nothing found fraudulent belongs on the Stage detection screen from the
        # moment it is compared, not from the next time somebody runs the corpus.
        # The Stage detection screen reconciles on load as well, so this is the
        # fast path and not the only one.
        _queue_stage_refresh(background, row.get("left_image_id"))
        return _from_comparison(result, saved=True, record=row, approval=approval)
    except (RecordDatabaseError, ValueError) as exc:
        # The comparison happened. Losing the log must not lose the answer.
        logger.warning("Could not save the comparison: %s", exc)
        return _from_comparison(result, saved=False)


@router.get(
    "",
    response_model=ComparisonVerdictsResponse,
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def list_verdicts(
    limit: int = Query(50, ge=1),
    offset: int = Query(0, ge=0),
    pipeline_state: Optional[str] = Query(None, pattern="^(in_review|cleared|closed)$", description="Current pipeline status of the uploaded photograph"),
    verdict: Optional[str] = Query(
        None, description="Only one kind: same_photo, same_place, close, different, not_comparable"
    ),
    dealer_id: Optional[str] = Query(
        None,
        description="A dealer NUMBER or a dealer NAME. Digits are matched as a prefix on the "
                    "number; anything else is resolved against `dealer_master` and filtered by "
                    "the numbers it returns. Never both at once -- see app/core/dealer_search.py.",
    ),
    post_user: Optional[str] = Query(
        None,
        description="One field executive, by employee id: the uploader of the photograph "
                    "under check (`left_post_user`), as the Employees view counts it. ANDs with "
                    "`dealer_id`.",
    ),
    state: Optional[List[int]] = Query(
        None,
        description="One or more `dealer_master.state_id` values -- repeat the parameter to "
                    "give several, and a row matches if its dealer is in ANY of them. The "
                    "states worth offering, with a count each, come back as `state_mix` on "
                    "this same response. ANDs with `dealer_id`: giving both asks for that "
                    "dealer AND that state, which is empty unless the dealer is in it.",
    ),
    fraud: Optional[str] = Query(
        None,
        description="Layer three's fraud call: fraud, suspected, no_evidence or "
                    "indeterminate. This is the worklist filter -- it is why anyone opens "
                    "the Verdict screen.",
    ),
    flagged: Optional[bool] = Query(
        None,
        description="The worklist filter, and the Verdict screen's default. True is only "
                    "the rows raising any reason at all -- the same photograph filed "
                    "twice, a photograph unlike the dealer's others, a site that has not "
                    "moved on. False is only the rows raising "
                    "none; omit it for everything. Applied in SQL over the whole table, "
                    "because a page of twenty with three flagged rows in it is not a page "
                    "of three flagged rows.",
    ),
    flag: Optional[str] = Query(
        None,
        description="One reason only, by key: `too_similar` or `too_different` "
                    "-- the same keys `flag_mix` counts under, generated from "
                    "`verdict_model.FLAG_RULES`. Narrowed in SQL for the reason `flagged` "
                    "is: filtering the reasons down to one in the browser pages over the "
                    "difference and skips work. A row raising several matches under each "
                    "of them.",
    ),
    awaiting: Optional[bool] = Query(
        None,
        description="True is only the rows whose photograph is still waiting on a person in "
                    "the head office queue -- a refusal somebody objected to, or a pair that "
                    "was flagged. False is only the rows that are not. This is about the "
                    "PHOTOGRAPH, not the pair: it is decided at `POST /review/{image_id}`.",
    ),
    needs_person: Optional[bool] = Query(
        None,
        description="The Verdict screen's default: rows raising a reason OR waiting on a "
                    "person. Wider than `flagged` on purpose -- a photograph argued back in "
                    "past the door is work until somebody rules on it, however clean the "
                    "judge found its pair. A photograph head office has ruled on is not "
                    "on it, whatever its pairs raise: it is under `decided`.",
    ),
    rule: Optional[str] = Query(
        None,
        pattern="^[a-z0-9_]{1,64}$",
        description="One fraud type: a verdict rule that fired on the upload, by its id "
                    "(`edited_copy_own_photo`, `edited_copy_other_account`, ...). `rule_mix` "
                    "lists the ones that have fired. Finer than `flag`.",
    ),
    decided: Optional[bool] = Query(
        None,
        description="True is only the rows whose photograph head office has ruled on, "
                    "approved or upheld -- one row per photograph, on the pair the review "
                    "names. False is the rest.",
    ),
):
    """Every saved verdict, newest first.

    The opposite order to the other three logs, and deliberately: they are append
    logs read forward, and this is a worklist -- the row a reviewer wants is the
    one they just saved.

    Every row carries `flags`: the reasons it is work, worst first, out of the
    four there are. An empty list is the ordinary outcome and it means nothing on
    that row said otherwise -- never that the visit was sound.

    `mix`, `fraud_mix` and `flag_mix` count across every saved row rather than
    across this page, so the headers do not change as somebody pages through.
    They are separate tallies rather than one cross-tab, because five verdicts by
    four fraud calls is twenty numbers to read two headers off. `flagged_total`
    is not the sum of `flag_mix`: one row can raise three reasons.

    The six filters AND together. "The pairs this dealer's photographs were
    called fraudulent on" is one question, not two. `flag` and `flagged` are the
    same question at two grains -- any reason, or one named one -- and asking for
    a reason alongside `flagged=false` correctly answers nothing.

    With no record database configured this answers `saving: false` and an empty
    list, rather than a 503: comparisons still work, they are simply not kept,
    and a screen that says so is more use than one that fails.
    """
    # Checked before anything is read, and rejected rather than ignored: a reason
    # nobody defines narrows to nothing, and a screen that answers "no work" to a
    # typo has told a reviewer their queue is clear when it is not.
    flag = (flag or "").strip() or None
    if flag and flag not in FLAG_KEYS:
        raise HTTPException(
            status_code=400,
            detail=f"{flag!r} is not one of the reasons. They are: {', '.join(FLAG_KEYS)}.",
        )

    settings = get_settings()
    if not record_db_enabled(settings):
        return ComparisonVerdictsResponse(
            limit=limit, offset=offset, verdict=verdict, dealer_id=dealer_id,
            fraud=fraud, flagged=flagged, flag=flag,
            # Echoed here too. The field is documented as "the state filter this
            # page was read with", and a request that supplied one and is told
            # `null` is being told something untrue about its own request.
            state=state or None, saving=False,
        )

    cap = int(settings.comparison_page_max)
    if limit > cap:
        raise HTTPException(
            status_code=400,
            detail=f"{limit} rows asked for; COMPARISON_PAGE_MAX is {cap}. "
                   f"Every row draws two photographs, so ask for fewer.",
        )

    store = get_comparison_record_store()
    number, ids = await _dealers_for(store, dealer_id, state)

    # Every read below is independent of the others, so they run at the same
    # time: one after another, a page cost the sum of about thirty round trips
    # (2.2-3 s on stage with no cache, 2026-11-29); together it costs the
    # slowest few. At most `_READS_AT_ONCE` hold a connection at a time, so a
    # page never takes the pool from the step queues.
    reads = asyncio.Semaphore(_READS_AT_ONCE)

    def read(call, *args):
        return _read(reads, call, *args)

    # The pickers and whole-table counters, which no filter moves: the
    # states on offer, the dealer box's first suggestions, and the verdict
    # and fraud mixes. Cached, and cleared by every write to the table.
    async def pickers_now():
        state_mix, recent, mix, fraud_mix = await asyncio.gather(
            read(lambda: states_present(store.dealer_ids())),
            read(_recent_dealers, store),
            read(store.verdict_mix),
            read(store.fraud_mix),
        )
        return {"state_mix": state_mix, "recent_dealers": recent, "mix": mix,
                "fraud_mix": fraud_mix}

    # The counters narrowed by the dealer and by nothing else. Both halves
    # of the dealer answer, not just the number: `resolve` sets `ids` and
    # not `number` for a name, and the state block above clears `number` as
    # it intersects. They answer "how much work is there", and a count that
    # moved with the other filters would only ever tell a reviewer what they
    # already selected. `checked_total` is the denominator for
    # `flagged_total` -- `mix` counts the whole table, so a share of it
    # would exceed 100% as soon as a dealer was searched.
    #
    # `awaiting_total` is counted separately from `flagged_total`: a
    # challenged photograph can raise no reason of its own, so adding it in
    # would report work under a heading that does not describe it.
    # `needs_person_total` is the two together, counted the way the "Needs a
    # look" list is filtered -- the number printed under that name.
    async def tallies_now():
        values = await asyncio.gather(
            read(store.flag_mix, number, ids),
            read(lambda: store.count(None, number, ids, None, True, post_user=post_user)),
            read(lambda: store.count(None, number, ids, None, None, None, True,
                                     post_user=post_user)),
            read(lambda: store.count(None, number, ids, None, None, None, None, True,
                                     post_user=post_user)),
            read(lambda: store.count(None, number, ids, decided=True, post_user=post_user)),
            read(lambda: store.count(None, number, ids, None, None, post_user=post_user)),
        )
        return dict(zip(("flag_mix", "flagged_total", "awaiting_total", "needs_person_total",
                         "decided_total", "checked_total"), values))

    total_key = cache.key([verdict, number, ids, fraud, flagged, flag, awaiting, needs_person,
                           pipeline_state, decided, rule, post_user])
    pickers, rows, total, rule_mix, counters = await asyncio.gather(
        cache.cached_async("compare:pickers", None, pickers_now),
        read(lambda: store.all(limit, offset, verdict, number, ids, fraud, flagged, flag,
                               awaiting, needs_person, pipeline_state, decided, rule, post_user)),
        cache.cached_async(
            f"compare:total:{total_key}", None,
            lambda: read(lambda: store.count(verdict, number, ids, fraud, flagged, flag, awaiting,
                                             needs_person, pipeline_state, decided, rule,
                                             post_user)),
        ),
        # The fraud types on offer: each verdict rule that has fired, and on how
        # many photographs. Its own cache entry, so a pickers block cached before
        # it existed is never read back without it.
        cache.cached_async("compare:rule_mix", None, lambda: read(_rule_mix, store)),
        # `tallies`: a block cached before `decided_total` existed is never
        # read back.
        cache.cached_async(f"compare:tallies:{cache.key([number, ids, post_user])}", None,
                           tallies_now),
    )
    state_mix = pickers["state_mix"]
    recent_dealers = pickers["recent_dealers"]
    mix = pickers["mix"]
    fraud_mix = pickers["fraud_mix"]
    flag_mix = counters["flag_mix"]
    flagged_total = counters["flagged_total"]
    awaiting_total = counters["awaiting_total"]
    needs_person_total = counters["needs_person_total"]
    decided_total = counters["decided_total"]
    checked_total = counters["checked_total"]

    # What decorates the page's own rows, all of it read at once too.
    # Approvals: one query for the page rather than one per row -- see
    # `ApprovalRecordStore.for_ids`. Places: where the account is registered,
    # which is not where the photograph was taken. Projects: which CRM site each
    # upload is of, keyed by the LEFT link -- the upload being reviewed; the
    # right half is a reference, very often another visit at another account.
    # Reviews: what the head office queue says about each row's photograph.
    approvals, names, places, projects, orientations, reviews, fired = await asyncio.gather(
        read(get_approval_record_store().for_ids, [row["comparison_id"] for row in rows]),
        read(names_for, rows),
        read(places_for, rows),
        read(_projects_for, rows),
        read(_orientations, rows),
        read(_reviews, rows),
        read(_fired_rules, rows, store),
    )

    return ComparisonVerdictsResponse(
        verdicts=[
            _from_row(row, approval=approvals.get(row["comparison_id"]),
                      dealer_name=names.get(row.get("dealer_id") or ""),
                      dealer_place=places.get(row.get("dealer_id") or ""),
                      project=projects.get(row.get("left_url") or ""),
                      orientations=orientations,
                      review=reviews.get(row["comparison_id"]) or {},
                      rules=fired.get(row["comparison_id"]))
            for row in rows
        ],
        total=total,
        mix=mix,
        fraud_mix=fraud_mix,
        flag_mix=flag_mix,
        rule_mix=rule_mix,
        state_mix=state_mix,
        recent_dealers=recent_dealers,
        flagged_total=flagged_total,
        awaiting_total=awaiting_total,
        needs_person_total=needs_person_total,
        decided_total=decided_total,
        checked_total=checked_total,
        limit=limit,
        offset=offset,
        verdict=verdict,
        dealer_id=dealer_id,
        fraud=fraud,
        flagged=flagged,
        flag=flag,
        rule=rule,
        awaiting=awaiting,
        needs_person=needs_person,
        decided=decided,
        state=state or None,
        saving=True,
    )


async def _dealers_for(store, dealer_id: Optional[str], state: Optional[List[int]]):
    """The dealer box and the state picker, as the `(number, ids)` the store takes.

    Resolved once: a name becomes a set of numbers on the CRM's database, and
    every count has to be narrowed by the same set or the counters would describe
    a different list from the one on screen. A state narrows the same way -- to a
    set of numbers -- so the two INTERSECT rather than one overriding the other:
    a dealer AND a state they are not in is correctly empty. Shared by the list
    and its Employees view, so the two narrow identically.
    """
    number, ids = await run_in_threadpool(resolve_dealer, dealer_id)
    if state:
        in_states = await run_in_threadpool(
            cache.cached, f"compare:in_states:{cache.key(sorted(state))}", None,
            lambda: dealers_in_states(store.dealer_ids(), state),
        )
        if ids is not None:
            ids = sorted(set(ids) & set(in_states))
        elif number:
            ids = sorted(one for one in in_states if one.startswith(number))
            number = None
        else:
            ids = in_states
    return number, ids


@router.get(
    "/employees",
    response_model=EmployeeCountsResponse,
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def verdict_employees(
    pipeline_state: Optional[str] = Query(None, pattern="^(in_review|cleared|closed)$"),
    verdict: Optional[str] = Query(None),
    dealer_id: Optional[str] = Query(None),
    state: Optional[List[int]] = Query(None),
    fraud: Optional[str] = Query(None),
    flagged: Optional[bool] = Query(None),
    flag: Optional[str] = Query(None),
    awaiting: Optional[bool] = Query(None),
    needs_person: Optional[bool] = Query(None),
    rule: Optional[str] = Query(None, pattern="^[a-z0-9_]{1,64}$"),
    decided: Optional[bool] = Query(None),
    post_user: Optional[str] = Query(None),
):
    """How many employees are behind the Verdict list, and how many times each.

    Takes exactly the list's filters (`GET /compare`), and
    answers one row per uploading employee, most rows first, over the whole
    list rather than one page: the Verdict screen's Employees view and its CSV.
    """
    flag = (flag or "").strip() or None
    if flag and flag not in FLAG_KEYS:
        raise HTTPException(status_code=400, detail=f"{flag!r} is not one of the reasons.")
    if not record_db_enabled(get_settings()):
        return EmployeeCountsResponse(saving=False)
    store = get_comparison_record_store()
    number, ids = await _dealers_for(store, dealer_id, state)
    found = await run_in_threadpool(
        lambda: store.employee_counts(
            verdict=verdict, dealer_id=number, dealer_ids=ids, fraud=fraud, flagged=flagged,
            flag=flag, awaiting=awaiting, needs_person=needs_person, pipeline_state=pipeline_state,
            decided=decided, rule=rule, post_user=post_user,
        )
    )
    return EmployeeCountsResponse.from_rows(found)


def _rule_mix(store) -> List[Dict[str, Any]]:
    """The verdict rules that have fired, for the fraud-type menu. Read through the
    list's own database, the one the filter reads. Never fatal."""
    try:
        from app.core.verdict_record import VerdictRecordStore

        return VerdictRecordStore(store.db).rule_mix()
    except Exception as exc:  # noqa: BLE001 -- a menu must not fail the list
        logger.warning("Could not count the verdict rules that fired: %s", exc)
        return []


# How many of one Verdict page's reads may hold a database connection at once.
# The record database's pool (`RECORD_DB_POOL_SIZE`, 10) is shared with the step
# queues, so a page takes a few connections and never the lot.
_READS_AT_ONCE = 4


async def _read(limit: asyncio.Semaphore, call, *args):
    """One blocking read in the threadpool, once `limit` has a place for it."""
    async with limit:
        return await run_in_threadpool(call, *args)


def _recent_dealers(store) -> List[Dict[str, Any]]:
    """What the dealer box offers before anything is typed, with names: a list
    of bare account numbers is not something anybody can choose from. (The
    states on offer, beside it, are read off the accounts that actually appear
    on a saved row rather than off all 566,934 in the master.)"""
    latest = store.recent_dealers(10)
    latest_names = names_for([{"dealer_id": one} for one in latest])
    return [{"dealer_id": one, "dealer_name": latest_names.get(one) or None} for one in latest]


@router.get(
    "/{comparison_id}",
    response_model=ComparisonVerdict,
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def get_verdict(comparison_id: str):
    """One saved verdict."""
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so no verdict was kept.",
        )
    row = await run_in_threadpool(get_comparison_record_store().get, comparison_id)
    approval = await run_in_threadpool(get_approval_record_store().get, comparison_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No saved verdict with that id.")
    # Decorated as `list_verdicts` decorates a page, so a screen that opens one
    # row by id (History's flagged visits) draws the Verdict screen's window.
    rows = [row]
    names = await run_in_threadpool(names_for, rows)
    places = await run_in_threadpool(places_for, rows)
    projects = await run_in_threadpool(_projects_for, rows)
    fired = await run_in_threadpool(_fired_rules, rows)
    dealer = row.get("dealer_id") or ""
    return _from_row(row, approval=approval,
                     dealer_name=names.get(dealer), dealer_place=places.get(dealer),
                     project=projects.get(row.get("left_url") or ""),
                     rules=fired.get(row["comparison_id"]))


@router.delete(
    "/{comparison_id}",
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def delete_verdict(comparison_id: str, background: BackgroundTasks):
    """Remove one saved verdict.

    A decision withdrawn rather than a decision overwritten: re-comparing the
    same pair updates the row, and this is how a reviewer takes one off the list
    entirely.

    Stage detection is settled again afterwards. Removing a comparison changes
    what the gate says about the photograph on it, in either direction: the row
    may have been the only thing admitting it, or the only fraud finding keeping
    it out.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to remove.",
        )
    # Read it BEFORE deleting it -- afterwards there is no row to take the
    # photograph's corpus id off, and the refresh would have nothing to ask
    # about.
    try:
        row = await run_in_threadpool(get_comparison_record_store().get, comparison_id)
    except RecordDatabaseError:
        row = None
    removed = await run_in_threadpool(
        get_comparison_record_store().delete, comparison_id
    )
    if not removed:
        raise HTTPException(status_code=404, detail="No saved verdict with that id.")
    # Best-effort: the verdict is what mattered, and losing this second delete
    # must not turn a successful removal into a 502. An orphaned approval row
    # left behind is harmless -- nothing reads it once the pair it names is gone
    # -- and would simply be re-attached if the same pair is ever saved again.
    try:
        await run_in_threadpool(get_approval_record_store().delete, comparison_id)
    except RecordDatabaseError as exc:
        logger.warning("Could not clear the approval on %s: %s", comparison_id, exc)
    _queue_stage_refresh(background, (row or {}).get("left_image_id"))
    return {"deleted": True, "comparison_id": comparison_id}


def _queue_stage_refresh(background: BackgroundTasks, image_id: Any) -> None:
    """Have stage detection re-decide about this photograph, after the response.

    **A reviewer's press changes what the stage gate says, and nothing was
    recomputing it.** The gate admits a ticked photograph and refuses a crossed
    one, correctly -- but a stage reading is only ever produced by a RUN, so
    pressing the tick on the Verdict page left the Stage detection page showing
    nothing until somebody happened to run the whole corpus. Measured on the live
    tables: four ticks, three readings, the missing one being the most recent
    press. A cross has the mirror bug, leaving a reading of a photograph the gate
    now refuses on screen. `refresh_for_image` fixes both directions.

    **In the background, because the first one is slow and none of it is the
    reviewer's problem.** Measured: 11.5s cold and 1.1s warm, and the cold cost is
    `visit_db.details_for_urls` -- a full scan of 3.3M rows on somebody else's
    MySQL, cached per process after the first call. Blocking the press on that
    would put an eleven-second spinner on a button whose own work is one INSERT.
    It spends nothing either way: the stage read is arithmetic over answers bought
    when the image was ingested.

    Never raises. The approval is already written and returned by the time this
    runs, and a stage database that is down must not turn a recorded decision
    into an error the reviewer sees.
    """
    key = str(image_id or "").strip()
    if not key:
        # No corpus id on the comparison, so there is no photograph to read a
        # stage off. Measured: `left_image_id` is empty on every row written on
        # the watcher's path, and those rows cannot reach stage detection at all
        # -- `GATE_SQL` requires it. Nothing to do rather than something to log.
        return

    def refresh() -> None:
        try:
            from app.core.floor_stage_source import refresh_for_image

            out = refresh_for_image(key)
            logger.info(
                "Stage detection refreshed for %s after a review decision: %s", key, out
            )
        except Exception as exc:  # noqa: BLE001 -- see the docstring
            logger.warning("Stage detection could not be refreshed for %s: %s", key, exc)

    background.add_task(refresh)


@router.post(
    "/{comparison_id}/approve",
    response_model=ComparisonVerdict,
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def approve_verdict(
    comparison_id: str,
    background: BackgroundTasks,
    approved: bool = Form(
        ..., description="True approves the image; false disapproves it."
    ),
    reviewer: Optional[str] = Form(None, description="Who decided, if anyone is signed in"),
):
    """A reviewer's own tick or cross on a saved verdict.

    Kept in `image_approvals`, a table of its own -- see
    `app/core/approval_record.py`. The model's `verdict` is what the pipeline
    concluded and is recomputed on every re-check; this is what a person did
    about it, and it survives one.

    Pressing the same side twice is not an error: it re-records the same
    decision with a fresh `approved_at`. To take the decision off entirely, use
    `DELETE .../approve`.

    **The press also settles stage detection.** A tick is one of the two ways
    into the stage gate, so approving here is what puts the photograph on the
    Stage detection page -- see `_queue_stage_refresh`. It happens after this
    response and costs nothing.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to approve.",
        )
    row = await run_in_threadpool(get_comparison_record_store().get, comparison_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No saved verdict with that id.")
    approval = await run_in_threadpool(
        get_approval_record_store().put,
        {
            "comparison_id": comparison_id,
            "approved": approved,
            "reviewer": reviewer,
        },
    )
    _queue_stage_refresh(background, row.get("left_image_id"))
    return _from_row(row, approval=approval)


@router.delete(
    "/{comparison_id}/approve",
    status_code=status.HTTP_200_OK,
    tags=["Side by side"],
)
async def clear_approval(comparison_id: str, background: BackgroundTasks):
    """Take the tick or cross off a verdict, back to undecided.

    Not the same as approving neither side: undecided is the absence of a row
    in `image_approvals`, and this is how a reviewer gets back to it.

    Stage detection is settled again afterwards, for the same reason the press
    settles it: undecided is a third answer and the gate reads it differently
    from both the others. Taking a tick off does not necessarily remove the
    reading -- a photograph the model passed on its own stays in, and only one
    that was riding on the tick goes.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to clear.",
        )
    # Read the comparison BEFORE the approval goes, and only for its
    # `left_image_id`. Afterwards is just as good here -- the comparison is not
    # what is being deleted -- but taking it first keeps the refresh independent
    # of the delete having succeeded.
    try:
        row = await run_in_threadpool(get_comparison_record_store().get, comparison_id)
    except RecordDatabaseError:
        row = None
    removed = await run_in_threadpool(get_approval_record_store().delete, comparison_id)
    if not removed:
        raise HTTPException(status_code=404, detail="No approval recorded for that id.")
    _queue_stage_refresh(background, (row or {}).get("left_image_id"))
    return {"cleared": True, "comparison_id": comparison_id}

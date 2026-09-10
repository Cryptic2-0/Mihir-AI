"""Two photographs, one verdict -- the question the Side by side screen asks.

Everything else in this service compares a photograph against a *corpus*: the
match ranks it against every stored vector, the area search ranks a circle
against one reference. This compares **exactly two**, because that is the
decision a reviewer actually makes on that screen -- *is that the same
photograph, or is it not* -- and until now the screen could not answer it.

What it showed instead was each photograph's similarity to the **reference**, and
two numbers against a third picture do not answer a question about each other.
Two photographs both scoring 0.88 against the dealer's own selfie can be the same
picture or two different walls of the same building, and 0.88 twice says nothing
about which.

**Nothing is embedded and nothing is downloaded.** Both vectors were paid for at
ingestion and are read back out of `image_vectors`, the local mirror -- asked for
by name rather than through `VECTOR_READ_BACKEND`, exactly as
`app/core/dealer_area.py` does and for the same two reasons: a Pinecone index
cannot hand back stored *values* at all, and this account's free-tier read
allowance is spent. So a comparison costs one local query and a dot product, and
can be re-run as often as anyone likes.

**The band is no longer the verdict; it is evidence.** This module used to turn
the cosine into a word by comparing it with three configured bars, and that word
was the answer. It is still computed, on every row, and it is still carried --
`band` and `band_bar` -- but the verdict now comes from
`app/core/judgement.py`, the third layer, which is given the number *and*
everything around it and decides.

    >= COMPARISON_SAME_THRESHOLD   (0.95)  the same photograph, filed twice
    >= COMPARISON_PLACE_THRESHOLD  (0.90)  the same place, photographed twice
    >= COMPARISON_CLOSE_THRESHOLD  (0.75)  alike enough to look again
    below                                  different

The defaults are not new numbers. 0.95 is `FRAUD_DUPLICATE_THRESHOLD`, 0.90 is
`MATCH_PRIMARY_THRESHOLD` -- the bar this service is calibrated on -- and 0.75 is
the second-look line the Side by side screen already drew in its own code.

Keeping both is the point. One number cannot separate two photographs taken the
same minute at the same metre by one field user -- a filing duplicate -- from the
same number three weeks and forty kilometres apart on two different accounts,
which is the finding this service exists for; the band answers both "the same
place". So the bars stay as the arithmetic baseline the judgement can be checked
against, and a judge that systematically departs from them is itself a finding.
With `JUDGE_ENABLED` off, the band *is* the verdict and this module behaves
exactly as it did before layer three existed.

**A missing vector is `not_comparable`, never 0.** A photograph nobody has
ingested is not a photograph that looks nothing like the other one, and scoring
it zero would report "different" for what is really "we have not read it". Same
for two vectors of different widths, which is what an `EMBEDDING_DIMENSION`
change leaves behind.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.core.geo import haversine_m

logger = logging.getLogger(__name__)

__all__ = [
    "BANDS",
    "Comparison",
    "ComparisonError",
    "JUDGED_METHOD",
    "THRESHOLD_METHOD",
    "VERDICTS",
    "apply_judgement",
    "compare_pair",
    "judgement_row",
    "save_comparison",
    "verdict_for",
]

# How the answer was reached, in one phrase, for the row and the screen. Two
# because there are two ways: with layer three off the verdict is arithmetic
# against three configured bars, and with it on the arithmetic is one input to a
# decision.
THRESHOLD_METHOD = "stored image vectors, cosine against three fixed bars"
JUDGED_METHOD = "stored image vectors plus a Gemini verdict over the full dossier"


class ComparisonError(RuntimeError):
    """The two photographs could not be compared."""


# The verdict vocabulary, strongest first. `label` is what the screen prints and
# `tone` is the app's badge weight -- the finding is solid, the second look is
# muted, the ordinary outcome is outlined.
VERDICTS: Tuple[Tuple[str, str, str], ...] = (
    ("same_photo", "The same photograph", "flagged"),
    ("same_place", "The same place", "near"),
    ("close", "Worth a second look", "near"),
    ("different", "Different", "clear"),
    ("not_comparable", "Not comparable", "none"),
)

_LABEL = {key: label for key, label, _ in VERDICTS}
_TONE = {key: tone for key, _, tone in VERDICTS}

# Which setting draws each line, highest first. Read in this order by
# `verdict_for`, so a mis-set threshold cannot make a band unreachable: the first
# bar the score clears wins.
BANDS: Tuple[Tuple[str, str], ...] = (
    ("same_photo", "comparison_same_threshold"),
    ("same_place", "comparison_place_threshold"),
    ("close", "comparison_close_threshold"),
)


def verdict_for(similarity: Optional[float], settings=None) -> Tuple[str, Optional[float]]:
    """The band one similarity falls in, as (verdict, the bar it cleared).

    `not_comparable` with no bar when there is no similarity at all -- which is a
    different answer from `different`, and the whole reason this returns a pair.
    """
    if similarity is None:
        return "not_comparable", None
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    for name, setting in BANDS:
        bar = float(getattr(settings, setting))
        if similarity >= bar:
            return name, bar
    return "different", float(settings.comparison_close_threshold)


def _thresholds(settings) -> Dict[str, float]:
    """All three bars, so a verdict can be checked against the number behind it."""
    return {
        "same": float(settings.comparison_same_threshold),
        "place": float(settings.comparison_place_threshold),
        "close": float(settings.comparison_close_threshold),
    }


@dataclass
class Comparison:
    """What comparing two photographs found.

    Two groups of fields, and the split is what the Verdict screen is built on:

      * the **result** -- `verdict`, `similarity`, the bars, and the two links,
        which are the pictures themselves;
      * the **processing** -- how it was done, how long it took, what it cost,
        and what the visit table says about when and where the two were taken.

    What is deliberately *not* here: the vision questionnaire itself. Layer three
    reads all fifty-five fields of it to reach its verdict -- see
    `app/core/judgement.Brief` -- and those readings belong to that brief and to
    the Side by side table underneath the pictures, not on this object and not on
    the response. What comes back here is the *conclusion*, in the twenty-odd
    fields of `judgement.fields`. `image_id`s are carried because the log is keyed
    on them, and the response model drops them.
    """

    left_url: str
    right_url: str
    similarity: Optional[float] = None
    verdict: str = "not_comparable"
    bar: Optional[float] = None
    thresholds: Dict[str, float] = field(default_factory=dict)

    # What the three fixed bars would have said, kept on every row beside the
    # verdict that replaced it. See the module docstring on why both.
    band: str = "not_comparable"
    band_bar: Optional[float] = None
    # Which layer produced `verdict`: `thresholds` when layer three is off or
    # could not answer, `judgement` when it did. Never inferred by a caller.
    decided_by: str = "thresholds"
    # The layer-three answer, attached by `app/api/v1/endpoints/compare.py` after
    # this module has done its arithmetic. A `judgement.Judgement`, or None when
    # the layer never ran. Not typed here, to keep this module free of an import
    # it would otherwise only need for an annotation -- the judge imports this.
    judgement: Optional[Any] = None

    # Identity, for the log only.
    left_image_id: Optional[str] = None
    right_image_id: Optional[str] = None

    # What the visit table says. Every one optional, because every one is
    # optional in `dealerhistory`: a visit logged without a GPS fix is a real row.
    dealer_id: Optional[str] = None
    left_visit_date: Optional[str] = None
    right_visit_date: Optional[str] = None
    left_post_user: Optional[str] = None
    right_post_user: Optional[str] = None
    left_dealer_id: Optional[str] = None
    right_dealer_id: Optional[str] = None
    distance_m: Optional[float] = None
    days_apart: Optional[int] = None

    # The processing.
    compared_at: Optional[str] = None
    elapsed_ms: float = 0.0
    cost_usd: float = 0.0
    method: str = THRESHOLD_METHOD
    dimension: Optional[int] = None
    visits_read: bool = False
    message: str = ""
    reasons: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return _LABEL.get(self.verdict, self.verdict)

    @property
    def tone(self) -> str:
        return _TONE.get(self.verdict, "none")

    @property
    def comparable(self) -> bool:
        return self.verdict != "not_comparable"

    @property
    def same_dealer(self) -> Optional[bool]:
        """Whether both visits were filed against one account.

        None when either visit has no account on it -- which is not the same as
        "different accounts", and the difference matters: a photograph reused
        across two dealers is a finding, and a photograph whose visit row could
        not be read is not.
        """
        if not self.left_dealer_id or not self.right_dealer_id:
            return None
        return self.left_dealer_id == self.right_dealer_id

    @property
    def same_user(self) -> Optional[bool]:
        if not self.left_post_user or not self.right_post_user:
            return None
        return self.left_post_user == self.right_post_user


def _day(value: Any) -> Optional[str]:
    """A visit date as `YYYY-MM-DD`, or None. See site_progress._as_day."""
    if value is None:
        return None
    text = str(value).strip()
    if len(text) < 10:
        return None
    day = text[:10]
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None
    return day


def _days_between(left: Optional[str], right: Optional[str]) -> Optional[int]:
    a, b = _day(left), _day(right)
    if not a or not b:
        return None
    return abs(
        datetime.strptime(a, "%Y-%m-%d").toordinal()
        - datetime.strptime(b, "%Y-%m-%d").toordinal()
    )


def _cosine(left: List[float], right: List[float]) -> Optional[float]:
    """Cosine similarity, clamped to [0, 1] on the scale every search here uses.

    None when the widths disagree: that is a vector left over from before an
    `EMBEDDING_DIMENSION` change, and it cannot be compared with this one at all.
    Scoring it 0 would report "different" for "cannot be compared".

    Stored vectors are unit length already -- `_l2_normalize` in
    app/core/gemini_client.py -- so both magnitudes are computed anyway rather
    than assumed, because a vector written by an older client is not this
    function's to trust.
    """
    if len(left) != len(right):
        return None
    left_norm = sum(value * value for value in left) ** 0.5
    right_norm = sum(value * value for value in right) ** 0.5
    if left_norm <= 0 or right_norm <= 0:
        return None
    dot = sum(a * b for a, b in zip(left, right))
    return max(0.0, min(1.0, dot / (left_norm * right_norm)))


def compare_pair(
    left_url: str,
    right_url: str,
    *,
    dealer_id: Optional[str] = None,
    settings=None,
    url_store=None,
    vector_store=None,
    visit_db=None,
) -> Comparison:
    """Compare two links and return the verdict. Spends nothing.

    Three reads, all optional-failure:

      1. `image_urls`, locally, to turn each link into the image it was ingested
         as. A link with no row has never been ingested, and that is reported as
         `not_comparable` with the reason -- not as a low score.
      2. `image_vectors`, locally, for the two vectors.
      3. `dealerhistory`, for when and where each was taken. **This one is
         allowed to fail without costing the verdict**: the similarity is the
         answer and the visit context is what makes it legible, so an unreachable
         CRM database degrades the row rather than failing the request.

    The two links may be the same string. That is not an error and it is worth
    answering: it returns 1.0 and `same_photo`, which is the correct statement
    about one photograph compared with itself, and it is how a reviewer checks
    that the screen is telling the truth.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()

    left = (left_url or "").strip()
    right = (right_url or "").strip()
    if not left or not right:
        raise ComparisonError("Two links are needed; one of them is blank.")

    started = time.perf_counter()
    result = Comparison(
        left_url=left,
        right_url=right,
        thresholds=_thresholds(settings),
        compared_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        dealer_id=(str(dealer_id).strip() or None) if dealer_id else None,
    )

    if url_store is None:
        from app.core.url_record import get_url_record_store

        url_store = get_url_record_store()
    if vector_store is None:
        from app.core.vector_store_pg import PgVectorStore

        vector_store = PgVectorStore()

    # --- the two vectors -----------------------------------------------------
    links = [left] if left == right else [left, right]
    image_ids = url_store.image_ids_for_urls(links)
    result.left_image_id = image_ids.get(left)
    result.right_image_id = image_ids.get(right)

    missing = [
        side
        for side, image_id in (("first", result.left_image_id), ("second", result.right_image_id))
        if not image_id
    ]
    if missing:
        for side in missing:
            result.reasons.append(
                f"the {side} photograph has never been added, so there is no reading of it to compare"
            )
        result.verdict = result.band = "not_comparable"
        result.elapsed_ms = _ms(started)
        result.message = _message(result)
        return result

    wanted = {result.left_image_id, result.right_image_id}
    vectors = vector_store.get_vectors(wanted)
    left_vector = vectors.get(result.left_image_id)
    right_vector = vectors.get(result.right_image_id)

    for side, vector in (("first", left_vector), ("second", right_vector)):
        if not vector:
            result.reasons.append(
                f"the {side} photograph was added but its stored reading is missing, "
                f"so it cannot be compared"
            )
    if not left_vector or not right_vector:
        result.verdict = result.band = "not_comparable"
        result.elapsed_ms = _ms(started)
        result.message = _message(result)
        return result

    result.dimension = len(left_vector)
    similarity = _cosine(left_vector, right_vector)
    if similarity is None:
        result.reasons.append(
            f"the two stored readings are different widths ({len(left_vector)} and "
            f"{len(right_vector)}), which happens either side of a change to "
            f"EMBEDDING_DIMENSION; they cannot be compared with each other"
        )
        result.verdict = result.band = "not_comparable"
        result.elapsed_ms = _ms(started)
        result.message = _message(result)
        return result

    result.similarity = similarity
    # The band first, then the verdict as a copy of it. Layer three overwrites the
    # second and never the first -- see `apply_judgement` -- so a row always
    # carries both what the bars said and what was decided.
    result.band, result.band_bar = verdict_for(similarity, settings)
    result.verdict, result.bar = result.band, result.band_bar

    # --- when and where ------------------------------------------------------
    if visit_db is None:
        try:
            from app.core.visit_db import get_visit_db

            visit_db = get_visit_db()
        except Exception as exc:
            logger.info("No visit database for this comparison: %s", exc)
            visit_db = None
    if visit_db is not None:
        try:
            details = visit_db.details_for_urls(links)
            result.visits_read = True
            _attach_visits(result, details.get(left), details.get(right))
        except Exception as exc:
            # Deliberately swallowed. The similarity is the verdict; the visit
            # row is what makes it legible, and losing the second must not lose
            # the first.
            logger.warning("Could not read the visits behind this comparison: %s", exc)
            result.reasons.append(
                "the visit table could not be read, so the dates and the distance apart are missing"
            )

    result.elapsed_ms = _ms(started)
    result.message = _message(result)
    return result


def _attach_visits(result: Comparison, left, right) -> None:
    """Fill in what `dealerhistory` says about each side, and the two gaps."""
    if left is not None:
        result.left_visit_date = _day(left.visit_date) or _day(left.entry_timestamp)
        result.left_post_user = left.post_user
        result.left_dealer_id = left.dealer_id
    if right is not None:
        result.right_visit_date = _day(right.visit_date) or _day(right.entry_timestamp)
        result.right_post_user = right.post_user
        result.right_dealer_id = right.dealer_id

    result.days_apart = _days_between(result.left_visit_date, result.right_visit_date)
    if left is not None and right is not None and left.has_fix and right.has_fix:
        result.distance_m = round(
            haversine_m(
                float(left.latitude), float(left.longitude),
                float(right.latitude), float(right.longitude),
            ),
            1,
        )
    if result.dealer_id is None:
        # Only when both sides agree. A pair spanning two accounts has no one
        # dealer, and picking either would misfile the row.
        if result.left_dealer_id and result.left_dealer_id == result.right_dealer_id:
            result.dealer_id = result.left_dealer_id


def apply_judgement(result: Comparison, judgement) -> Comparison:
    """Fold a layer-three answer onto a comparison. Mutates and returns it.

    **The band is not overwritten.** `verdict` and `bar` become the judgement's,
    `band` and `band_bar` keep the arithmetic, and `decided_by` says which is
    which -- so every saved row lets the two be set against each other, which is
    the only way to find out whether replacing the thresholds was an improvement.

    A judgement that did not answer changes nothing but the elapsed time and the
    cost: the comparison already has a verdict from the bars, and the honest
    outcome of a failed third layer is the second layer's answer, not a blank.
    Its `unavailable` reason is carried on `reasons` so the screen can say why.

    `cost_usd` is added to rather than replaced. It is 0.0 out of `compare_pair`
    -- the two vectors were paid for at ingestion -- and the judgement is the only
    thing on this path that spends, so the sum is the price of the press.
    """
    if judgement is None:
        return result

    result.judgement = judgement
    result.cost_usd = round(result.cost_usd + float(judgement.cost_usd or 0.0), 8)
    result.elapsed_ms = round(result.elapsed_ms + float(judgement.elapsed_ms or 0.0), 3)

    if not judgement.answered:
        result.reasons.append(
            f"no model verdict, so the three fixed bars decided this one: {judgement.unavailable}"
        )
        result.message = _message(result)
        return result

    decided = judgement.pair
    if decided:
        result.verdict = decided
        # The judgement did not clear a bar to reach its word, and reporting the
        # band's bar beside it would imply it did.
        result.bar = None
    result.decided_by = "judgement"
    result.method = JUDGED_METHOD
    result.message = _message(result)
    return result


def _message(result: Comparison) -> str:
    """One sentence for a person: the finding, then what supports it.

    Written for the Verdict screen, which shows this and the two pictures and
    nothing else. It names no image id, no column and no vector -- the reasons a
    reviewer can act on are the percentage, the bar, and how far apart and how
    long apart the two photographs were taken.
    """
    if result.decided_by == "judgement" and result.judgement is not None:
        return _judged_message(result)
    if result.verdict == "not_comparable":
        body = "These two cannot be compared"
        if result.reasons:
            body += ": " + "; ".join(result.reasons)
        return body + "."

    percent = round((result.similarity or 0.0) * 100)
    body = f"{result.label.lower()} — {percent}% alike"
    if result.bar is not None and result.verdict != "different":
        body += f", at or above the {result.bar:.0%} bar"
    elif result.bar is not None:
        body += f", below the {result.bar:.0%} bar"

    context: List[str] = []
    if result.days_apart is not None:
        context.append("taken the same day" if result.days_apart == 0
                       else f"taken {result.days_apart} day(s) apart")
    if result.distance_m is not None:
        context.append(
            "logged at the same spot" if result.distance_m < 1
            else f"logged {result.distance_m:,.0f} m apart"
        )
    if result.same_dealer is False:
        context.append("filed against two different dealers")
    if result.same_user is False:
        context.append("logged by two different field users")
    if context:
        body += "; " + ", ".join(context)
    return body + "."


def _judged_message(result: Comparison) -> str:
    """The same one sentence, in the judge's own words rather than the bars'.

    Three things in a fixed order, because a reviewer reads the first clause and
    stops: the finding, then the arithmetic **only when it disagreed**, then the
    fraud call when there is one to make.

    Reporting the disagreement is the point of keeping the band at all. "The same
    place, where the fixed bars would have said different" is the sentence that
    tells a reviewer this pair is only in front of them because something other
    than the number decided -- and it is also the sentence that, appearing on
    every row, would mean the judge should be turned off.
    """
    judgement = result.judgement
    body = result.label.lower()
    if result.similarity is not None:
        body += f" — {round(result.similarity * 100)}% alike by the stored readings"
    if result.band and result.band != result.verdict:
        body += f", where the fixed bars would have said {_LABEL.get(result.band, result.band).lower()}"

    reason = (judgement.get("pair_reason") or "").strip()
    if reason:
        body += ". " + reason.rstrip(".")
    else:
        context: List[str] = []
        if result.days_apart is not None:
            context.append("taken the same day" if result.days_apart == 0
                           else f"taken {result.days_apart} day(s) apart")
        if result.distance_m is not None:
            context.append(
                "logged at the same spot" if result.distance_m < 1
                else f"logged {result.distance_m:,.0f} m apart"
            )
        if result.same_dealer is False:
            context.append("filed against two different dealers")
        if context:
            body += "; " + ", ".join(context)
    body += "."

    if judgement.flagged:
        word = "Fraud" if judgement.fraud == "fraud" else "Fraud suspected"
        first = next((one for one in (judgement.get("fraud_reasons") or []) if one), "")
        body += f" {word}: {first.rstrip('.')}." if first else f" {word}."
    return body


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 3)


# --- keeping one ---------------------------------------------------------------
#
# Two callers now write `image_comparisons`: a reviewer pressing the button on
# Side by side, and the auto watcher working through a circle on its own. They
# write the *same finding*, so they write it through one function -- a second
# copy of this column mapping would drift, and the two would disagree about what
# a comparison is while both claiming to be the record of one.


def judgement_row(judgement) -> Dict[str, Any]:
    """The layer-three columns for one row, or the blanks that say it never ran.

    `judged` is the three-state flag the read side reads back: None for "layer
    three was not asked", 0 for "asked and could not answer", 1 for an answer. The
    answer's own fields are written even on a `judged: 0` row and come back blank,
    because a row that could not be judged has no stage and no fraud call -- and
    writing last press's values into it would be worse than a blank.
    """
    from app.core.verdict_model import VERDICT_FIELDS

    if judgement is None:
        return {"judged": None}
    row: Dict[str, Any] = {
        "judged": 1 if judgement.answered else 0,
        "judge_unavailable": judgement.unavailable,
        "judge_model": judgement.model,
        "judge_cost_usd": judgement.cost_usd,
        "judge_elapsed_ms": judgement.elapsed_ms,
        "judge_tokens": judgement.usage.total_tokens,
        "judge_truncated": judgement.truncated,
        "judge_gaps": list(judgement.gaps),
        "judge_images_sent": judgement.images_sent,
        "judge_neighbours": judgement.neighbours_read,
    }
    for name in VERDICT_FIELDS:
        row[name] = judgement.fields.get(name)
    return row


def save_comparison(
    result: Comparison,
    reviewer: Optional[str] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    """Write one comparison to `image_comparisons` and return the row as written.

    Blocking -- it is a database driver -- so an async caller runs it in a
    threadpool, as both callers do.
    """
    from app.core.comparison_record import get_comparison_record_store

    store = get_comparison_record_store()
    return store.put({
        "compared_at": result.compared_at,
        "first_saved_at": result.compared_at,
        "dealer_id": result.dealer_id,
        "left_url": result.left_url,
        "right_url": result.right_url,
        "left_image_id": result.left_image_id,
        "right_image_id": result.right_image_id,
        "similarity": result.similarity,
        "verdict": result.verdict,
        "bar": result.bar,
        "decided_by": result.decided_by,
        "band": result.band,
        "band_bar": result.band_bar,
        "same_threshold": result.thresholds.get("same"),
        "place_threshold": result.thresholds.get("place"),
        "close_threshold": result.thresholds.get("close"),
        "left_visit_date": result.left_visit_date,
        "right_visit_date": result.right_visit_date,
        "left_post_user": result.left_post_user,
        "right_post_user": result.right_post_user,
        "left_dealer_id": result.left_dealer_id,
        "right_dealer_id": result.right_dealer_id,
        "distance_m": result.distance_m,
        "days_apart": result.days_apart,
        "elapsed_ms": result.elapsed_ms,
        "cost_usd": result.cost_usd,
        "method": result.method,
        "message": result.message,
        **judgement_row(result.judgement),
        "reviewer": reviewer,
        "note": note,
    })

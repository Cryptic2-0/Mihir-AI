"""Gate 3: one background task that drains `image_ingest_queue` by JUDGING it.

**This file used to buy embeddings. It does not any more, and the queue it
drains still carries the old name.** One pass ago `POST /main/ingest` ran the
intake gate inside the caller's request and deferred the two expensive steps --
the embed and the fifty-eight-field vision probe -- to this worker, which fetched
the bytes back from S3 and called `ingest_image`. Every argument in the old file
was about that: the byte refetch, the kept original, the thumbnail hazard, the
content hash, and `with_intake=False`.

The pipeline was then reordered so that the probe runs BEFORE the door rather
than after it, because the door's refusals are the corpus a re-fit of the door
has to be measured against and the old order left every refused photograph with
no vector and no questionnaire to measure with. That change moved the whole of
this worker's job. What is deferred now is not the description -- it is bought,
$0.002828, before a queue row exists at all -- but the COMPARING:

    gather candidates   app/core/candidates.py    stored vectors, six queries
    compare             app/core/comparison.py    stored vectors, no spend
    judge               app/core/judgement.py     one Gemini call, $0.0009-$0.0045

So a row here means "this photograph is described, the door accepted it (or
somebody challenged the door and won), and nothing has set it against its
neighbours yet". Everything about the byte path is gone -- no fetch, no fallback
to `image_intake_photos.original`, no content-hash verification, no
`EmbeddingService` at all. The one thing that still needs the bytes is the door,
and the door has already run.

**Why this is deferred at all, which did not change.** The caller is a field
executive in front of a building with two bars of signal and one question -- send
it again, or is it filed. The verdict is not answerable inside their request in
any case: a fraud check reads back neighbours the corpus may only be about to
learn, and the honest answer to "is this fraud" three seconds after the upload is
"nothing has looked yet".

**Why one worker and why sequential.** Every item is one `generateContent`
against a single rate-limited Gemini account. The concurrency machinery this repo
used to have was deleted rather than pinned to one, because running several at
once never made a run faster -- it moved the queue out of this process and into
somebody else's API, and turned a clean 429 into a run that failed in the middle
with half its rows written. So: one asyncio task, one photograph at a time,
`claim_next` then `finish`, and no pool, no semaphore and no lanes.
`IngestQueueStore.claim_next` does hold a row lock, which is a different thing
from concurrency here: it is what makes a hand-run drain script beside this
worker safe, not what would make two of these safe.

**The drain's lifetime is the auto watcher's, and that is the user's decision.**
`AutoWatcher.start` starts this and `AutoWatcher.stop` stops it. The argument is
that they are the same kind of thing: both spend money with nobody watching, so
neither may start at boot and both are turned on by a person who has just looked
at a screen. The consequence to know about is the obvious one -- with the watcher
off, an accepted photograph sits `waiting` and no verdict is ever reached about
it. That is visible (`depth()` is non-zero while `running` is false) and it is
recoverable (`drain()`), which is the trade that was accepted.

**`check_fraud` is the one copy of the judging sequence.** The verdict step
(`app/core/step_verdict.py`) is built on it, and so is this worker until the step
queues replace it. The watcher's circle -- the 300 m area round the visit, filled
in with paid embeds up to an allowance -- moved here as `look_nearby`, and
`AutoWatcher._process` calls it, so the two paths draw the circle one way. The
watcher's own inline steps after the circle stay until it is retired.

**What one item costs.** On this worker, nothing until the judge (it passes no
embed allowance), and then $0.0009 to $0.0045 for one call over the whole
dossier, plus the reads of up to CANDIDATE_READ_ON_DEMAND unread candidates. The
cosines and the candidate scan read vectors and questionnaires that were paid
for at ingestion; `candidates.gather` is six queries whatever the candidate
count.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings
from app.core.budget import Budget
from app.core.candidates import gather
from app.core.comparison import (
    VERDICTS,
    ComparisonError,
    apply_judgement,
    compare_pair,
    save_comparison,
)
from app.core.comparison_record import comparison_id
from app.core.dealer_area import (
    AreaReadError,
    AreaReport,
    AreaSearchError,
    plan_area,
    rank_area,
    score_candidates,
)
from app.core.ingest_queue import STATE_DONE, STATE_ERROR, get_ingest_queue_store
from app.core.judgement import (
    flagging_rules,
    judge_enabled,
    judge_free,
    judge_upload,
    worst_case_cost,
)
from app.core.pipeline_record import (
    STATE_CLOSED,
    STATE_CLEARED,
    STATE_IN_REVIEW,
    STATE_QUEUED_FRAUD,
    get_pipeline_store,
)
from app.core.record_db import record_db_enabled
from app.core.review_record import (
    REASON_CHALLENGE,
    REASON_FRAUD,
    get_review_store,
)

logger = logging.getLogger(__name__)

__all__ = [
    "FraudCheck",
    "IngestQueueWorker",
    "check_fraud",
    "get_ingest_worker",
    "links_of_kind",
    "look_nearby",
    "reset_ingest_worker",
]

# What one item is allowed to take before a stop stops waiting for it. An item is
# a candidate scan, a handful of local cosines and one Gemini call -- and that
# call carries a temperature ladder, so a truncated answer is asked again at the
# next rung and one item can legitimately be three calls. `AutoWatcher.stop`
# allows 120s for a whole upload of several images; ninety seconds is one item's
# share of the same generosity, and it is longer than the work needs precisely
# because the thing being waited for is a model that occasionally sulks.
_STOP_TIMEOUT_S = 90.0

# How much of a failure goes in the row's `message`. The column is 1000
# characters and a psycopg error carrying a whole failing statement will fill
# that on its own, pushing the useful first clause out of a screen's column.
_MESSAGE_LIMIT = 400

# The third outcome `_run_one` can report, beside the queue's own two states. It
# is not a state a row can hold -- the row is closed `error` -- but it is a
# different fact for a person reading the counters: a failure is a photograph
# that tried and could not, a skip is one this worker declined to try again.
OUTCOME_SKIPPED = "skipped"

# The two fraud words that mean a person has to look. Written here as the tuple
# `app/core/floor_stage_source.py` tests against in SQL -- `LOWER(fraud) IN
# ('fraud', 'suspected')` -- and not as some richer notion of severity, because
# the two have to agree exactly. If gate 3 opened a review for a word gate 5 then
# ignored, a photograph would sit in front of head office while a stage reading
# was already being taken from it.
_FRAUD_WORDS = ("fraud", "suspected")

# The verdict vocabulary strongest first, read off `comparison.VERDICTS` rather
# than re-listed. `auto_watch` keeps a private copy of the same order; this reads
# the public one so the two cannot drift apart in a rename.
_VERDICT_RANK: Tuple[str, ...] = tuple(name for name, _label, _tone in VERDICTS)

# `released_by` on the queue row, when the photograph is here because somebody
# objected to a refusal. The value is written by
# `intake._release_challenged`; matched case-insensitively because it is a label
# a script may also write by hand.
_RELEASED_BY_CHALLENGE = "challenge"


def _now() -> str:
    """Local time, the house format. Never utcnow -- see the record modules."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _short(exc: Any) -> str:
    """An exception as the one line that goes in a queue row's `message`."""
    text = " ".join(str(exc).split()).strip()
    return text[:_MESSAGE_LIMIT]


def _text(value: Any) -> str:
    """One field of a queue row as a stripped string, never None.

    The strip is not cosmetic: `intake_id` is CHAR(64) and PostgreSQL blank-pads
    CHAR on read, so an absent one arrives as sixty-four spaces.
    `IngestQueueStore.normalise` already trims it, and this is the second line of
    that defence for a caller that hands `_run_one` a raw row.
    """
    if value is None:
        return ""
    return " ".join(str(value).split()).strip()


# --- gate 3, for one photograph --------------------------------------------------


@dataclass
class FraudCheck:
    """What gate 3 found about one photograph, and what it cost to find out.

    A record of the check rather than a verdict object: `judgement.Judgement` is
    the verdict and `image_comparisons` is where it is kept. What this carries is
    the handful of facts the caller needs to decide where the photograph goes
    next and what to write in the queue row's one-line `message`.

    `verdict` and `fraud` are two different questions and both are here. `fraud`
    is the one that decides anything -- it is the word `floor_stage_source` vetoes
    on -- and it is blank whenever no model answered, which is a statement that
    nothing said fraud and NOT a statement that the photograph is innocent.
    `verdict` is the pair vocabulary (`same_photo`, `same_place`, ...) and falls
    back to the strongest cosine band when the judge did not answer, because a
    row saying `same_photo` with a blank fraud word is a legible thing for a
    person to read and a blank pair of columns is not.
    """

    image_id: str
    source_url: str = ""
    candidates: int = 0
    compared: int = 0
    # Pair rows actually written to `image_comparisons`; a save that failed is
    # logged and not counted.
    saved: int = 0
    comparison_ids: List[str] = field(default_factory=list)
    # The pair the judgement is actually about, if the model named one. The other
    # pairs keep their cosine band, which is the pre-layer-three answer.
    named_comparison_id: str = ""
    verdict: str = ""
    fraud: str = ""
    top_similarity: Optional[float] = None
    # Whether layer three was asked at all, and whether it answered. Both, because
    # "the judge is switched off in this deployment" and "the judge was asked and
    # could not answer" are different facts and the second is retryable.
    asked: bool = False
    answered: bool = False
    unavailable: str = ""
    cost_usd: float = 0.0
    message: str = ""
    # The two ways the check could not be made, which a queue retries: a store
    # that would not answer while the candidates were read (no judge is asked
    # then), and a judge CALL that failed. `rate_limited_s` is set when that
    # failure was a 429 -- how long to wait before asking again.
    read_errors: List[str] = field(default_factory=list)
    judge_failed: bool = False
    rate_limited_s: Optional[float] = None
    # Thin evidence, named: no position to draw the circle round, no circle to be
    # had, the ceiling refusing the verdict. Never retried.
    gaps: List[str] = field(default_factory=list)
    # The per-upload ceiling refused the paid verdict and no free copy rule settled
    # it: unjudged, so a caller must send it to head office, never clear it.
    ceiling_refused: bool = False

    @property
    def flagged(self) -> bool:
        """Whether a person has to look at this photograph."""
        return self.fraud.strip().lower() in _FRAUD_WORDS


async def check_fraud(
    image_id: str,
    *,
    source_url: str = "",
    dealer_id: str = "",
    post_user: str = "",
    visit_date: str = "",
    dh_id: Optional[int] = None,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    embed_allowance: int = 0,
    note: str = "",
    settings=None,
) -> FraudCheck:
    """Gate 3 over one photograph the corpus already holds. THE copy of it.

    In order:

      1. Look nearby: the 300 m circle round the visit's position, its missing
         neighbours embedded up to `embed_allowance` (`look_nearby`) -- never the
         upload's own link, which intake has already described. No position
         draws no circle, and the gap is named.
      2. Pick what to compare against (`gather`), and read up to
         CANDIDATE_READ_ON_DEMAND candidates that have only a vector.
      3. The cosines, free, one per candidate.
      4. ONE `judge_upload` over the whole list: the copy checks, the building
         check, the judge and the verdict rules.
      5. A row per pair in `image_comparisons`, the judgement on the named one.

    **One ceiling for the whole check**, `AUTO_WATCHER_MAX_COST_PER_UPLOAD`, as
    the watcher keeps it: one `Budget` the embeds reserve against, the reads are
    capped by, and the verdict is priced against before it is asked.

    **Two outcomes the caller must tell apart.** The check could not be made --
    `read_errors` (a store failed while the circle or the candidates were read;
    nothing is judged) or `judge_failed` (the judge call failed; nothing is
    saved) -- and a queue retries it. Or it was made on thin evidence -- no
    position, no circle, the ceiling refused the verdict -- which is done, with
    `gaps` and `message` saying so. A failure of `gather` itself is not caught:
    anything raised after the circle carries `cost_usd`, what the check had spent
    by then, so a queue that records the failure records the money too.

    A blank `source_url` is allowed: an upload that arrived up a request has no
    link. `gather` works from the `image_id`, so the verdict is unaffected, but
    `image_comparisons` is keyed on two LINKS, so no pair rows are saved and the
    message says so.
    """
    if settings is None:
        settings = get_settings()

    ceiling = float(getattr(settings, "auto_watcher_max_cost_per_upload", 0.0) or 0.0)
    budget = Budget(
        ceiling, settings, with_scene=bool(getattr(settings, "scene_analysis_enabled", True))
    )
    try:
        return await _check(
            image_id, source_url=source_url, dealer_id=dealer_id, post_user=post_user,
            visit_date=visit_date, dh_id=dh_id, latitude=latitude, longitude=longitude,
            embed_allowance=embed_allowance, note=note, settings=settings,
            ceiling=ceiling, budget=budget,
        )
    except BaseException as exc:
        # The circle's embeds were billed whatever failed after them.
        try:
            exc.cost_usd = round(budget.spent, 8)
        except Exception:  # noqa: BLE001 -- an exception that takes no attributes
            pass
        raise


async def _check(image_id: str, *, source_url, dealer_id, post_user, visit_date, latitude,
                 longitude, embed_allowance, note, settings, ceiling, budget, dh_id=None) -> FraudCheck:
    """`check_fraud`'s steps, spending under a `budget` the caller holds."""
    loop = asyncio.get_running_loop()
    link = _text(source_url)
    dealer = _text(dealer_id)
    answer = FraudCheck(image_id=_text(image_id), source_url=link)
    # The service-wide setting, not `AUTO_WATCHER_ACCOUNT_TYPE_ID`. That override
    # exists only because the watcher had the setting first.
    kind = int(getattr(settings, "account_type_id", 0) or 0)

    # --- 1. look nearby ---------------------------------------------------------
    report = await _circle(
        answer, link, dealer, latitude, longitude, embed_allowance, budget, kind, settings
    )
    answer.cost_usd = round(budget.spent, 8)
    if answer.read_errors:
        answer.message = _failed_message(answer)
        return answer

    # --- 2. what to judge it against --------------------------------------------
    found = await loop.run_in_executor(
        None,
        lambda: gather(
            link,
            answer.image_id,
            dealer_id=dealer or None,
            latitude=latitude,
            longitude=longitude,
            visit_date=_text(visit_date) or None,
            dh_id=dh_id,
            post_user=_text(post_user) or None,
            # None when no circle could be drawn: the place bucket is then empty.
            report=report,
            account_type_id=kind,
            settings=settings,
        ),
    )
    answer.candidates = len(found.candidates)
    if found.read_errors:
        # A list a store could not finish is the wrong evidence: judging it would
        # pay for a verdict the retry then pays for again.
        answer.read_errors.extend(found.read_errors)
        answer.message = _failed_message(answer)
        return answer

    # The names every screen will want for this photo and what it was set
    # against, fetched into our copy of the CRM in the background.
    from app.core import crm_directory

    crm_directory.enqueue(
        dealers=[dealer] + [one.dealer_id for one in found.candidates],
        users=[_text(post_user)] + [one.post_user for one in found.candidates],
    )

    # The 59 answers for the best few candidates that have only a vector -- the
    # backlog is stored vector-only. Under the ceiling, and each is bought once
    # for every later check. NOT bought when the upload's own file or an edited
    # copy of it is among the candidates: the copy rules settle that without the
    # judge, so the reads would buy nothing this verdict reads.
    unread = [one for one in found.candidates if not one.read]
    copied = bool(found.duplicates or found.copies)
    if unread and not copied and int(getattr(settings, "candidate_read_on_demand", 0) or 0) > 0:
        from app.core.candidate_reads import read_unread

        left = max(0.0, ceiling - budget.spent) if ceiling > 0 else 0.0
        read = await read_unread(found, settings=settings, max_cost=left)
        budget.spent_usage = budget.spent_usage + read

    # --- 3. the cosines. Free, and every pair gets one --------------------------
    results = {}
    if link:
        for candidate in found.candidates:
            try:
                results[candidate.source_url] = await loop.run_in_executor(
                    None,
                    lambda other=candidate.source_url: compare_pair(
                        link, other, dealer_id=dealer or None
                    ),
                )
            except ComparisonError as exc:
                # One pair that cannot be compared is one row not written, not a
                # check that failed -- usually a candidate whose link lost its
                # `image_urls` row between `gather` and here.
                logger.warning(
                    "Could not compare %s with %s: %s", link, candidate.source_url, exc
                )
            except Exception as exc:  # noqa: BLE001 -- one pair must not end the check
                logger.warning(
                    "Unexpected failure comparing %s with %s: %s",
                    link, candidate.source_url, exc,
                )

    # --- 4. ONE judgement over the whole list, priced before it is asked --------
    #
    # Called even when layer three is switched off: `judge_upload` is what says
    # why it cannot answer, in a sentence a person can read. `asked` is recorded
    # apart, because a deployment with JUDGE_ENABLED off has decided not to
    # assess fraud, and retrying that would be retrying a decision.
    answer.asked = judge_enabled(settings)
    judgement = None
    price = worst_case_cost(settings, candidates=len(found.candidates))
    if answer.asked and ceiling > 0 and budget.committed + price > ceiling:
        # A request in flight cannot be recalled, so the ceiling is checked
        # before the call, as the watcher checks it. Thin evidence, not a failure.
        answer.unavailable = (
            f"the per-upload ceiling of ${ceiling:.4f} would not cover the verdict "
            f"(up to ${price:.4f}) after ${budget.spent:.4f} spent, so it was not asked"
        )
        # The free copy rules still run: a finding that costs nothing is not
        # refused by a cost ceiling. No paid call is made on this path.
        settled = await loop.run_in_executor(
            None, lambda: judge_free(found, settings=settings)
        )
        if settled is not None:
            judgement = settled
            answer.answered = bool(settled.answered)
            answer.verdict = _text(settled.pair)
            answer.fraud = _text(settled.fraud)
        else:
            answer.ceiling_refused = True
    else:
        judgement = await judge_upload(found, settings=settings)
        # Recorded whatever the answer was: a call that failed still cost what it cost.
        budget.spent_usage = budget.spent_usage + judgement.usage
        answer.answered = bool(judgement.answered)
        answer.unavailable = _text(judgement.unavailable)
        answer.judge_failed = bool(getattr(judgement, "failed", False))
        answer.rate_limited_s = getattr(judgement, "rate_limited_s", None)
        if judgement.answered:
            answer.verdict = _text(judgement.pair)
            answer.fraud = _text(judgement.fraud)
    answer.cost_usd = round(budget.spent, 8)
    if answer.judge_failed:
        # The call failed and a queue will make it again, so nothing is written
        # for this run -- not even a verdict the rules reached without the judge.
        answer.message = _failed_message(answer)
        return answer

    # Which candidate the model was talking about, if any. One verdict per
    # photograph means one pair carries it and the rest keep their band.
    named = None
    if judgement is not None and judgement.answered and judgement.candidate is not None:
        named = next(
            (one.source_url for one in found.candidates
             if one.index == judgement.candidate),
            None,
        )

    # --- 5. write every pair, judge the one that was judged ---------------------
    worst: Optional[str] = None
    for candidate in found.candidates:
        result = results.get(candidate.source_url)
        if result is None:
            continue
        answer.compared += 1
        # Before the save, not after: the fraud word reaches `image_comparisons`
        # through the judgement, and gate 5's veto reads that column.
        if named is not None and candidate.source_url == named:
            apply_judgement(result, judgement)
            answer.named_comparison_id = comparison_id(result.left_url, result.right_url)

        if record_db_enabled(settings):
            try:
                await loop.run_in_executor(
                    None,
                    save_comparison,
                    result,
                    # `auto`, the same word the watcher writes: reached without a
                    # person. The note says which path reached it.
                    "auto",
                    note or f"gate 3, off the ingest queue, for {answer.image_id}",
                )
                answer.saved += 1
            except Exception as exc:  # noqa: BLE001 -- counted; the caller decides
                logger.warning("Could not save a queued comparison: %s", exc)

        answer.comparison_ids.append(comparison_id(result.left_url, result.right_url))
        if worst is None or _rank(result.verdict) < _rank(worst):
            worst = result.verdict
        if result.similarity is not None and (
            answer.top_similarity is None or result.similarity > answer.top_similarity
        ):
            answer.top_similarity = result.similarity

    if not answer.verdict and worst:
        # The bands' answer, kept only when the model had none.
        answer.verdict = worst

    answer.message = _check_message(answer, found, judgement, bool(link), report)
    return answer


def _rank(verdict: Optional[str]) -> int:
    """Where one verdict sits in the strongest-first order. Unknown words last."""
    try:
        return _VERDICT_RANK.index(_text(verdict))
    except ValueError:
        return len(_VERDICT_RANK)


async def _fix_for(link: str):
    """The upload's own GPS fix as `(latitude, longitude)`, or `(None, None)`.

    Never fatal, and deliberately quiet about it. The fix decides whether the
    candidates carry a distance, and a dossier without distances is a weaker
    brief rather than a broken one -- `_attach_visits` in `candidates.py` makes
    exactly the same trade for the candidates' own visit rows. An unreachable CRM
    database must not stop a verdict that is otherwise entirely local.
    """
    if not link:
        return None, None
    try:
        from app.core.visit_db import get_visit_db

        details = await asyncio.get_running_loop().run_in_executor(
            None, lambda: get_visit_db().details_for_urls([link])
        )
    except Exception as exc:  # noqa: BLE001 -- a missing fix is not a failed check
        logger.info("No visit row could be read for %s, so no distances: %s", link, exc)
        return None, None
    detail = details.get(link)
    if detail is None:
        return None, None
    return detail.latitude, detail.longitude


async def _circle(answer: "FraudCheck", link, dealer, latitude, longitude, allowance,
                  budget, kind, settings) -> Optional[AreaReport]:
    """`check_fraud`'s circle, or None.

    No position, no link or no dealer is a named gap; an area that cannot be
    searched is a gap too. A store that failed to answer is a read error, which
    the caller retries.
    """
    if latitude is None or longitude is None:
        lacking = "position"
    elif not link:
        lacking = "link"
    elif not dealer:
        lacking = "dealer"
    else:
        lacking = ""
    if lacking:
        answer.gaps.append(f"the visit carries no {lacking}, so no circle was drawn round it")
        return None
    try:
        return await look_nearby(
            link,
            dealer,
            float(latitude),
            float(longitude),
            budget=budget,
            allowance=allowance,
            radius_m=float(getattr(settings, "auto_watcher_radius_m", 300.0) or 300.0),
            settings=settings,
            account_type_id=kind,
            # The job says which account the photo was filed on, so the photo
            # need not be one of that account's visit rows: a decoy, an upload.
            foreign_reference=True,
            skip_link=link,
        )
    except AreaReadError as exc:
        # The CRM would not answer: a failure the queue retries, not a gap.
        answer.read_errors.append(f"The circle could not be read: {exc}"[:300])
    except AreaSearchError as exc:
        logger.info("No circle round %s: %s", link, exc)
        answer.gaps.append(f"no circle could be drawn round it: {exc}"[:300])
    except Exception as exc:  # noqa: BLE001 -- unexpected: retried, never a silent gap
        logger.warning("Could not draw the circle round %s: %s", link, exc)
        answer.read_errors.append(
            f"The circle could not be read: {type(exc).__name__}: {exc}"[:300]
        )
    return None


async def look_nearby(
    link: str,
    dealer: str,
    latitude: float,
    longitude: float,
    *,
    budget: Budget,
    allowance: int,
    radius_m: float,
    settings,
    account_type_id: int = 0,
    forced: bool = False,
    foreign_reference: bool = False,
    skip_link: str = "",
    record: Optional[Dict[str, Any]] = None,
    get_visits=None,
    on_adding=None,
) -> AreaReport:
    """The circle round one photograph, filled in up to an allowance. THE copy.

    `plan_area` centred on the photograph's own position with the photograph as
    the reference, the missing neighbours of the wanted account kind embedded --
    at most `allowance` of them, under `budget` -- then scored and ranked. Moved
    here out of `AutoWatcher._process`, which calls it; `check_fraud` does too.

    `skip_link` is never paid for: the verdict step passes the upload's own link,
    which intake has already described, and the reference is then read back from
    the corpus. The watcher passes nothing and embeds its upload here, as it
    always has. `record`, when given, gets the counts the watcher's run row
    keeps. `on_adding(report)` is called as the embeds start and
    `on_adding(None)` when they end -- the watcher's progress bar.

    Raises `AreaSearchError` when there is no area to search; anything else a
    store raises comes through as raised.
    """
    loop = asyncio.get_running_loop()
    report = await loop.run_in_executor(
        None,
        lambda: plan_area(
            dealer,
            radius_m,
            # Every photograph in the circle, not a screenful. This only decides
            # how much of the ranking is kept for the *place* bucket to choose
            # from; `CANDIDATE_MAX` bounds the prompt.
            max(1, int(settings.auto_watcher_max_neighbours) * 4),
            latitude=latitude,
            longitude=longitude,
            reference_url=link,
            sort_by="distance",
            allow_embed=True,
            # A decoy's photograph is deliberately not one of this dealer's
            # visits -- that is what makes it a decoy. On the live table it always
            # is one, and a link that is not stays the refusal it has always been.
            foreign_reference=foreign_reference,
        ),
    )
    if record is not None:
        record["in_radius"] = report.in_radius
        record["already_indexed"] = report.scored

    # --- fill in what the corpus is missing --------------------------------------
    #
    # Capped, and the cap is on *time* rather than on money -- see
    # AUTO_WATCHER_MAX_EMBEDS. The circle round a busy dealer can hold hundreds of
    # photographs the corpus has never read, each one an S3 download and a vision
    # probe that retries when the answer truncates. What is left unread is
    # reported rather than dropped: `embed_skipped` carries it.
    own = _text(skip_link)
    held_back = bool(own) and any(_text(one) == own for one in report.missing_links)
    if held_back:
        report.missing_links = [one for one in report.missing_links if _text(one) != own]
    # Before the allowance is counted, because this decides what is eligible to be
    # paid for at all and the allowance only decides how much of the eligible
    # list fits.
    report.missing_links = await links_of_kind(
        report.missing_links, account_type_id, forced=forced, record=record,
        get_visits=get_visits,
    )
    allowance = max(0, int(allowance or 0))
    wanted = len(report.missing_links)
    if wanted and allowance:
        from app.core.area_embed import embed_missing

        over = report.missing_links[allowance:]
        report.missing_links = report.missing_links[:allowance]
        if on_adding is not None:
            on_adding(report)
        await embed_missing(report, budget.max_cost, concurrency=1, budget=budget)
        if on_adding is not None:
            on_adding(None)
        # Put back what was never attempted, and count it. `embed_missing` works
        # out `embed_skipped` from the list it was handed, so the ones held back
        # before it ran are invisible to it.
        report.missing_links = report.missing_links + over
        report.embed_skipped = int(report.embed_skipped or 0) + len(over)
        report = await loop.run_in_executor(None, score_candidates, report)
    elif wanted:
        # The allowance is zero: judge against what is already there. Not a
        # failure and not silence -- the count still reaches the row.
        report.embed_skipped = wanted
    if held_back and report.reference_vector is None:
        # The upload was not paid for because the corpus already holds it, so its
        # vector is read back from there and the circle scored against it.
        report = await loop.run_in_executor(None, score_candidates, report)

    report = await loop.run_in_executor(None, rank_area, report)
    if record is not None:
        record["embedded"] = report.embedded
        record["embed_reused"] = report.embed_reused
        record["embed_failed"] = report.embed_failed
        record["embed_skipped"] = report.embed_skipped
    return report


async def links_of_kind(
    links: List[str],
    account_type_id: int,
    *,
    forced: bool = False,
    record: Optional[Dict[str, Any]] = None,
    get_visits=None,
) -> List[str]:
    """The circle's unread links, narrowed to accounts this check looks at.

    **This is the one that saves money.** Every link left in this list is an S3
    download, an embedding and a vision probe -- $0.002828 each, measured -- and
    a neighbour on a dealer's shop counter is paid for and then dropped from the
    verdict by `candidates.gather`'s own filter. Two cached reads of the visit
    table stop that.

    A link with no visit row is dropped: its account cannot be established. A
    lookup that fails keeps the list: a filter that silently stopped the check
    whenever `dealer_master` was briefly unreachable would look like a quiet
    circle. `forced` (a decoy filed with `force`) keeps everything: without it
    the upload runs and its circle comes back empty, which looks identical to
    the skip `force` was pressed to get past.

    `get_visits` is the visit-database getter, for a caller that binds its own.
    """
    wanted = int(account_type_id or 0)
    if wanted <= 0 or not links:
        return links
    if forced:
        logger.info("Forced upload: the circle's %d neighbour(s) were not filtered", len(links))
        return links

    loop = asyncio.get_running_loop()
    try:
        if get_visits is None:
            from app.core.visit_db import get_visit_db as get_visits
        db = get_visits()
        details = await loop.run_in_executor(None, lambda: db.details_for_urls(links))
        allowed = await loop.run_in_executor(
            None,
            lambda: db.dealers_of_kind(
                [one.dealer_id for one in details.values() if one.dealer_id], wanted
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        logger.warning(
            "Could not read the accounts behind the circle, so none were filtered: %s", exc
        )
        return links

    kept = [
        link for link in links
        if (details.get(link) is not None
            and details[link].dealer_id
            and details[link].dealer_id in allowed)
    ]
    dropped = len(links) - len(kept)
    if dropped:
        # Onto the row, not only into the log. `embed_skipped` means "the
        # allowance would not pay for these"; this is a different reason.
        if record is not None:
            record["embed_wrong_kind"] = dropped
        logger.info("Left %d neighbour(s) unembedded: not account type %d", dropped, wanted)
    return kept


def _store_error(exc: BaseException) -> bool:
    """Whether `exc` is a store failing to answer: work not done, not thin evidence.

    The same three `candidates._read_error` counts.
    """
    from app.core.record_db import RecordDatabaseError
    from app.core.vector_store import VectorStoreError
    from app.core.visit_db import VisitDatabaseError

    return isinstance(exc, (RecordDatabaseError, VisitDatabaseError, VectorStoreError))


def _failed_message(answer: "FraudCheck") -> str:
    """The one sentence for a check that could not be made."""
    if answer.read_errors:
        why = "; ".join(answer.read_errors)
    else:
        why = f"the judge did not answer: {answer.unavailable or 'no reason was given'}"
    return f"The check could not be made, so it will be tried again: {why}".rstrip(".") + "."


def _check_message(answer: "FraudCheck", found, judgement, has_link: bool, report=None) -> str:
    """One sentence saying what the check did, for the queue row and the log.

    Written for a person reading a queue screen, so it names counts and not
    columns. It says what was compared before it says what was decided, because
    the commonest thing to want to know about a clean verdict is how much was
    actually set against the photograph before it was called clean.
    """
    parts = []
    if report is not None:
        parts.append(
            f"{report.in_radius} visit(s) within the circle"
            + (f"; {report.embedded} were added to the corpus for this check"
               if report.embedded else "")
        )
    parts.append(f"{answer.candidates} candidate(s) picked")
    if found.dropped_unread:
        parts.append(
            f"{found.dropped_unread} more were picked out of the visit table but have "
            f"never been read into the corpus"
        )
    if not has_link:
        parts.append(
            "this photograph arrived as an upload and has no link, so the verdict was "
            "reached but no pair rows could be saved for it"
        )
    else:
        parts.append(f"{answer.compared} compared")
    if judgement is not None and judgement.by_identity:
        what = (
            "the same photograph edited, by its pixels" if judgement.by_pixels
            else "byte-for-byte the same file"
        )
        parts.append(
            f"candidate {judgement.candidate} is {what}, so the "
            f"verdict was settled without a model call"
        )
    elif getattr(judgement, "model", "") == "rules":
        parts.append("the AI judge gave no verdict, so the rules alone decided")
    elif answer.answered:
        parts.append(
            "one verdict over all of them"
            + (f", on candidate {judgement.candidate}" if judgement.candidate
               else ", which named none of them")
        )
    else:
        parts.append(f"no model verdict: {answer.unavailable or 'the judge said nothing'}")
    named = flagging_rules(judgement)
    parts.append(
        (f"it came back {answer.fraud}" + (f" on {named}" if named else ""))
        if answer.flagged else "nothing came back flagged"
    )
    parts.extend(answer.gaps)
    return ". ".join(parts).replace("..", ".") + "."


def _open_review(
    image_id: str,
    grounds: List[str],
    found: "FraudCheck",
    intake_id: str,
    settings=None,
    *, subject: str = "", source_url: str = "", dealer_id: str = "",
    dh_id=None, visit_date: str = "",
) -> bool:
    """Put one photograph in front of head office. True if the row is there.

    Shared by the verdict step and `IngestQueueWorker`. Idempotent: `image_reviews`
    is keyed on the photograph, and `ReviewStore.open` widens the reason on a row
    already waiting and leaves a decided one alone, so a re-run opens nothing new.

    **The one write here that is not simply swallowed.** A flagged photograph
    with no review row is a photograph nobody will ever look at, so a failure is
    still caught -- the caller must not stop -- but REPORTED by the return value,
    and the caller holds the photograph at `in_review` regardless, so gate 5
    takes no stage reading from it.

    `REVIEW_QUEUE_ENABLED` off is treated the same way on purpose: no row is
    opened, and the photograph is still held. A deployment that switched the head
    office queue off has decided not to review anything, not decided that
    flagged photographs may proceed.

    `comparison_id` is the pair the judgement was about, blank when the model
    named no candidate or the photograph has no link -- never the first pair that
    happened to be saved.
    """
    settings = settings or get_settings()
    if not bool(getattr(settings, "review_queue_enabled", True)):
        logger.warning(
            "REVIEW_QUEUE_ENABLED is off, so %s is held at in_review with no review "
            "row: %s", image_id, "; ".join(grounds),
        )
        return False
    if not record_db_enabled(settings):
        logger.warning(
            "No record database, so no review row for %s: %s",
            image_id, "; ".join(grounds),
        )
        return False
    try:
        get_review_store().open({
            "image_id": image_id,
            "subject": subject, "source_url": source_url, "dealer_id": dealer_id,
            "dh_id": dh_id, "visit_date": visit_date,
            "reason": grounds,
            "comparison_id": found.named_comparison_id,
            "intake_id": intake_id,
        })
        return True
    except Exception as exc:  # noqa: BLE001 -- the caller must not stop for it
        logger.warning("Could not open a head office review for %s: %s", image_id, exc)
        return False


def _reviews_kept(settings) -> bool:
    """Whether a flagged photograph should have a review row at all.

    `_open_review` answers False both when its write failed and when no row was
    wanted (`REVIEW_QUEUE_ENABLED` off, no record database). Only the first is
    worth a retry: the second has nowhere to write however often it is asked, and
    every retry of a verdict pays the judge again.
    """
    return bool(getattr(settings, "review_queue_enabled", True)) and record_db_enabled(settings)


def _decided_review(image_id: str, settings=None, *, subject: str = "") -> Optional[Dict[str, Any]]:
    """This photograph's head office review, if somebody has already ruled on it.

    None when there is no review, when it is still open, or when it cannot be
    read: the caller then routes as usual, and `ReviewStore.open` leaves a decided
    row alone in any case. Synchronous (one read); never raises.
    """
    settings = settings or get_settings()
    if not bool(getattr(settings, "review_queue_enabled", True)):
        return None
    if not record_db_enabled(settings):
        return None
    try:
        row = (get_review_store().get(image_id, subject=subject) if subject
               else get_review_store().get(image_id))
    except Exception as exc:  # noqa: BLE001 -- a lookup must not stop the verdict
        logger.warning("Could not read the head office review of %s: %s", image_id, exc)
        return None
    if row is None or row.get("decision") is None:
        return None
    return row


class IngestQueueWorker:
    """One asyncio task draining the queue in `queued_at` order.

    A singleton per process for the same reason `AutoWatcher` is one: two of
    these would not be twice the throughput. `claim_next` would keep them off
    the same row, but they would then work two rows at once against one
    rate-limited account, which is the arrangement this service removed on
    purpose.

    The counters on the instance are deliberately not read back out of the
    table. `done`, `failed` and `skipped` are what THIS session did, which is
    the number a person wants after pressing Start; the table's own `counts()`
    is the all-time figure, and `snapshot()` carries both kinds side by side.
    """

    def __init__(self, settings=None) -> None:
        self.settings = settings or get_settings()
        self._task: Optional[asyncio.Task] = None
        # Read by the loop between items rather than checked by a cancel, for the
        # reason `stop` sets out at length: an item in flight may already have
        # paid for its verdict.
        self._stopping = False
        self.started_at: Optional[str] = None
        self.stopped_at: Optional[str] = None
        self.done = 0
        self.failed = 0
        self.skipped = 0
        # The photograph in flight, and the last thing worth saying about any of
        # them. Both are for the status screen; neither is load-bearing.
        self.current: Optional[str] = None
        self.last_message: str = ""

    # --- control -------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> Dict[str, Any]:
        """Begin draining. Idempotent -- starting a running worker changes nothing.

        Deliberately does not reset the counters on the no-op path, because the
        no-op case is the auto watcher being started twice and the second press
        must not wipe the figures the first one earned.

        The settings are re-read on every real start, the way `AutoWatcher.start`
        re-reads its own: the watcher is turned on by hand, possibly long after
        boot, and a deployment may have changed the interval or the attempt
        ceiling in between.
        """
        if self.running:
            return self.snapshot()
        self.settings = get_settings()
        self._stopping = False
        self.started_at = _now()
        self.stopped_at = None
        self.done = 0
        self.failed = 0
        self.skipped = 0
        self.current = None
        self.last_message = ""
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Ingest queue worker started, polling every %.1fs, giving up after %d attempt(s)",
            self._interval(), self._max_attempts(),
        )
        return self.snapshot()

    async def stop(self) -> Dict[str, Any]:
        """Stop draining, letting the photograph in flight finish first.

        **Not a cancel, and the reason is a decision half made.** An item halfway
        through may have a Gemini call in flight; cancelling between the call and
        the rows would spend up to $0.0045, save no comparison, open no review,
        and leave the row `running` until `release_stale` handed it back -- at
        which point the next claim asks the same question again and pays for it a
        second time. Worse than the money, a photograph found fraudulent by a
        call nobody kept the answer to is a finding lost. Finishing it costs at
        most one item's worth of waiting.

        Bounded, because "finish the item in flight" must not become "hang the
        request until the model stops sulking". Past the timeout the task is
        cancelled and the loop's own `finally` records the stop.
        """
        if not self.running:
            self._stopping = False
            self.stopped_at = self.stopped_at or _now()
            return self.snapshot()
        self._stopping = True
        task = self._task
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=_STOP_TIMEOUT_S)
        except asyncio.TimeoutError:
            task.cancel()
            logger.warning(
                "Ingest queue worker did not finish its image in %.0fs; cancelled",
                _STOP_TIMEOUT_S,
            )
            # Waited for rather than merely requested, exactly as
            # `AutoWatcher.stop` does. `cancel()` only schedules the
            # CancelledError; the loop's `finally` -- which is what records the
            # stop and clears `current` -- has not run yet at this point, so
            # returning here would answer `running: true` to the very request
            # that stopped it. That is a lie with consequences: the screen leaves
            # the Stop button up, and somebody presses it again on a worker that
            # is already gone.
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except Exception:  # pragma: no cover - the loop logs its own failures
            pass
        self._task = None
        # Belt and braces, for a task that died in a way that skipped its own
        # `finally`: "stopped" must not depend on the loop having exited tidily.
        self._stopping = False
        self.stopped_at = _now()
        self.current = None
        return self.snapshot()

    async def drain(self, limit: int = 1) -> Dict[str, Any]:
        """Work at most `limit` items now, then return. A one-shot for a route.

        Shares `_run_one` with the loop rather than reimplementing it, which is
        the whole point of having it: two drains would be two answers to "what
        does it mean to fraud-check a queued photograph", and the one not
        exercised by the running worker is the one that would rot.

        Safe to call while the worker is running -- `claim_next` locks the row it
        picks, so the two cannot be handed the same photograph -- but it is not
        *sequential* with it, and two judgements in flight against one
        rate-limited account is the thing this module exists not to do. It is
        meant for a stopped worker, and a route serving it should say so.

        The queue counters it reports are this call's, not the session's; the
        session's are on `snapshot()`.
        """
        wanted = max(0, int(limit or 0))
        drained = succeeded = failed = skipped = 0
        store = get_ingest_queue_store()
        loop = asyncio.get_running_loop()
        while drained < wanted:
            try:
                item = await loop.run_in_executor(None, store.claim_next)
            except Exception as exc:  # noqa: BLE001 -- a drain must not 500 on the queue
                logger.warning("Could not claim the next queued image: %s", exc)
                break
            if item is None:
                break
            drained += 1
            outcome = await self._run_one(item)
            if outcome == STATE_DONE:
                succeeded += 1
            elif outcome == OUTCOME_SKIPPED:
                skipped += 1
            else:
                failed += 1
        remaining = 0
        try:
            remaining = await loop.run_in_executor(None, store.depth)
        except Exception as exc:  # noqa: BLE001 -- a count must not fail a drain
            logger.debug("Could not read the queue depth after a drain: %s", exc)
        return {
            "drained": drained,
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
            "remaining": remaining,
            "message": (
                f"{succeeded} of {drained} queued image(s) checked"
                if drained else "there was nothing waiting in the queue"
            ),
        }

    def snapshot(self) -> Dict[str, Any]:
        """What the worker is doing, for a status screen.

        `depth` and `oldest` are read here rather than tracked, because they are
        facts about the table and not about this process -- a queue filled by the
        route while the worker was off has a depth this session never saw. Both
        are swallowed on failure: a status that 500s because a count could not be
        read would be worse than one reporting a zero it is not sure of, and
        those two numbers beside `running` are exactly what tells somebody the
        drain is off while work piles up behind it.
        """
        depth = 0
        oldest: Optional[str] = None
        try:
            store = get_ingest_queue_store()
            depth = store.depth()
            oldest = store.oldest()
        except Exception as exc:  # noqa: BLE001 -- an annotation must not fail a status
            logger.debug("Could not read the queue for a worker snapshot: %s", exc)
        return {
            "running": self.running,
            "started_at": self.started_at,
            "stopped_at": self.stopped_at,
            "done": self.done,
            "failed": self.failed,
            "skipped": self.skipped,
            "depth": depth,
            "oldest": oldest,
            "current": self.current,
            "last_message": self.last_message,
        }

    # --- settings, read through so no restart is needed to change one ---------

    def _interval(self) -> float:
        # A floor rather than a clamp to the default: 0 would be a busy loop
        # against the record database, and that is the only value worth
        # refusing. Anything above it is the operator's call. The same reasoning
        # as `AutoWatcher._loop`, which polls somebody else's MySQL.
        return max(0.05, float(getattr(self.settings, "ingest_queue_poll_interval_s", 2.0) or 2.0))

    def _batch(self) -> int:
        """How many photographs one pass takes before it goes back to sleeping.

        One by default, and raising it does NOT make anything parallel -- the
        items are still worked one after another inside the pass. What it changes
        is how often a burst stops to re-check whether a stop has been asked for,
        which is why the default is the smallest useful number rather than the
        largest affordable one.
        """
        return max(1, int(getattr(self.settings, "ingest_queue_batch", 1) or 1))

    def _max_attempts(self) -> int:
        return max(1, int(getattr(self.settings, "ingest_queue_max_attempts", 3) or 3))

    def _stale_after(self) -> int:
        """The `running`-row abandonment window, floored at a minute.

        Floored because a window shorter than one item's own runtime would hand a
        live claim back to the queue underneath the worker still working it, and
        the photograph would then be judged twice -- two calls, two sets of pair
        rows, and a screen showing one photograph with two verdicts against it.
        """
        return max(
            60,
            int(float(getattr(self.settings, "ingest_queue_stale_after_s", 900.0) or 900.0)),
        )

    # --- the loop ------------------------------------------------------------

    async def _loop(self) -> None:
        store = get_ingest_queue_store()
        loop = asyncio.get_running_loop()

        # Once, on entry, and this is the only place it happens. A process killed
        # between `claim_next` and `finish` -- a deployment, `docker compose
        # down`, an operator's Ctrl-C -- leaves its row `running` with nobody
        # holding it, and nothing else in the queue module will ever move that
        # row: claims only look at `waiting`, and `enqueue` deliberately refuses
        # to touch `running`. Without this the photograph sits there for ever
        # while the caller who submitted it has been told it was queued.
        try:
            released = await loop.run_in_executor(
                None, lambda: store.release_stale(self._stale_after())
            )
            if released:
                logger.info(
                    "Handed %d abandoned queue row(s) back to waiting on worker start",
                    released,
                )
        except Exception as exc:  # noqa: BLE001 -- never fatal
            logger.warning("Could not release stale queue rows: %s", exc)

        try:
            while not self._stopping:
                worked = 0
                for _ in range(self._batch()):
                    if self._stopping:
                        break
                    try:
                        item = await loop.run_in_executor(None, store.claim_next)
                    except Exception as exc:  # noqa: BLE001
                        # A failed claim is not a failed worker: the record
                        # database goes away and comes back, and nothing was
                        # claimed, so the next pass picks up exactly what this
                        # one missed. The same argument the watcher's poll makes.
                        self.last_message = f"claim failed: {_short(exc)}"
                        logger.warning("Ingest queue claim failed: %s", exc)
                        break
                    if item is None:
                        break
                    worked += 1
                    await self._run_one(item)
                if worked:
                    # Yield without sleeping: there was work, so there is
                    # probably more, and the interval is for an empty queue.
                    # Sleeping the interval between items would make a backlog of
                    # 200 photographs take seven minutes longer than it needs to.
                    await asyncio.sleep(0)
                else:
                    await asyncio.sleep(self._interval())
        except asyncio.CancelledError:
            logger.info("Ingest queue worker cancelled")
            raise
        except Exception as exc:  # pragma: no cover - the last line of defence
            self.last_message = f"the worker stopped: {_short(exc)}"
            logger.exception("Ingest queue worker stopped on an unexpected error")
        finally:
            self.stopped_at = _now()
            self.current = None

    # --- one photograph ------------------------------------------------------

    async def _run_one(self, item: Dict[str, Any]) -> str:
        """One claimed row: the fraud check, and where the photograph goes next.

        Returns `done`, `error` or `skipped`, which is what the loop and `drain`
        count.

        **The three endings, and the third is the one that gets lost.**

            clean                     -> pipeline `cleared`, no review
            fraud or suspected        -> review opened, reason `fraud`,
                                         pipeline `in_review`
            arrived released, and     -> review opened, reason `challenge`,
            REVIEW_REQUIRED_FOR_          pipeline `in_review`, EVEN WHEN THE
            CHALLENGE is on               VERDICT IS CLEAN
            the tamper check          -> review opened, reason `tamper`,
            flagged it at ingest          pipeline `in_review`, EVEN WHEN THE
                                          VERDICT IS CLEAN

        The third is the user's explicit requirement and it is easy to lose,
        because everything in the code points the other way: the verdict is
        clean, nothing said fraud, and every instinct is to let it through. The
        argument for holding it is that a challenge is a person overruling the
        door, and the whole point of head office is that a person overruling an
        automatic refusal is reviewed by somebody other than themselves.
        Otherwise the challenge button is an unaudited way past the gate, and it
        would take one field executive one afternoon to find that out.

        A photograph that is both -- released AND found fraudulent -- opens one
        review carrying both grounds. `ReviewStore.open` widens the reason cell
        rather than overwriting it, so the order of the two calls would not
        matter; they are passed together anyway so that a screen shows both
        chips on the row's first appearance rather than after a refresh.

        **The queue row finishes `done` in all three cases, because the fraud
        check RAN.** `error` is reserved for a check that could not be made --
        the judge was asked and could not answer -- so that it is tried again.
        Spending `error` on "the verdict was bad news" would put every fraudulent
        photograph back in front of the judge twice more at up to $0.0045 a go
        and then abandon it, which is the exact opposite of what a fraud finding
        should cause.

        **Never raises, deliberately.** One bad photograph must not end the
        drain, so the whole body is wrapped and anything unexpected closes the
        row as an error and the loop carries on. A row left `running` by an
        escaping exception would need `release_stale` to unwedge it fifteen
        minutes later, and would be judged a second time when it was.
        """
        image_id = _text(item.get("image_id"))
        if not image_id:
            # Impossible through `enqueue`, which raises without one, but a
            # hand-written INSERT is not impossible -- and there is nothing to
            # finish the row BY if this is blank, so there is nothing to do with
            # it but say so.
            logger.warning("A queue row with no image_id was claimed; nothing to do with it")
            return STATE_ERROR
        self.current = image_id
        store = get_ingest_queue_store()

        try:
            attempts = int(item.get("attempts") or 0)
            ceiling = self._max_attempts()
            if attempts > ceiling:
                # `attempts` goes up on the CLAIM, not on the failure, so this is
                # the (ceiling+1)th try of a photograph that has already failed
                # `ceiling` times. Nothing at the other end caps retries --
                # anything that keeps calling `enqueue` keeps putting it back --
                # so this is the one place that declines to spend on it again.
                # Only an explicit `requeue` after somebody has read the message
                # gets past it, and `requeue` resets nothing, so the operator has
                # to raise the ceiling or fix the photograph rather than shrug.
                why = (
                    f"given up after {attempts - 1} attempt(s), which is the "
                    f"INGEST_QUEUE_MAX_ATTEMPTS ceiling of {ceiling}; requeue it by hand"
                )
                await self._finish(store, image_id, STATE_ERROR, why)
                self.skipped += 1
                self.last_message = f"{image_id}: {why}"
                logger.warning("Queued image %s skipped: %s", image_id, why)
                return OUTCOME_SKIPPED

            settings = self.settings
            meta = dict(item.get("meta") or {})
            link = _text(item.get("source_url"))
            intake_id = _text(item.get("intake_id"))
            # The one thing the queue row says that changes the ending. A
            # photograph whose `released_by` is 'challenge' is here because
            # somebody objected to a refusal and won; see `_run_one`'s docstring
            # on why that alone sends it to head office.
            released = _text(item.get("released_by")).lower() == _RELEASED_BY_CHALLENGE

            # A queue row carries no coordinates, so the circle is drawn round
            # the visit row's own fix. No embed allowance: this worker never
            # bought what the circle is missing.
            latitude, longitude = await _fix_for(link)
            found = await check_fraud(
                image_id,
                source_url=link,
                dealer_id=_text(meta.get("dealer_id")),
                post_user=_text(meta.get("post_user")),
                visit_date=_text(meta.get("visit_date")),
                dh_id=meta.get("dh_id"),
                latitude=latitude,
                longitude=longitude,
                settings=settings,
            )

            if found.read_errors or found.judge_failed or (
                found.asked and not found.answered and found.candidates
            ):
                # The check could not be MADE. Layer three is switched on in this
                # deployment, there was a dossier to judge, and no answer came
                # back -- a 429, a truncated ladder, an unreachable model. That is
                # retryable and the row says `error` so that it is retried, which
                # is the whole reason `error` exists on this queue now.
                #
                # It catches some permanent refusals too: a ceiling below the
                # call's price, or a dossier with no questionnaire in it
                # anywhere. Those burn the three attempts and end skipped, with
                # `judge_upload`'s own sentence in the row for somebody to read.
                # Telling the two apart from out here would mean matching on the
                # wording of that sentence, which is a worse thing to depend on
                # than three attempts that cost nothing -- every permanent case
                # returns before a call is made.
                why = _short(
                    "; ".join(found.read_errors)
                    or found.unavailable
                    or "the judge did not answer"
                )
                if attempts >= ceiling:
                    # Said in the row, because the row is the only place a person
                    # looks. Without it a photograph that has quietly run out of
                    # tries is indistinguishable from one that will be retried in
                    # two seconds, and somebody waits for the second thing.
                    why = f"{why} (attempt {attempts} of {ceiling}; it will not be tried again)"
                self._mark(image_id, STATE_QUEUED_FRAUD, item, found, last_error=why)
                await self._finish(store, image_id, STATE_ERROR, why)
                self.failed += 1
                self.last_message = f"{image_id}: {why}"
                logger.warning("Queued image %s could not be judged: %s", image_id, why)
                return STATE_ERROR

            grounds: List[str] = []
            if released and bool(getattr(settings, "review_required_for_challenge", True)):
                grounds.append(REASON_CHALLENGE)
            # An AI tool's picture shape is a verdict rule now (`ai_picture_shape`),
            # so a photograph the tamper check caught reaches head office as a
            # flagged verdict, with the rule that fired named on it, and not on a
            # ground of its own.
            if found.flagged:
                grounds.append(REASON_FRAUD)

            from app.core.job_store import visit_subject
            from app.core.submission_verdict import SubmissionVerdictStore
            subject = _text(item.get("subject")) or visit_subject(meta.get("dh_id"), link, image_id)
            if found.candidates and not found.saved and link and record_db_enabled(settings):
                raise RuntimeError("Compared candidates but no comparison row could be saved")
            decided = await asyncio.to_thread(_decided_review, image_id, settings, subject=subject)
            note = found.message
            refused = bool(found.ceiling_refused) and not found.flagged
            if refused:
                grounds.append(REASON_FRAUD)
            if decided is not None:
                routed = STATE_CLEARED if decided["decision"] else STATE_CLOSED
            elif grounds:
                opened = await asyncio.to_thread(
                    _open_review, image_id, grounds, found, intake_id, settings,
                    subject=subject, source_url=link, dealer_id=_text(meta.get("dealer_id")),
                    dh_id=meta.get("dh_id"), visit_date=_text(meta.get("visit_date")),
                )
                if not opened:
                    if _reviews_kept(settings):
                        raise RuntimeError("The head office review could not be saved; retrying")
                    note = (f"{note} The head office queue is switched off, so this "
                            f"photograph is held with nothing queued for a reviewer.")
                routed = STATE_IN_REVIEW
            else:
                routed = STATE_CLEARED
            await asyncio.to_thread(SubmissionVerdictStore().put, {
                "image_id": image_id, "subject": subject, "state": routed,
                "fraud": found.fraud, "verdict": found.verdict,
                "comparison_id": found.named_comparison_id,
                "source_url": link, "dealer_id": _text(meta.get("dealer_id")),
                "dh_id": meta.get("dh_id"), "visit_date": _text(meta.get("visit_date")),
            })
            self._mark(image_id, routed, item, found, last_error="")
            if released:
                self._relink(link, image_id)

            await self._finish(store, image_id, STATE_DONE, _short(note))
            self.done += 1
            self.last_message = f"{image_id}: {note}"
            return STATE_DONE

        except asyncio.CancelledError:
            # A stop that ran out of patience. The row is left `running` rather
            # than written, because this coroutine no longer knows whether the
            # verdict landed, and `release_stale` on the next start is the honest
            # way back for it. Re-raised so that `stop`'s cancel really cancels.
            raise
        except Exception as exc:  # noqa: BLE001 -- one bad image must not end the drain
            why = _short(exc)
            logger.exception("Queued image %s stopped on an unexpected error", image_id)
            try:
                await self._finish(store, image_id, STATE_ERROR, why)
            except Exception:  # noqa: BLE001 -- never fatal, even here
                pass
            self.failed += 1
            self.last_message = f"{image_id}: {why}"
            return STATE_ERROR
        finally:
            self.current = None

    # --- the two rows a check writes beside the queue's own ------------------

    def _relink(self, link: str, image_id: str) -> None:
        """Give a released photograph's link its image. Never fatal.

        The door logged the link `refused` with no image, and a release does not
        re-ingest, so this is the only moment the link can be pointed at what was
        stored. Without it the vector and scene exist but nothing looking up by
        link will ever find them. A kept original with no link has nothing to fix.
        """
        if not link:
            return
        try:
            from app.core.url_record import get_url_record_store

            get_url_record_store().relink(link, image_id)
        except Exception as exc:  # noqa: BLE001 -- the check already ran
            logger.warning("Could not relink %s to %s: %s", link, image_id, exc)

    def _mark(
        self,
        image_id: str,
        state: str,
        item: Dict[str, Any],
        found: "FraudCheck",
        last_error: str = "",
    ) -> None:
        """Move the photograph's row in `image_pipeline`. Never fatal.

        The cursor, not the evidence. Every fact this writes is derived from
        something already saved -- the queue row, `image_comparisons`,
        `image_intake_challenges` -- so a lost write here is a funnel that has to
        be rebuilt and not a finding that has been destroyed. `PipelineStore.mark`
        swallows its own failures for that reason and this only adds the settings
        guard, so no exception can reach `_run_one` from here.

        The provenance columns are passed on every mark rather than only on the
        first, and `mark` writes only the fields it is given. A photograph whose
        pipeline row was never created by gate 0 or gate 2 -- a challenge release
        against an older record, a hand-written queue row -- would otherwise
        appear on the cursor as a state and an id with no dealer against it, and
        the funnel screen would show a photograph nobody can trace.

        `released` is named only when the queue row says the photograph was
        challenged through, because for that column NULL is "never objected" and
        writing 0 would say an objection was declined. It goes on the row here as
        well as on the challenge because the funnel is read by state and a
        `cleared` row that reached gate 4 anyway is otherwise unexplainable.
        """
        if not bool(getattr(self.settings, "pipeline_state_enabled", True)):
            return
        if not record_db_enabled(self.settings):
            return
        meta = dict(item.get("meta") or {})
        fields: Dict[str, Any] = {
            "last_error": last_error,
            "source_url": _text(item.get("source_url")),
            "intake_id": _text(item.get("intake_id")),
            "dealer_id": _text(meta.get("dealer_id")),
            "post_user": _text(meta.get("post_user")),
            "visit_date": _text(meta.get("visit_date")),
        }
        if meta.get("dh_id") not in (None, ""):
            fields["dh_id"] = meta.get("dh_id")
        if _text(item.get("released_by")).lower() == _RELEASED_BY_CHALLENGE:
            fields["released"] = 1
        try:
            get_pipeline_store().mark(image_id, state, **fields)
        except Exception as exc:  # noqa: BLE001 -- `mark` swallows, this is the net
            logger.warning("Could not move %s to %s: %s", image_id, state, exc)

    async def _finish(self, store, image_id: str, state: str, message: str) -> None:
        """Close the row out. NEVER FATAL, like every other log write here.

        A `finish` that cannot be written leaves the row `running`, and
        `release_stale` hands it back on the next start -- which costs one repeat
        judgement and is strictly better than an exception escaping into the loop
        and ending the drain for every photograph queued behind this one.
        """
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: store.finish(image_id, state, message)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not close queue row %s as %s: %s", image_id, state, exc)


_worker: Optional[IngestQueueWorker] = None


def get_ingest_worker() -> IngestQueueWorker:
    global _worker
    if _worker is None:
        _worker = IngestQueueWorker()
    return _worker


def reset_ingest_worker() -> None:
    """Drop the cached worker. Used by tests and on config change.

    Does NOT stop a running one -- it cannot, being synchronous. A caller that
    resets a worker while it is still draining leaves an orphan task holding
    claimed rows; `release_stale` eventually unwedges them and nothing else
    will. Stop it first.
    """
    global _worker
    _worker = None

"""Gate 3: the fraud check over one described photograph. The one copy of it.

The verdict step (`app/core/step_verdict.py`) is built on `check_fraud` and the
three head office helpers below it. By the time a photograph gets here it has
been described -- its vector and its questionnaire were bought at intake -- so what
this does is the COMPARING:

    look nearby         the circle round the visit, filled in up to an allowance
    gather candidates   app/core/candidates.py    stored vectors, six queries
    compare             app/core/comparison.py    stored vectors, no spend
    judge               app/core/judgement.py     one Gemini call, $0.0009-$0.0045

**What one check costs.** The circle's embeds, up to the allowance the caller
passes (none on a retry); the reads of up to CANDIDATE_READ_ON_DEMAND unread
candidates; and one judge call over the whole dossier. The cosines and the
candidate scan read what was paid for at ingestion.

This lived in `ingest_worker.py` beside the drainer of `image_ingest_queue`, and
the circle came from the inline auto watcher. Both loops are gone; the step
queues replaced them.
"""
import asyncio
import logging
from dataclasses import dataclass, field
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
from app.core.judgement import (
    flagging_rules,
    judge_enabled,
    judge_free,
    judge_upload,
    worst_case_cost,
)
from app.core.record_db import record_db_enabled
from app.core.review_record import get_review_store

logger = logging.getLogger(__name__)

__all__ = [
    "FraudCheck",
    "check_fraud",
    "links_of_kind",
    "look_nearby",
]

# The two fraud words that mean a person has to look. Written here as the tuple
# `app/core/floor_stage_source.py` tests against in SQL -- `LOWER(fraud) IN
# ('fraud', 'suspected')` -- and not as some richer notion of severity, because
# the two have to agree exactly. If gate 3 opened a review for a word gate 5 then
# ignored, a photograph would sit in front of head office while a stage reading
# was already being taken from it.
_FRAUD_WORDS = ("fraud", "suspected")

# The verdict vocabulary strongest first, read off `comparison.VERDICTS` rather
# than re-listed, so a rename there cannot leave a stale copy here.
_VERDICT_RANK: Tuple[str, ...] = tuple(name for name, _label, _tone in VERDICTS)


def _text(value: Any) -> str:
    """One field as a stripped string, never None.

    The strip is not cosmetic: `intake_id` is CHAR(64) and PostgreSQL blank-pads
    CHAR on read, so an absent one arrives as sixty-four spaces.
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
    next and what to write in the job's one-line note.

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

    **One ceiling for the whole check**, `AUTO_WATCHER_MAX_COST_PER_UPLOAD`: one
    `Budget` the embeds reserve against, the reads are capped by, and the verdict
    is priced against before it is asked.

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

    ceiling = float(settings.auto_watcher_max_cost_per_upload)
    budget = Budget(
        ceiling, settings, with_scene=bool(settings.scene_analysis_enabled)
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
    # exists only because the old watcher had the setting first.
    kind = int(settings.account_type_id)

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
    # The notes on what gather left out and why, so the record says why a candidate
    # is missing. Its unread note is skipped: _check_message words that count from
    # dropped_unread already, and saying it twice reads as two different facts.
    unread_note = f"{found.dropped_unread} photograph(s) picked out of the visit table"
    for note in found.gaps:
        if note not in answer.gaps and not note.startswith(unread_note):
            answer.gaps.append(note)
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
    if unread and not copied and int(settings.candidate_read_on_demand) > 0:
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
        # before the call. Thin evidence, not a failure.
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
                    # `auto`: reached without a person. The note says which path
                    # reached it.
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
            radius_m=float(settings.auto_watcher_radius_m),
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
    foreign_reference: bool = False,
    skip_link: str = "",
) -> AreaReport:
    """The circle round one photograph, filled in up to an allowance. THE copy.

    `plan_area` centred on the photograph's own position with the photograph as
    the reference, the missing neighbours of the wanted account kind embedded --
    at most `allowance` of them, under `budget` -- then scored and ranked.

    `skip_link` is never paid for: the verdict step passes the upload's own link,
    which intake has already described, and the reference is then read back from
    the corpus.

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
            # A photograph filed on an account need not be one of that account's
            # visit rows (a decoy, a direct upload). Without this the area search
            # refuses a link that is not one of the dealer's own.
            foreign_reference=foreign_reference,
        ),
    )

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
    report.missing_links = await links_of_kind(report.missing_links, account_type_id)
    allowance = max(0, int(allowance or 0))
    wanted = len(report.missing_links)
    if wanted and allowance:
        from app.core.area_embed import embed_missing

        over = report.missing_links[allowance:]
        report.missing_links = report.missing_links[:allowance]
        await embed_missing(report, budget.max_cost, concurrency=1, budget=budget)
        # Put back what was never attempted, and count it. `embed_missing` works
        # out `embed_skipped` from the list it was handed, so the ones held back
        # before it ran are invisible to it.
        report.missing_links = report.missing_links + over
        report.embed_skipped = int(report.embed_skipped or 0) + len(over)
        report = await loop.run_in_executor(None, score_candidates, report)
    elif wanted:
        # The allowance is zero: judge against what is already there. Not a
        # failure and not silence -- the count still reaches the message.
        report.embed_skipped = wanted
    if held_back and report.reference_vector is None:
        # The upload was not paid for because the corpus already holds it, so its
        # vector is read back from there and the circle scored against it.
        report = await loop.run_in_executor(None, score_candidates, report)

    return await loop.run_in_executor(None, rank_area, report)


async def links_of_kind(links: List[str], account_type_id: int) -> List[str]:
    """The circle's unread links, narrowed to accounts this check looks at.

    **This is the one that saves money.** Every link left in this list is an S3
    download, an embedding and a vision probe -- $0.002828 each, measured -- and
    a neighbour on a dealer's shop counter is paid for and then dropped from the
    verdict by `candidates.gather`'s own filter. Two cached reads of the visit
    table stop that.

    A link with no visit row is dropped: its account cannot be established. A
    lookup that fails keeps the list: a filter that silently stopped the check
    whenever `dealer_master` was briefly unreachable would look like a quiet
    circle.
    """
    wanted = int(account_type_id or 0)
    if wanted <= 0 or not links:
        return links

    loop = asyncio.get_running_loop()
    try:
        from app.core.visit_db import get_visit_db

        db = get_visit_db()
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
        logger.info("Left %d neighbour(s) unembedded: not account type %d", dropped, wanted)
    return kept


def _failed_message(answer: "FraudCheck") -> str:
    """The one sentence for a check that could not be made."""
    if answer.read_errors:
        why = "; ".join(answer.read_errors)
    else:
        why = f"the judge did not answer: {answer.unavailable or 'no reason was given'}"
    return f"The check could not be made, so it will be tried again: {why}".rstrip(".") + "."


def _check_message(answer: "FraudCheck", found, judgement, has_link: bool, report=None) -> str:
    """One sentence saying what the check did, for the job's note and the log.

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


# --- head office ------------------------------------------------------------------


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

    Idempotent: `image_reviews` is keyed on the photograph and the filing, and
    `ReviewStore.open` widens the reason on a row already waiting and leaves a
    decided one alone, so a re-run opens nothing new.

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
    if not bool(settings.review_queue_enabled):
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
    return bool(settings.review_queue_enabled) and record_db_enabled(settings)


def _decided_review(image_id: str, settings=None, *, subject: str = "") -> Optional[Dict[str, Any]]:
    """This photograph's head office review, if somebody has already ruled on it.

    None when there is no review, when it is still open, or when it cannot be
    read: the caller then routes as usual, and `ReviewStore.open` leaves a decided
    row alone in any case. Synchronous (one read); never raises.
    """
    settings = settings or get_settings()
    if not bool(settings.review_queue_enabled):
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

"""Gate 4: the head office queue, and the one place a person overrules the machine.

    GET  /api/v1/review                    the queue, oldest first, with the
                                           counts behind it
    GET  /api/v1/review/{image_id}         one photograph, everything about it
    POST /api/v1/review/{image_id}         approve it, or uphold the flag
    POST /api/v1/review/{image_id}/reopen  take a decision off again

**Why there is a gate 4 at all.** Everything before this is arithmetic and model
time. Gate 0 reads the bytes for about four milliseconds and costs nothing. Gate
1 spends $0.002828 embedding and describing. Gate 2 spends $0.000776 asking
whether the photograph should be sent back, and on the live log it sends 56.6% of
875 checks back. Gate 3 spends between $0.0009 and $0.0045 judging a pair. Not one
of those five steps has a person in it, and two of their outcomes are serious
enough that nobody wanted them final: a fraud finding, which accuses a named field
executive of filing somebody else's photograph, and a challenge, which is a field
executive accusing the door of being wrong about theirs. This queue is where both
land, and it is the last gate before a photograph becomes a permanent floor
reading.

**Two grounds, one queue, and deliberately not a screen each.** A fraud finding
and a released challenge arrive here for opposite reasons -- the machine thinks
something is wrong, or a person thinks the machine was wrong -- but what a
reviewer has to DO about them is identical: look at the photograph, look at what
was said about it, and answer yes or no with a sentence. Splitting them would
have produced two backlogs to abandon instead of one. A photograph can carry both
grounds at once and that is normal: challenged in at the door, then flagged by
the fraud check, two independent reasons to look at it. `reason` is a list for
that reason. See `app/core/review_record.py`.

**Keyed on the photograph and not on the pair, which is the whole reason this
table exists beside `image_approvals`.** An approval is keyed on
`comparison_id`; a photograph that reaches head office BECAUSE IT WAS CHALLENGED
may have no comparison at all, because a dealer with no neighbours in the corpus
produces no pair and so no id to approve. `image_id` is the one identity every
gate of this pipeline shares. `image_approvals` keeps existing and keeps its own
meaning -- one reviewer's tick or cross on one PAIR, from the Side by side screen
-- and the two are not the same decision written twice.

**The queue is read oldest first, and every other log in this service is read
newest first.** That difference is the difference between a log and a worklist.
Nobody is waiting on `GET /compare`; somebody is waiting on this one, and has
been waiting longest for the row at the top. `IngestQueueStore.all` and
`ReviewStore.pending` settle the same disagreement the same way.

**Every row arrives ready to decide.** A reviewer opening a queue of forty needs
to see whose site it is, what the fraud check concluded, how similar the pair
scored, which door rule the objector says was wrong, and whether there is a
picture to look at -- and forty follow-up requests to find that out is a screen
nobody uses. So the joins happen here, server-side, in SEVEN batched queries for
the whole page and never one per row. That is not a preference:
`app/core/workflow_build.py` exists because a screen doing this join in the
browser kept stitching rows from four different photographs into one
plausible-looking run, and every joined field on this response is looked up by
the key it actually belongs to.

**The joins are decoration and the review row is the subject.** All seven are
wrapped and swallowed: a CRM that cannot be reached, or a comparison table a
deployment's login cannot see, must leave the queue readable with the names
missing rather than turn it into a 502 over a column. A null joined field always
means "the row it would have come from is not there", and never a decision.

**Nothing here is authenticated, and the note is what stands in for it.** The
`reviewer` name is whatever the caller sent. A decision with no sentence saying
why would therefore be untraceable and unarguable, and a rejection closes a
photograph for good -- gate 4 is the end of the line and nothing downstream
reopens it. That is why a blank note is a 400 on this route and not merely a
ValueError inside the store: it is the same rule a challenge is held to, for the
same reason. In place of authentication this service has `reopen`, an explicit
undo that somebody has to ask for.
"""
import logging
from typing import Any, Dict, Iterable, List, Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.comparison_record import TABLE as COMPARISONS_TABLE
from app.core.dealer_search import names_for
from app.core.intake_challenge import get_intake_challenge_store
from app.core.intake_photo import get_intake_photo_store
from app.core.intake_record import TABLE as INTAKE_TABLE
from app.core.pipeline_record import (
    STATE_CLEARED,
    STATE_CLOSED,
    STATE_IN_REVIEW,
    get_pipeline_store,
)
from app.core.job_store import get_job_store, visit_subject
from app.core.verdict_record import get_verdict_record_store
from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled
from app.core.review_record import MAX_NOTE_LENGTH, REASONS, get_review_store
from app.core.tamper_record import get_tamper_record_store
from app.models.schemas import ReviewDecision, ReviewItem, ReviewQueueResponse, TamperSummary

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "4. Head office review"

# The most rows one page hands back, however large a number is asked for. 200
# rather than the 500 the intake log allows, because every row here carries seven
# joined fields and a reviewer working a page of 200 is already in a queue nobody
# is keeping up with -- the number worth reading in that case is `depth`, which
# is counted over the whole table and is on every response.
MAX_PAGE = 200


# --- the joins ----------------------------------------------------------------
#
# Seven functions, one query each, every one of them taking the WHOLE page. None of
# them raises: see the module docstring on why a missing join is a blank column
# and not a 502. They are seven separate reads rather than one joined statement
# because the keys are genuinely different -- `image_id` for the pipeline row,
# `comparison_id` for the verdict, `intake_id` for the door, the objection and
# the thumbnail, and the dealer number for the name -- and a single statement
# would have had to pick one of them to drive off, which is precisely the mistake
# `app/core/workflow_build.py` was written about.


def _keys(rows: Iterable[Dict[str, Any]], field: str) -> List[str]:
    """The distinct non-empty values of one column across a page.

    Blank is dropped rather than passed through, and that matters more here than
    it looks. `comparison_id` and `intake_id` are CHAR(64) and Postgres blank-pads
    them, so an absent one is sixty-four spaces in the database and '' once
    `review_record.normalise` has stripped it. Sending that '' into an `IN` list
    would ask two tables for a row keyed on nothing, on every page, for every
    challenge with no pair behind it -- which is the ordinary case this queue
    exists for.

    Order is preserved rather than a `set` being handed back, so the parameter
    list a statement is built with is stable between identical requests and two
    runs of the same page produce the same plan and the same log line.
    """
    seen: List[str] = []
    for row in rows:
        value = str(row.get(field) or "").strip()
        if value and value not in seen:
            seen.append(value)
    return seen


def _verdicts(comparison_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """What gate 3 concluded about each pair on this page. ONE query.

    Three columns and not `SELECT *`: `image_comparisons` is the widest table in
    this schema -- sixty-odd columns, several of them whole paragraphs of model
    prose -- and a queue page needs the verdict, the kind and the score. Reading
    the rest would move kilobytes a row to render three cells.

    `similarity` is a DECIMAL and arrives as `Decimal`, which `float()` turns
    into the number the response model declares. It is NOT rounded here: the
    screen rounds it and the API does not, the same way every other similarity in
    this service is handed over raw.

    An id with no row is absent from the result rather than present with nulls,
    so a caller's `.get()` can tell "there is no comparison" from "there is one
    and it said nothing" -- and those two must render differently, because a null
    `verdict` is not `different` and must never draw as one.
    """
    if not comparison_ids:
        return {}
    try:
        placeholders = ", ".join(["%s"] * len(comparison_ids))
        rows = get_record_db().select(
            f"SELECT comparison_id, verdict, fraud_kind, similarity "
            f"FROM {COMPARISONS_TABLE} WHERE comparison_id IN ({placeholders})",
            comparison_ids,
        )
    except Exception as exc:  # noqa: BLE001 -- a blank column beats a 502
        logger.warning("Could not read the verdicts for this review page: %s", exc)
        return {}
    found: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("comparison_id") or "").strip()
        if not key:
            continue
        similarity = row.get("similarity")
        try:
            cosine = None if similarity is None else float(similarity)
        except (TypeError, ValueError):
            cosine = None
        found[key] = {
            "verdict": str(row.get("verdict") or "").strip() or None,
            "fraud_kind": str(row.get("fraud_kind") or "").strip() or None,
            "cosine": cosine,
        }
    return found


def _logged_verdicts(image_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The latest logged verdict of each photograph on this page. ONE query.

    `verdict_record` rows carry the verdict, every rule that fired and the facts.
    What a reviewer needs from them is flattened here: the verdict word, the kind
    and the reason of the first flagging rule (else the first rule that fired), and
    the names of every rule that fired. A photograph never judged is absent.
    """
    if not image_ids:
        return {}
    try:
        stored = get_verdict_record_store().for_ids(image_ids)
    except Exception as exc:  # noqa: BLE001 -- a blank column beats a 502
        logger.warning("Could not read the logged verdicts for this review page: %s", exc)
        return {}
    found: Dict[str, Dict[str, Any]] = {}
    for key, row in stored.items():
        fired = [one for one in (row.get("rules") or []) if isinstance(one, dict)]
        flagging = [one for one in fired if one.get("outcome") in ("fraud", "suspected")]
        lead = (flagging or fired or [{}])[0]
        facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
        found[key] = {
            "verdict": str(row.get("verdict") or "").strip() or None,
            "fraud_kind": (str(lead.get("kind") or facts.get("judge_kind") or "").strip()
                           if (flagging or row.get("verdict") in ("fraud", "suspected"))
                           else "") or None,
            "rules": [str(one.get("name") or one.get("id") or "") for one in fired
                      if one.get("name") or one.get("id")],
            "reason": str(lead.get("reason") or "").strip(),
            "comparison_id": str(facts.get("comparison_id") or "").strip(),
        }
    return found


def _intakes(intake_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The door's own row behind each review on this page. ONE query.

    `primary_reason` is the rule that carried the refusal, and it is the thing a
    reviewer looking at a released photograph actually needs: the objector says
    the door was wrong, and this is what the door was wrong about. `dealer_id`
    comes along with it because the intake row is the earliest thing in this
    pipeline that records an account, and so the cheapest place to learn whose
    site a photograph is when no pipeline row was ever written for it.

    A blank is handed back as None rather than as '': on a NOT NULL DEFAULT ''
    column the empty string means the door recorded no primary reason, which is a
    different fact from a rule whose name is the empty string.
    """
    if not intake_ids:
        return {}
    try:
        placeholders = ", ".join(["%s"] * len(intake_ids))
        rows = get_record_db().select(
            f"SELECT intake_id, primary_reason, dealer_id "
            f"FROM {INTAKE_TABLE} WHERE intake_id IN ({placeholders})",
            intake_ids,
        )
    except Exception as exc:  # noqa: BLE001 -- see `_verdicts`
        logger.warning("Could not read the intake rows for this review page: %s", exc)
        return {}
    found: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("intake_id") or "").strip()
        if not key:
            continue
        found[key] = {
            "primary_reason": str(row.get("primary_reason") or "").strip() or None,
            "dealer_id": str(row.get("dealer_id") or "").strip(),
        }
    return found


def _objections(intake_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The objector's own sentence for each challenge on this page. ONE query.

    `IntakeChallengeStore.for_ids` is the batched shape the Turned away screen
    already reads its objections with, so this is a call rather than a second
    copy of the query. What matters out of it here is `reason`: the field
    executive's words about why the refusal was wrong, which is the only piece of
    human evidence a reviewer has on a challenge row, and the reason the challenge
    route refuses to record a blank one.

    Never raises, like every join on this page. An objection that could not be
    read leaves the sentence blank on a row the reviewer can still decide.
    """
    if not intake_ids:
        return {}
    try:
        return get_intake_challenge_store().for_ids(intake_ids)
    except Exception as exc:  # noqa: BLE001 -- see `_verdicts`
        logger.warning("Could not read the objections for this review page: %s", exc)
        return {}


def _pipeline_rows(image_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Where each photograph on this page has got to. ONE query.

    Read first of all for `dealer_id`, because it is the only account in this
    schema keyed on the PHOTOGRAPH rather than on a check or a pair, and so the
    right answer where the three disagree.

    Never raises, and this one has a second reason beyond the general one:
    `image_pipeline` is a new table, and a deployment whose login cannot create it
    would otherwise turn a working head office queue into a 502 over a column of
    dealer names.
    """
    if not image_ids:
        return {}
    try:
        return get_pipeline_store().for_ids(image_ids)
    except Exception as exc:  # noqa: BLE001 -- see `_verdicts`
        logger.warning("Could not read the pipeline rows for this review page: %s", exc)
        return {}


def _tampers(image_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """The newest tamper check on each photograph of this page. ONE query.

    What stands behind a `tamper` ground: which of the four checks reached the
    bar, and the model's own sentence about what it saw. Read for every row and
    not only the ones carrying the ground, because a photograph here for a fraud
    finding may have a `possible` against it that never raised anything, and that
    is worth a reviewer's eye.

    Never raises, like every join on this page.
    """
    if not image_ids:
        return {}
    try:
        return get_tamper_record_store().for_ids(image_ids)
    except Exception as exc:  # noqa: BLE001 -- see `_verdicts`
        logger.warning("Could not read the tamper checks for this review page: %s", exc)
        return {}


def _tamper_summary(row: Optional[Dict[str, Any]]) -> Optional[TamperSummary]:
    """A stored tamper row as the response model, or None when there is none."""
    if not row:
        return None
    return TamperSummary(
        flagged=bool(row.get("flagged")),
        flags=list(row.get("flags") or []),
        labels=list(row.get("labels") or []),
        levels=dict(row.get("levels") or {}),
        evidence=row.get("evidence") or "",
        answered=bool(row.get("answered")),
        checked_at=row.get("checked_at"),
        model=row.get("model") or "",
    )


def _photos(intake_ids: List[str]) -> set:
    """Which checks on this page kept a thumbnail. ONE query.

    Asked before the page is drawn rather than discovered per frame, exactly as
    the intake log asks it: a reviewer told to decide without a picture should be
    told that is why, and a screen pointing an image tag at a 404 tells them
    nothing. A refusal drops the bytes as soon as it has answered -- which is what
    makes it cost $0.000776 and leave nothing behind -- so false here is the
    ordinary answer for any check taken before `INTAKE_PHOTO_ENABLED` was on.
    """
    if not intake_ids:
        return set()
    try:
        return get_intake_photo_store().have(intake_ids)
    except Exception as exc:  # noqa: BLE001 -- see `_verdicts`
        logger.warning("Could not read the thumbnails for this review page: %s", exc)
        return set()


def _dealer_names(dealer_ids: Iterable[str]) -> Dict[str, str]:
    """The account name behind each number on this page. ONE query, and never fatal.

    `names_for` takes rows rather than ids, so the numbers are wrapped back into
    the one-key dicts it expects. It already swallows its own failures -- a label
    must not fail a list -- and the empty dict it hands back when the CRM cannot
    be reached leaves every `dealer_name` null with the numbers still on the rows.
    """
    wanted = [{"dealer_id": one} for one in dealer_ids if one]
    if not wanted:
        return {}
    return names_for(wanted)


def _dealer_of(row: Dict[str, Any],
               pipeline: Dict[str, Dict[str, Any]],
               intakes: Dict[str, Dict[str, Any]]) -> str:
    """Whose site this photograph is, from the first source that knows.

    The pipeline row first, because it is keyed on the photograph and is the one
    place in this schema holding an account against `image_id` itself. The intake
    row second, because the door is the earliest gate that records an account and
    has one for everything that came in through `POST /main/ingest`. Empty last,
    and empty is honest: a photograph uploaded by hand carries no account at all,
    which is not the same as an account nobody recognises.
    """
    image_id = str(row.get("image_id") or "").strip()
    from_pipeline = str((pipeline.get(image_id) or {}).get("dealer_id") or "").strip()
    if from_pipeline:
        return from_pipeline
    intake_id = str(row.get("intake_id") or "").strip()
    return str((intakes.get(intake_id) or {}).get("dealer_id") or "").strip()


def _dossier(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every join for one page, gathered once. Seven queries, whatever the page size.

    Called as ONE unit inside the threadpool rather than awaited seven times over,
    because all seven are blocking database reads and the shape that matters is
    "one page, one trip into the pool". Seven `run_in_threadpool` calls would be seven
    context switches to draw one list.

    The dealer names are resolved LAST, off the numbers the earlier joins found,
    which is why they are not gathered alongside them: a review row carries no
    dealer of its own, and the number has to come off the pipeline row or the
    intake row before there is anything to look a name up by. That is the one
    genuine dependency between the seven, and it is the reason this is a sequence
    rather than a fan-out -- which it would not be allowed to be in any case, the
    rule in this codebase being that runs are sequential everywhere.
    """
    verdicts = _verdicts(_keys(rows, "comparison_id"))
    intake_ids = _keys(rows, "intake_id")
    intakes = _intakes(intake_ids)
    objections = _objections(intake_ids)
    image_ids = _keys(rows, "image_id")
    pipeline = _pipeline_rows(image_ids)
    tampers = _tampers(image_ids)
    photos = _photos(intake_ids)
    dealers = {_dealer_of(row, pipeline, intakes) for row in rows}
    return {
        "verdicts": verdicts,
        "logged": _logged_verdicts(image_ids),
        "intakes": intakes,
        "objections": objections,
        "pipeline": pipeline,
        "tampers": tampers,
        "photos": photos,
        "names": _dealer_names(dealers),
    }


def _item(row: Dict[str, Any], dossier: Dict[str, Any]) -> ReviewItem:
    """One stored review plus everything joined onto it, as the response model.

    Built field by field rather than by splatting the stored row, and not out of
    caution. `review_record.normalise` hands the grounds back twice on purpose --
    once as `reason`, the joined cell the column actually holds, and once as
    `reasons`, the same fact split -- and the response model wants the SPLIT one
    under the singular name the DDL gave the column. Splatting would put the
    joined string into a `List[str]`, where pydantic would either refuse the row
    or quietly turn one ground into a list of its characters.

    `decision` is carried through untouched as True, False or None, and the None
    has to survive every layer: it IS the open queue, and anything that coerced
    it to False would report every waiting photograph as rejected by head office.
    """
    image_id = str(row.get("image_id") or "").strip()
    comparison_id = str(row.get("comparison_id") or "").strip()
    intake_id = str(row.get("intake_id") or "").strip()
    verdict = dossier["verdicts"].get(comparison_id) or {}
    logged = (dossier.get("logged") or {}).get(image_id) or {}
    comparison_id = comparison_id or logged.get("comparison_id") or ""
    intake = dossier["intakes"].get(intake_id) or {}
    objection = dossier["objections"].get(intake_id) or {}
    dealer_id = _dealer_of(row, dossier["pipeline"], dossier["intakes"])
    return ReviewItem(
        image_id=image_id,
        reason=list(row.get("reasons") or []),
        comparison_id=comparison_id,
        intake_id=intake_id,
        opened_at=row.get("opened_at"),
        decision=row.get("decision"),
        reviewer=row.get("reviewer") or "",
        # The objector's sentence fills `note` ONLY where head office has not
        # written one of its own, and never over the top of one. Two people write
        # into this field's neighbourhood -- the field executive who objected and
        # the reviewer who ruled -- and the reviewer's words are the decision
        # while the objector's are the evidence for it, so the decision wins where
        # both exist. An undecided row has no reviewer note by construction
        # (`open()` forces the column blank), so in practice this only ever fills
        # a cell that would otherwise be empty, and it is what makes a challenge
        # row decidable without a second call to the intake log.
        note=row.get("note") or objection.get("reason") or "",
        decided_at=row.get("decided_at"),
        dealer_id=dealer_id,
        dealer_name=dossier["names"].get(dealer_id),
        # The photograph's latest logged verdict is the one the queue was opened
        # on; the pair's own columns fill in only where it was never logged.
        verdict=logged.get("verdict") or verdict.get("verdict"),
        fraud_kind=logged.get("fraud_kind") or verdict.get("fraud_kind"),
        cosine=verdict.get("cosine"),
        rules=list(logged.get("rules") or []),
        judge_reason=logged.get("reason") or "",
        primary_reason=intake.get("primary_reason"),
        has_photo=bool(intake_id) and intake_id in dossier["photos"],
        tamper=_tamper_summary((dossier.get("tampers") or {}).get(image_id)),
    )


def _flat_counts(counted: Dict[str, Any]) -> Dict[str, int]:
    """`ReviewStore.counts()` flattened into the plain integer map the model declares.

    The store answers with a nested `reasons` bucket per ground, which is the
    right shape for the store and the wrong shape for a `Dict[str, int]`.
    Flattened as `<ground>_open` and `<ground>_total` rather than dropped, because
    how many of each ground are open is the number that says whether the two
    halves of this queue are being worked at the same rate: a header showing one
    `open` figure cannot tell forty untouched fraud findings from forty untouched
    challenges, and those are different problems with different people to chase.

    **The per-ground numbers do not add up to the totals, deliberately.** A
    photograph challenged in and then flagged carries both grounds and is counted
    under both, so no combined per-ground figure is reported -- it would be a
    number with no meaning. `ReviewStore.counts` argues the same point at length.

    Every value is forced through `int` with its own guard rather than trusted:
    the counts arrive from `COUNT(*) FILTER`, which returns whatever the driver
    makes of a bigint, and one unconvertible value must not lose the whole header.
    """
    flat: Dict[str, int] = {}
    for key in ("open", "approved", "rejected", "total"):
        flat[key] = _count(counted.get(key))
    for ground, bucket in (counted.get("reasons") or {}).items():
        label = str(ground or "").strip()
        if not label:
            continue
        for half in ("open", "total"):
            flat[f"{label}_{half}"] = _count((bucket or {}).get(half))
    return flat


def _count(value: Any) -> int:
    """A count, or zero. Never an exception on the way to a header."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _total_for(counted: Dict[str, int], reason: Optional[str],
               decided: Optional[bool]) -> int:
    """How many rows match this page's filter, read off the counts already in hand.

    No second query, and no second copy of the reason match. `ReviewStore.count`
    filters on `decided` alone and cannot be asked about a ground, and a
    `SELECT COUNT(*)` written here would be a third spelling of the store's
    whole-token LIKE pattern -- the kind of duplication that goes wrong quietly
    and is then wrong only in the pager. The counts statement has already answered
    both questions for every known ground, so this is arithmetic on numbers
    already fetched.

    **A ground outside `REASONS` falls back to the unfiltered totals rather than
    to zero.** `ReviewStore.open` accepts a label this build has never heard of,
    so a page filtered on one can legitimately come back with rows on it, and
    reporting a total of zero beside them would read as a broken pager rather
    than as a vocabulary that has moved on. An over-count that lets somebody page
    into an empty tail is the better failure of the two.
    """
    ground = str(reason or "").strip()
    if ground and ground in REASONS:
        total = counted.get(f"{ground}_total", 0)
        still_open = counted.get(f"{ground}_open", 0)
    else:
        total = counted.get("total", 0)
        still_open = counted.get("open", 0)
    if decided:
        return max(0, total - still_open)
    return still_open


# --- the routes ---------------------------------------------------------------
#
# ROUTE ORDER, checked. FastAPI matches in declaration order, so a literal path
# that could also be read as a path parameter has to be declared FIRST. The only
# literal path on this router is "" -- the collection itself -- and it is declared
# at the top, above `/{image_id}`. `/{image_id}/reopen` cannot be swallowed by
# `/{image_id}` because it carries a second segment, and it is a POST to a path
# the GET handler does not answer in any case. So nothing here is at risk today.
# The order is written down because the hazard is in what comes next: whoever
# adds a literal `/review/counts` or `/review/export` must put it ABOVE
# `/{image_id}`, where otherwise it becomes a review of a photograph named
# "counts" and 404s for ever with nothing in the log to say why.


@router.get("", response_model=ReviewQueueResponse, tags=[TAG])
async def list_reviews(
    limit: int = Query(50, ge=1, le=MAX_PAGE, description="How many rows to return"),
    offset: int = Query(0, ge=0, description="How many rows to skip"),
    reason: Optional[str] = Query(
        None,
        description="Only rows opened on this ground -- `challenge` or `fraud`. Matched "
                    "against one whole entry inside the joined column, in the database, so a "
                    "photograph carrying both grounds appears under either.",
    ),
    decided: Optional[bool] = Query(
        None,
        description="Omit it, or send false, for the QUEUE: the undecided rows, oldest "
                    "first. Send true for the log of decisions already taken, newest first. "
                    "There is deliberately no option for both at once -- a mixed list has no "
                    "honest single order, and `counts` already reports the decided totals.",
    ),
):
    """The head office queue: photographs waiting on a person, oldest first.

    **Oldest first, because somebody is waiting.** Every undecided row is a
    photograph that has passed everything the machine can decide and is held out
    of `floor_readings` until a human says something, so the row at the top is the
    one that has been held longest. This is the opposite order from the verdict
    log and the intake log, both read newest first, and the difference is the
    difference between a log and a worklist.

    **`counts`, `depth` and `oldest` are computed over the WHOLE table and not
    over this page.** That is the entire point of them: a `reason` filter or a
    `limit` of ten must not be able to make a backlog look shallow. `depth` is the
    number of photographs waiting on a person, and an `oldest` that stops moving
    while `depth` stays put is exactly what an abandoned queue looks like from
    outside -- it is the only way this service can see that nobody is reviewing.

    **Every row arrives decidable.** The dealer and its name, the fraud verdict
    with its kind and its cosine where there is a pair, the door rule the objector
    says was wrong and the sentence they said it in, and whether a photograph can
    be shown at all -- joined server-side in seven batched queries for the page.
    See the module docstring, and `app/core/workflow_build.py` for what happens
    when that join is done in the browser instead.

    **No record database is an empty list with `saving` false, not a 503.** This
    screen is a legitimate thing to open against a deployment that stores nothing,
    and it should say the queue is not being kept rather than fail.
    `REVIEW_QUEUE_ENABLED` is deliberately NOT consulted here either: it governs
    whether the gates OPEN rows, and a queue filled while it was on has to stay
    readable and decidable after it is turned off, or every row in it is stranded.
    """
    if not record_db_enabled():
        return ReviewQueueResponse(limit=limit, offset=offset, reason=reason, saving=False)

    store = get_review_store()
    try:
        if decided:
            rows = await run_in_threadpool(store.all, limit, offset, reason, True)
        else:
            # `pending` and `all(decided=False)` return the same rows in the same
            # order; `pending` is the name that says what it is for.
            rows = await run_in_threadpool(store.pending, limit, offset, reason)
        counted = await run_in_threadpool(store.counts)
        oldest = await run_in_threadpool(store.oldest)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    dossier = await run_in_threadpool(_dossier, rows)
    flat = _flat_counts(counted)
    return ReviewQueueResponse(
        items=[_item(row, dossier) for row in rows],
        total=_total_for(flat, reason, decided),
        counts=flat,
        # Straight off the counts rather than a second call to `depth()`: the
        # store computes them from the same `decision IS NULL` and one round trip
        # is enough for a header.
        depth=flat.get("open", 0),
        oldest=oldest,
        limit=limit,
        offset=offset,
        reason=reason,
        saving=True,
    )


@router.get("/{image_id}", response_model=ReviewItem, tags=[TAG])
async def get_review(image_id: str):
    """One photograph's review row, with everything joined onto it.

    The same seven joins the list does, run for a page of one. Written that way on
    purpose rather than as a second and cheaper code path: a detail view that
    assembled its fields differently from the list view is how a screen ends up
    showing one thing in the table and another in the panel beside it, and the
    price of the consistency is five primary-key lookups on a request a person
    made by clicking a single row.

    404 means no review was ever opened for this photograph, which is the ordinary
    answer for almost everything in the corpus -- gate 4 is reached only by a
    fraud finding or by a released challenge. It is NOT the same as a photograph
    that was reviewed and let through; that one has a row, with `decision` true.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so no reviews are kept.",
        )
    try:
        row = await run_in_threadpool(get_review_store().get, image_id)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if row is None:
        raise HTTPException(status_code=404,
                            detail="No review has been opened for that image.")
    dossier = await run_in_threadpool(_dossier, [row])
    return _item(row, dossier)


@router.post("/{image_id}", response_model=ReviewItem, status_code=status.HTTP_200_OK,
             tags=[TAG])
async def decide_review(image_id: str, decision: ReviewDecision):
    """Head office rules: the photograph goes through, or the flag stands.

    **A blank note is a 400.** This row is the only record anywhere of why a
    flagged photograph was let through, or why an objecting field executive was
    overruled -- there is no history table beside it, and `image_approvals` holds
    a different fact about a different key. A rejection here is final: gate 5
    never sees the photograph, nothing downstream reopens it, and `closed` is the
    end of the line. A `no` with no sentence behind it cannot be argued with by
    the person it lands on, and cannot be fitted against later by anybody
    re-examining the rules. It is also the only control there is on an
    unauthenticated queue, where the name against a decision is whatever the
    caller typed. A challenge is held to exactly the same rule, and this is the
    answer to it.

    **404 means there is no OPEN review**, and it covers two cases that read the
    same way to a caller: nothing ever opened a row for this photograph, or the
    row has already been decided. Deciding twice does not overwrite, on purpose --
    reversing a ruling is `POST /review/{image_id}/reopen` and then deciding
    again, so that a reversal is something somebody asked for rather than
    something that happened because a button was pressed twice.

    **The pipeline row moves with the decision**: `cleared` on a tick, which is
    the state gate 5 admits from, and `closed` on a cross, which is terminal.
    That write is never fatal. The decision is the thing this route exists to
    record and it is saved by the time the state is touched; a funnel row that
    could not be written leaves a photograph whose review says approved and whose
    state still says `in_review`, which is a visible discrepancy somebody can put
    right, where a 500 would have lost the ruling and asked the reviewer to make
    it a second time.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to decide.",
        )
    note = str(decision.note or "").strip()
    if not note:
        raise HTTPException(
            status_code=400,
            detail="A head office decision needs a note saying why -- a rejection closes a "
                   "photograph for good and an approval overrides the fraud check, and "
                   "neither can be argued with afterwards without a sentence.",
        )
    if len(note) > MAX_NOTE_LENGTH:
        # Refused rather than silently truncated. The column holds 1024 characters
        # and the store would cut it there, and the reviewer would never learn
        # that the half of their reasoning that mattered is not in the row.
        raise HTTPException(
            status_code=400,
            detail=f"The note is longer than the {MAX_NOTE_LENGTH} characters the column "
                   f"holds. Shorten it rather than let it be cut.",
        )

    try:
        decided = await run_in_threadpool(
            _decide,
            image_id,
            bool(decision.approved),
            str(decision.reviewer or "").strip(),
            note,
        )
    except ValueError as exc:
        # The store's own guards, which the two checks above should already have
        # caught. Surfaced as a 400 rather than allowed to become a 500, because
        # every one of them is something wrong with the request.
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if decided is None:
        raise HTTPException(
            status_code=404,
            detail="No open review for that image -- it was never queued, or it has already "
                   "been decided. Reopen it first to rule on it again.",
        )

    await run_in_threadpool(
        _move_pipeline, image_id, STATE_CLEARED if decision.approved else STATE_CLOSED
    )
    if decision.approved:
        await run_in_threadpool(_add_stage_job, image_id)
    dossier = await run_in_threadpool(_dossier, [decided])
    return _item(decided, dossier)


def _add_stage_job(image_id: str) -> None:
    """An approval sends the photograph on to the stage step. Never fatal.

    The visit is read off the photograph's pipeline row. A rejection adds nothing:
    `closed` is the end of the line.
    """
    try:
        row = get_pipeline_store().get(image_id) or {}
        link = str(row.get("source_url") or "")
        dh_id = row.get("dh_id")
        get_job_store().add(
            "stage",
            subject=visit_subject(dh_id, link, image_id),
            image_id=image_id,
            dh_id=dh_id,
            source_url=link,
            dealer_id=str(row.get("dealer_id") or ""),
            post_user=str(row.get("post_user") or ""),
            meta={"released_by": "review"},
        )
    except Exception as exc:  # noqa: BLE001 -- the ruling is saved; a job can be re-added
        logger.warning("Could not add a stage job for the approved photograph %s: %s",
                       image_id, exc)


def _decide(image_id: str, approved: bool, reviewer: str,
            note: str) -> Optional[Dict[str, Any]]:
    """`ReviewStore.decide` with its keyword arguments bound.

    `run_in_threadpool` passes positional arguments only, and `decide` takes
    `approved`, `reviewer` and `note` keyword-only -- deliberately, so that a
    caller cannot write `decide(image_id, True)` and have the tick land in the
    wrong column. A `lambda` would do the same job in one line; a named function
    keeps the arguments visible in a traceback, which on the one route in this
    service that records a human decision is worth the four extra lines.
    """
    return get_review_store().decide(
        image_id, approved=approved, reviewer=reviewer, note=note
    )


@router.post("/{image_id}/reopen", response_model=ReviewItem,
             status_code=status.HTTP_200_OK, tags=[TAG])
async def reopen_review(
    image_id: str,
    reason: str = Query(
        "",
        description="An extra ground to file the reopening under, widened into the grounds "
                    "already on the row rather than replacing them. Optional -- a reopening "
                    "with nothing new to say keeps the grounds the row was queued for.",
    ),
):
    """Take a decision off and put the photograph back on the queue. The explicit undo.

    For the cases a person asks for by hand: a tick pressed on the wrong row, an
    approval that a later visit turned out to change the reading of, an upheld
    flag somebody wants a second opinion on. It exists because `decide` refuses to
    overwrite, and something has to be able to reverse a ruling -- the choice is
    between a reversal somebody asked for and a reversal that happens when a
    button is pressed twice, and this service takes the first.

    **`opened_at` moves to now and the earlier sentence stays.** The wait ended
    when head office ruled, and a reopening starts a new one, so a photograph
    decided in March and reopened in September does not sit permanently at the
    head of a queue ordered by how long people have been waiting. But `reviewer`,
    `note` and `decided_at` are left exactly where they were: they are the only
    record anywhere that a ruling ever happened, and tidying them away would
    destroy the evidence of the very thing being reversed. A row with a null
    `decision` and a populated `decided_at` reads correctly -- somebody ruled at
    that moment, and the ruling has since been taken off.

    **404 means there is no decision here to undo.** No row at all, or a row that
    is already open, and the second is not an oversight: a photograph already
    waiting is already where a reopening would put it, and touching it would reset
    `opened_at` and send a row queued since Tuesday to the back of the line for
    nothing.

    The pipeline row goes back to `in_review`, because that is the state the
    photograph is actually in again. Leaving it at `cleared` after undoing the
    approval would put a photograph in the funnel's "through" column that nothing
    has cleared, and the funnel is the one place a stalled pipeline is visible.
    Never fatal, for the reason the decision's own move is not.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so there is nothing to reopen.",
        )
    try:
        reopened = await run_in_threadpool(
            _reopen, image_id, str(reason or "").strip()
        )
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if reopened is None:
        raise HTTPException(
            status_code=404,
            detail="No decided review for that image -- there is nothing here to undo.",
        )
    await run_in_threadpool(_move_pipeline, image_id, STATE_IN_REVIEW)
    dossier = await run_in_threadpool(_dossier, [reopened])
    return _item(reopened, dossier)


def _reopen(image_id: str, reason: str) -> Optional[Dict[str, Any]]:
    """`ReviewStore.reopen` with its keyword-only `reason` bound. See `_decide`."""
    return get_review_store().reopen(image_id, reason=reason)


def _move_pipeline(image_id: str, state: str) -> None:
    """Move the photograph's funnel row to follow a decision. NEVER fatal.

    The ruling is already saved by the time this runs, and this row is a note
    about work that has happened anyway -- the same bargain every log write in
    this service makes, and the reason `PipelineStore.mark` swallows its own
    failures rather than raising. What is caught here is the layer above it: a
    record database that is unreachable raises on connect, before any statement is
    attempted, and that must not turn a recorded ruling into a 500 that asks the
    reviewer to make it again.

    `PIPELINE_STATE_ENABLED` off means nothing is keeping the funnel at all, so
    there is no row to move and writing one here would create the single row in an
    otherwise empty table -- a funnel showing one photograph, at gate 4, out of
    eleven thousand. Skipped and logged at debug rather than at warning: it is a
    deployment saying it does not want this table, not a failure.
    """
    if not get_settings().pipeline_state_enabled:
        logger.debug("PIPELINE_STATE_ENABLED is off, so %s was not moved to %s",
                     image_id, state)
        return
    try:
        get_pipeline_store().mark(image_id, state)
    except Exception as exc:  # noqa: BLE001 -- a ruling outlives its funnel row
        logger.warning("Recorded the decision on %s but could not move it to %s: %s",
                       image_id, state, exc)

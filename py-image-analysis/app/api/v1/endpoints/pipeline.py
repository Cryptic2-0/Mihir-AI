"""Where every photograph got to, and the funnel that says where the pipeline stops.

    GET /api/v1/pipeline             the whole cursor: filter by state, by
                                     account, and by how long a row has been sat
                                     still
    GET /api/v1/pipeline/{image_id}  one photograph's row

**The counts are the point of this and the list is the detail underneath them.**
Nine numbers, one per state, computed over the whole table in a single statement
and never over the page, so no filter and no small `limit` can make a stall look
like an empty pipeline. Read as a shape rather than as nine figures they say
which gate has stopped working:

    described    piling up   the door is not being asked. Gate 1 paid $0.002828
                             to embed and describe, and nothing has ruled on it.
    queued_fraud piling up   the drainer is not running. Start the auto watcher;
                             the ingest worker starts and stops with it.
    held         piling up   the door is refusing, which is either it doing its
                             job -- 56.6% of 875 live checks -- or it refusing
                             too much, and only the reason mix on the intake log
                             can tell those apart.
    in_review    piling up   nobody is working the head office queue, and every
                             row in it is a photograph held out of a floor
                             reading until a person says something.
    rejected_local           free. Gate 0 read the bytes locally in about four
                             milliseconds and they were not an image.

**This table is derived, and it is kept anyway for two reasons.** Every state
here could in principle be recovered by joining `image_intake`,
`image_intake_challenges`, `image_ingest_queue`, `image_comparisons`,
`image_reviews` and `floor_readings`. The first reason not to is
`app/core/workflow_build.py`, which exists because that join was being done in a
browser and kept stitching rows from four different photographs into one
plausible-looking run. The second is not a convenience at all: with
`INGEST_PROBE_BEFORE_GATE` on, a REFUSED photograph now has a vector, so the
vector store can no longer be asked "is this one past the door" -- it will say
yes about an image the door sent back. `state` is what answers that question
instead, and a photograph at `held` must come back refused from its stored
verdict having spent nothing. `saving: false` on this response therefore is not
just an empty page: it says nothing is keeping the state, which with the probe
ahead of the gate is the configuration in which a second POST of a refused link
launders the refusal into an accept.

**Nothing here writes.** Every gate marks its own row as it moves a photograph
on -- the intake route, the ingest worker, `auto_watch._process`, the head office
endpoint and the stage source -- and these two routes only read what they wrote.
There is no route to set a state by hand, deliberately: a cursor somebody can
type into is a cursor that stops meaning anything the first time it is used to
tidy a row up.

**`seconds_in_state` is computed at read time and is the number to sort a
worklist by.** `stuck_for_s` is the same question asked in the database, and it
is the one filter here with teeth: it excludes the three terminal states and
returns what is left OLDEST first, because that call is a worklist and the row
that has waited longest is the one to work on. See `TERMINAL_STATES` in
`app/core/pipeline_record.py` for which states count as finished and, more to the
point, which deliberately do not -- `held`, `in_review` and `cleared` are all
chaseable, and all three are where this pipeline actually stalls.
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core import cache

from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.core.dealer_search import names_for
from app.core.pipeline_record import (
    ALL_STATES,
    STATE_CORPUS,
    TABLE,
    TERMINAL_STATES,
    get_pipeline_store,
)
from app.core.record_db import get_record_db, record_db_enabled
from app.core.tamper_record import get_tamper_record_store
from app.models.schemas import PipelineItem, PipelineResponse, TamperSummary

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "Pipeline"

# The most rows one page hands back, however large a number is asked for. 500,
# the same ceiling the intake log takes, because a row here is eleven small
# columns and one joined name rather than the sixty a verdict carries -- this is
# the cheapest list in the service and the one most likely to be read whole while
# somebody is working out where a batch went.
MAX_PAGE = 500

# The timestamps in this table are local strings written by `datetime.now()`,
# '%Y-%m-%d %H:%M:%S', like every other timestamp this service has ever written.
# `seconds_in_state` parses them back with the same format and against the same
# clock; a UTC one anywhere in the chain would put every row five and a half
# hours out, which on a fifteen-minute stuck window is the difference between
# every row and none of them.
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def _seconds_in_state(entered_at: Optional[str]) -> Optional[float]:
    """How long this row has been sitting where it is, in seconds. None when unknown.

    **Null and not zero when `entered_at` is missing or unreadable.** An unknown
    start is not an age of nothing: zero would sort a row with no timestamp to the
    freshest end of a worklist, which is the exact opposite of what it is -- a row
    no query can date is the first thing worth looking at, and `stuck_for_s` in
    the store includes it for that reason.

    A negative age is handed back as it is rather than floored at zero. It means
    the row was stamped by a clock ahead of this one, which is a real fault worth
    seeing on the screen: the store's stuck-window cutoff is computed from this
    same local clock, so a disagreement between the application's machine and
    whatever wrote the row makes every window here wrong by the difference.
    """
    text = str(entered_at or "").strip()
    if not text:
        return None
    try:
        stamped = datetime.strptime(text.replace("T", " ")[:19], TIMESTAMP_FORMAT)
    except (TypeError, ValueError):
        # A row holding something that is not one of our own timestamps. Logged at
        # debug and not at warning: it is one cell of one row, the state beside it
        # is still true, and a page of them should not fill the log.
        logger.debug("Could not read entered_at %r as a timestamp", entered_at)
        return None
    return (datetime.now() - stamped).total_seconds()


def _tampers(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The newest tamper check on each photograph of the page. ONE query, never fatal.

    Decoration, like the dealer name: a table this login cannot read must leave
    the list readable with the column blank rather than fail it.
    """
    image_ids = [str(row.get("image_id") or "").strip() for row in rows]
    image_ids = [image_id for image_id in image_ids if image_id]
    if not image_ids:
        return {}
    try:
        return get_tamper_record_store().for_ids(image_ids)
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.warning("Could not read the tamper checks for this pipeline page: %s", exc)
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


def _item(row: Dict[str, Any], names: Dict[str, str],
          tampers: Optional[Dict[str, Dict[str, Any]]] = None) -> PipelineItem:
    """One stored row as the response model, with the age and the name added.

    Built field by field rather than by splatting: `normalise` hands back
    `visit_date` and `intake_id`, which are columns of the table and are
    deliberately not on the response -- the first is carried for whatever
    reconciles against the CRM and the second is an id a screen has no use for --
    and a splat would depend on pydantic's extra-field behaviour to drop them,
    which is not a thing to depend on.

    `released` is passed straight through as True, False or None, and the None has
    to survive: null means nobody ever objected to this photograph, which is the
    answer for very nearly all of them, and a screen drawing a cross for it would
    be inventing a decision nobody took.
    """
    dealer_id = str(row.get("dealer_id") or "").strip()
    image_id = str(row.get("image_id") or "").strip()
    return PipelineItem(
        tamper=_tamper_summary((tampers or {}).get(image_id)),
        image_id=image_id,
        state=str(row.get("state") or "").strip(),
        entered_at=row.get("entered_at"),
        seconds_in_state=_seconds_in_state(row.get("entered_at")),
        source_url=str(row.get("source_url") or ""),
        dealer_id=dealer_id,
        dealer_name=names.get(dealer_id),
        dh_id=row.get("dh_id"),
        post_user=str(row.get("post_user") or ""),
        released=row.get("released"),
        last_error=str(row.get("last_error") or ""),
    )


def _dealer_names(rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """The account name behind every number on the page. ONE query, never fatal.

    `names_for` takes the rows themselves and reads `dealer_id` off each, which
    is why this is a call rather than a loop: one indexed lookup for the whole
    page, the same shape the intake log and the verdict log both use. It swallows
    its own failures -- a label must not fail a list -- so a CRM that cannot be
    reached leaves every `dealer_name` null with the numbers still on the rows.

    Worth remembering what that lookup is NOT: `dealerhistory.selfieimage_s3` is
    unindexed and any lookup by link there is a four-second scan of 3.3 million
    rows. This is a lookup by dealer number against `dealer_master`, which is a
    different table and a different question.
    """
    if not rows:
        return {}
    return names_for(rows)


def _matching_total(state: Optional[str], dealer_id: Optional[str],
                    stuck_for_s: Optional[int], counted: Dict[str, int],
                    seen: int) -> int:
    """How many rows match this page's filters. One COUNT(*), and never fatal.

    **This mirrors `PipelineStore.all`'s WHERE clause, and that duplication is
    deliberate and is a debt.** The store has `count(state)`, which filters on the
    state alone, and `counts()`, which filters on nothing -- neither can answer
    "how many rows match a dealer and a stuck window", and a pager that reported
    the state total beside a page narrowed by two more filters would be a wrong
    number rendered as an authoritative one. The right home for this is a
    `count_matching` on the store beside the query it duplicates; it is written
    here because this pass owns the routes and not the record module. Whoever
    moves it should delete this function rather than leave two.

    Everything it needs is public -- `TABLE`, `STATES`, `TERMINAL_STATES` -- so
    the vocabulary cannot drift even while the clause can. The three rules
    mirrored are: a state outside `STATES` narrows to NOTHING rather than being
    ignored, a stuck window excludes the terminal states, and a row with a NULL
    `entered_at` is counted as stuck whatever the cutoff, because a row no query
    can date is exactly what the stuck filter exists to surface.

    On failure it falls back to `seen + offset`, a LOWER BOUND: the pager may stop
    early but it never claims rows that are not there. `counted` is used for the
    unfiltered and state-only cases, where the funnel has already answered without
    a second statement.
    """
    wanted = str(state or "").strip().lower()
    dealer = str(dealer_id or "").strip()
    if wanted and wanted not in ALL_STATES:
        return 0
    if not dealer and stuck_for_s is None:
        # Already answered by the funnel. No second statement for the ordinary
        # page, which is the one every screen opens with.
        return counted.get(wanted or "total", 0)

    clauses: List[str] = []
    params: List[Any] = []
    if wanted:
        clauses.append("state = %s")
        params.append(wanted)
    else:
        clauses.append("state <> %s")
        params.append(STATE_CORPUS)
    if dealer:
        clauses.append("dealer_id = %s")
        params.append(dealer)
    if stuck_for_s is not None:
        clauses.append("(entered_at IS NULL OR entered_at < %s)")
        params.append(_cutoff(stuck_for_s))
        clauses.append(
            "state NOT IN (" + ", ".join(["%s"] * len(TERMINAL_STATES)) + ")"
        )
        params.extend(TERMINAL_STATES)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        return int(
            get_record_db().scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0)
        )
    except Exception as exc:  # noqa: BLE001 -- a pager must not fail a page
        logger.warning("Could not count the matching pipeline rows: %s", exc)
        return seen


def _cutoff(older_than_s: Any) -> str:
    """The moment a row must predate to count as stuck, in the column's own rendering.

    A copy of `pipeline_record._cutoff`, and it carries that function's warning
    with it: the cutoff comes from THIS process's clock, in the same local
    '%Y-%m-%d %H:%M:%S' string the column holds, so if the application and the
    database sit on machines whose clocks disagree then a fifteen-minute window
    here means fifteen minutes plus the difference. Measure that before trusting a
    tight one.

    Floored at one second, like the original. A zero or negative window would ask
    for rows older than the future -- which is every row -- and a caller sending 0
    almost certainly means "anything that has been sitting at all" rather than
    "nothing".
    """
    seconds = max(1, int(older_than_s or 0))
    return datetime.fromtimestamp(datetime.now().timestamp() - seconds).strftime(
        TIMESTAMP_FORMAT
    )


# --- the routes ---------------------------------------------------------------
#
# ROUTE ORDER, checked. FastAPI matches in declaration order and a literal path
# has to be declared before any path-parameter route that could swallow it. The
# only literal path on this router is "" -- the collection -- and it is declared
# above `/{image_id}`, so nothing here is at risk. It is written down for the
# route that comes next: a literal `/pipeline/counts` or `/pipeline/stuck` added
# BELOW `/{image_id}` becomes a lookup for a photograph called "counts", 404s for
# ever, and leaves nothing in the log to explain why.


@router.get("", response_model=PipelineResponse, tags=[TAG])
async def list_pipeline(
    limit: int = Query(50, ge=1, le=MAX_PAGE, description="How many rows to return"),
    offset: int = Query(0, ge=0, description="How many rows to skip"),
    state: Optional[str] = Query(
        None,
        description="Only photographs sitting in this state. One of `rejected_local`, "
                    "`described`, `held`, `released`, `queued_fraud`, `in_review`, "
                    "`cleared`, `closed`, `staged`, in pipeline order. A word that is not "
                    "one of the nine returns NOTHING rather than everything -- a filter that "
                    "was not honoured must not look like a filter that matched the table.",
    ),
    dealer_id: Optional[str] = Query(
        None, description="Only photographs filed against this account"
    ),
    stuck_for_s: Optional[int] = Query(
        None,
        ge=0,
        description="Only photographs that have been in their current state for longer than "
                    "this many seconds AND are not finished -- `rejected_local`, `closed` "
                    "and `staged` are excluded, because none of them is going anywhere. "
                    "Giving this switches the order to OLDEST first: it is a worklist rather "
                    "than a log, and the row that has waited longest is the one to work on. "
                    "A row whose `entered_at` is missing is included whatever the window, "
                    "because a row no query can date is exactly what this filter is for.",
    ),
):
    """Every photograph and where it got to, with the funnel over the whole table.

    **Read `counts` first.** It is nine numbers plus a total, computed in one
    statement over the entire table and not over this page, and it is the only
    view in this service that says which gate has stopped rather than which
    photograph went wrong. The module docstring lists what each pile-up means. A
    state with nothing in it is present with a zero rather than absent, because a
    missing key draws as a hole in the funnel and a zero draws as an empty stage.

    **`total` is the count matching this page's filters**, which is not always
    `counts`: a page narrowed by dealer or by a stuck window is counted with a
    second statement that mirrors the store's own WHERE -- see `_matching_total`,
    including why that mirroring is a debt rather than a design.

    Newest first, except with `stuck_for_s`, which is oldest first. Both orders
    are the store's and the reasoning is there.

    **No record database is an empty list with `saving` false, not a 503.** And
    `saving: false` here is a warning about the install rather than a quiet
    nothing: with `INGEST_PROBE_BEFORE_GATE` on and no state table, a refused
    photograph has a vector and nothing to say it was refused, so re-POSTing the
    same link a second time finds the vector, skips the door and returns success.
    That is the laundering hole this table closes, and a screen showing `saving:
    false` is showing a deployment in which it is open.
    """
    if not record_db_enabled():
        return PipelineResponse(
            limit=limit, offset=offset, state=state, dealer_id=dealer_id, saving=False
        )

    store = get_pipeline_store()
    rows = await run_in_threadpool(
        store.all, limit, offset, state, dealer_id, stuck_for_s
    )
    # The funnel's nine buckets, whatever the filter. Cached, and cleared
    # by every write to the pipeline tables.
    counted = await run_in_threadpool(cache.cached, "pipeline:counts", None, store.counts)

    names = await run_in_threadpool(_dealer_names, rows)
    tampers = await run_in_threadpool(_tampers, rows)
    total = await run_in_threadpool(
        _matching_total, state, dealer_id, stuck_for_s, counted, len(rows) + offset
    )
    return PipelineResponse(
        items=[_item(row, names, tampers) for row in rows],
        total=total,
        counts=counted,
        limit=limit,
        offset=offset,
        state=state,
        dealer_id=dealer_id,
        saving=True,
    )


# The most employees one call names: what `GET /history/names` takes.
MAX_USERS = 500


@router.get("/employees", tags=[TAG])
async def pipeline_by_employee(
    users: str = Query("", description="Comma-separated employee ids (post_user), at most 500"),
):
    """The funnel per employee: for each id in `users`, how many of their
    photographs sit in each state, and `total` (corpus rows outside it, as in
    `counts`). An id with no photographs comes back with zeroes. Declared above
    `/{image_id}` -- see ROUTE ORDER. The list PDFs' per-employee header."""
    wanted = list(dict.fromkeys(one.strip() for one in users.split(",") if one.strip()))
    if len(wanted) > MAX_USERS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_USERS} employees a call.")
    if not record_db_enabled() or not wanted:
        return {"employees": {}, "saving": record_db_enabled()}
    store = get_pipeline_store()
    counted = await run_in_threadpool(store.counts_by_user, wanted)
    return {"employees": counted, "saving": True}


@router.get("/{image_id}", response_model=PipelineItem, tags=[TAG])
async def get_pipeline_row(image_id: str):
    """One photograph's row: where it is, how long it has been there, and what failed.

    **404 means nothing was ever recorded about this photograph, which is not the
    same as it never having existed.** `PIPELINE_STATE_ENABLED` off writes no rows
    at all, everything ingested before this table existed has none, and a gate
    whose own state write failed leaves none either -- every one of those looks
    identical from here. So a 404 must never be read as "this photograph was never
    refused": that reading is what the laundering bug is made of, and the caller
    that has to answer it is the intake path, which reads the stored verdict.

    `last_error` is worth as much as `state` on this response. It is what went
    wrong the last time something tried to move the row on, and it is kept BESIDE
    the state rather than replacing it -- a photograph that failed and was retried
    successfully still says where it is and also says what happened, because an
    error that erased its own message is how a recurring failure hides.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so no pipeline state is kept.",
        )
    row = await run_in_threadpool(get_pipeline_store().get, image_id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Nothing is recorded about that image in the pipeline.",
        )
    names = await run_in_threadpool(_dealer_names, [row])
    tampers = await run_in_threadpool(_tampers, [row])
    return _item(row, names, tampers)

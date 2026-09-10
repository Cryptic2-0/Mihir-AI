"""Fill `image_pipeline` from the logs, because an existing corpus shows an empty funnel.

`image_pipeline` is a CURSOR and not a log -- one row per photograph, updated in
place as it moves -- and it was created after the corpus was. So on any
deployment that has been running, every screen that reads it draws a funnel with
nothing in it: eleven thousand photographs in `image_intake`, hundreds of
verdicts in `image_comparisons`, and a Workflow page reporting that this service
has never processed anything. This script is the one-off that puts the cursor
where the logs say it already is.

**It can be run at all only because that table is derived.** Every fact in a
pipeline row is also in an append-only log, which is the whole argument for
letting one table in this schema be mutable, and the argument cuts both ways: if
the row can be rebuilt from the logs then a backfill is a reconstruction rather
than an invention. So this script reads five tables and writes exactly one, and
the states it writes are the states the logs can be made to say.

**The evidence, and which state each piece of it establishes.** The ladder is
walked from the far end of the pipeline backwards, because the furthest piece of
evidence is the true one -- a photograph with a floor reading was obviously also
compared and accepted, and reporting it as `cleared` because that is the first
match would undo the whole point:

    floor_readings has a row              -> staged        the reading itself
    image_reviews.decision = 0            -> closed        head office said no
    image_reviews.decision = 1            -> cleared       head office said yes
    image_reviews row, decision NULL      -> in_review     it is on the queue
    a comparison of it says fraud         -> in_review     gate 3 flagged it
    compared, released, review required   -> in_review     gate 4 owes it a look
    compared, nothing said fraud          -> cleared       gate 3 cleared it
    an objection released it, uncompared  -> released      through on a sentence
    image_ingest_queue: waiting/running   -> queued_fraud  in the drainer's line
    image_ingest_queue: done              -> cleared       the check found no pair
    image_intake: reupload, stage 'local' -> rejected_local gate 0 refused bytes
    image_intake: reupload                -> held          gate 2 refused it
    image_intake: accept                  -> queued_fraud  through the door
    image_intake: no verdict              -> described     the probe ran, no rule
    nothing at all                        -> NOTHING WRITTEN

**The last line is the rule this script is written around: never invent a state
it cannot evidence.** A photograph nothing in the record database mentions gets
no row, and it is counted and reported rather than guessed at -- `described`
would claim $0.002828 was spent that may not have been, `held` would refuse a
photograph nobody refused, and `cleared` would let a flagged one past head
office. `PipelineStore.mark` refuses an unrecognised state for the same reason
and `app/core/pipeline_record._as_state` argues it at length.

**Two rungs above are honest but uncomfortable, and both are reported
separately.** A photograph gate 3 flagged, or a released challenge, with NO row
in `image_reviews` is put at `in_review` -- which is exactly where
`ingest_worker._run_one` leaves one whose review row could not be written, and it
is the state that holds it out of gate 5. But there is nothing queued for a
reviewer, so nobody will ever look at it, and the summary says how many of those
there are and that somebody has to open them. Failing that way round is
deliberate: a flagged photograph stuck visibly is recoverable, a flagged
photograph quietly cleared is not.

**`entered_at` is the log's timestamp and not this run's.** `to_row` honours a
value handed in, and it has to be honoured here or the funnel would report the
entire corpus as having arrived the moment the backfill ran -- which makes the
stuck filter useless on every row and the "how long has this been waiting"
column a lie about eleven thousand photographs at once. Each rung above carries
its own moment: the reading's `read_at`, the ruling's `decided_at`, the
comparison's `compared_at`, the check's `checked_at`.

**Existing rows are left alone unless `--refresh` says otherwise**, and that is
not timidity. Re-deriving a row the application has since moved on would drag a
live photograph backwards: the app marks `staged`, this script cannot reach the
stage database, and a plain overwrite would file it as `cleared` with a fresh
clock. Even under `--refresh` a row already reading `staged` is left alone when
the readings could not be read, because the only thing that could contradict it
is the table we could not open.

Usage:

    python scripts/backfill_pipeline.py --dry-run
    python scripts/backfill_pipeline.py --limit 500
    python scripts/backfill_pipeline.py
    python scripts/backfill_pipeline.py --refresh          # re-derive existing rows

Writes to `image_pipeline` and to nothing else. Calls no model and spends
nothing: every fact it uses is already on disk.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.core.comparison_record import TABLE as COMPARISONS_TABLE
from app.core.floor_stage_record import FLOOR_READINGS_TABLE, stage_db_enabled
from app.core.floor_stage_source import PASSED_FRAUD
from app.core.ingest_queue import STATE_DONE, STATE_ERROR, STATE_RUNNING, STATE_WAITING
from app.core.ingest_queue import TABLE as QUEUE_TABLE
from app.core.intake_challenge import TABLE as CHALLENGE_TABLE
from app.core.intake_gate import STAGE_LOCAL
from app.core.intake_model import ACCEPT, REUPLOAD
from app.core.intake_record import TABLE as INTAKE_TABLE
from app.core.pipeline_record import (
    STATE_CLEARED,
    STATE_CLOSED,
    STATE_DESCRIBED,
    STATE_HELD,
    STATE_IN_REVIEW,
    STATE_QUEUED_FRAUD,
    STATE_REJECTED_LOCAL,
    STATE_RELEASED,
    STATE_STAGED,
    STATES,
    TABLE as PIPELINE_TABLE,
    PipelineStore,
)
from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled
from app.core.review_record import TABLE as REVIEW_TABLE

# `PASSED_FRAUD` above is the fraud calls that do NOT flag a photograph, and it
# is imported rather than re-spelled here on purpose: it is gate 5's own
# admission list, and if the two ever disagreed this script would file as
# `cleared` photographs that gate will not read -- a funnel showing work the
# stage detector never does, with nothing anywhere to say why. `indeterminate` is
# in it deliberately: the judge could not say, which is missing evidence about
# fraud rather than a finding against the photograph.

# The queue states that mean the drain has not finished with a photograph.
# `error` is in here with `waiting` and `running` on purpose: a row that ran out
# of attempts has still never been compared, so `queued_fraud` is where it
# honestly is, and `cleared` would be a claim that a check happened.
_QUEUE_UNFINISHED = (STATE_WAITING, STATE_RUNNING, STATE_ERROR)


def _text(value: Any) -> str:
    """A column as a stripped string, never None.

    The strip is load-bearing rather than tidy: `intake_id` and every other
    CHAR(64) in this schema is blank-padded by PostgreSQL on read, so an absent
    one arrives as sixty-four SPACES. Untrimmed, `if row["intake_id"]` is True
    for every row that has none, and this script would file half the corpus
    against a check keyed on whitespace.
    """
    return "" if value is None else str(value).strip()


def _stamp(value: Any) -> Optional[str]:
    """A timestamp in the one rendering every table here holds, or None.

    '%Y-%m-%d %H:%M:%S', local, second resolution. Handed to
    `PipelineStore.mark` as `entered_at`, where `to_row` honours it -- see the
    module docstring on why this run's own clock would be the wrong answer.
    """
    if value is None:
        return None
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _smallint(value: Any) -> Optional[int]:
    """SMALLINT NULL as three states. NULL is not false and never becomes it.

    `released` is the column this matters for: 1 is a photograph a field
    executive argued through the door, 0 is somebody declining to release it, and
    NULL is nobody ever having objected. A screen drawing a cross for the third
    would be inventing a decision nobody took.
    """
    if value is None or _text(value) == "":
        return None
    try:
        return 1 if int(value) else 0
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(_text(value)))
    except (TypeError, ValueError):
        return None


# --- reading the evidence -------------------------------------------------------


def load_intake(db, table: str = INTAKE_TABLE) -> Dict[str, Dict[str, Any]]:
    """The LATEST intake check per photograph, keyed on `image_id`.

    One photograph can be checked more than once -- refused, retaken under the
    same bytes, released and re-run -- and the row that says where it is now is
    the most recent one. Ordered ascending and overwritten as it goes, so the
    last write per key is the newest check; the alternative, a window function,
    buys nothing here and is one more thing to be wrong about a corpus of eleven
    thousand rows.

    `TRIM(image_id) <> ''` because `image_id` is the key this whole script joins
    on and a check that never learned one cannot be attached to a photograph.
    Those rows exist -- an intake call that failed before the bytes were hashed --
    and they are dropped here rather than counted, because they are not
    photographs this table has anything to say about.
    """
    rows = db.select(
        f"SELECT intake_id, image_id, checked_at, verdict, status, stage, source_url, "
        f"dh_id, dealer_id, post_user, visit_date "
        f"FROM {table} WHERE TRIM(image_id) <> '' "
        f"ORDER BY checked_at IS NULL, checked_at ASC"
    )
    found: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        found[_text(row.get("image_id"))] = row
    return found


def load_challenges(db, table: str = CHALLENGE_TABLE) -> Dict[str, Dict[str, Any]]:
    """Every objection, keyed on `intake_id`.

    Keyed on the CHECK and not on the photograph, because that is what the table
    is keyed on: an objection is filed against one refusal. The join back to a
    photograph goes through the intake row, which is why `load_intake` carries
    `intake_id` even though this script never writes it as a key.
    """
    rows = db.select(f"SELECT intake_id, challenged, released, released_at FROM {table}")
    return {_text(row.get("intake_id")): row for row in rows}


def load_fraud(db, table: str = COMPARISONS_TABLE) -> Dict[str, Dict[str, Any]]:
    """Whether any comparison of each photograph said fraud, and when it last ran.

    Folded PER PHOTOGRAPH and not per pair, exactly as `floor_stage_source`
    applies its own veto: one upload has many comparisons -- a new one every time
    a neighbour lands in the corpus -- and a single `fraud` or `suspected` among
    them is a flag on the photograph however many others came back clean.

    `left_image_id` is the upload side. The right side of a pair is the neighbour
    it was compared against, which has its own row as a left side somewhere else,
    so reading both would file a photograph's state off somebody else's verdict.
    """
    rows = db.select(
        f"SELECT left_image_id, fraud, compared_at FROM {table} "
        f"WHERE TRIM(left_image_id) <> ''"
    )
    found: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        key = _text(row.get("left_image_id"))
        call = _text(row.get("fraud")).lower()
        when = _stamp(row.get("compared_at"))
        seen = found.setdefault(key, {"flagged": False, "compared_at": None, "call": ""})
        # A blank `fraud` is a row layer three never wrote an answer onto, which
        # is not a clean bill; it is silence, and silence does not flag.
        if call and call not in PASSED_FRAUD:
            seen["flagged"] = True
            seen["call"] = call
        if when and (seen["compared_at"] is None or when > seen["compared_at"]):
            seen["compared_at"] = when
    return found


def load_reviews(db, table: str = REVIEW_TABLE) -> Dict[str, Dict[str, Any]]:
    """The head office queue as it stands, keyed on `image_id`.

    `decision` is three-state and every rung of the ladder that reads it depends
    on the NULL surviving: NULL is a photograph still waiting on a person, and
    collapsing it to 0 would file every open review as `closed` -- terminal,
    excluded from the stuck filter, and out of gate 5 for good.
    """
    rows = db.select(
        f"SELECT image_id, reason, decision, opened_at, decided_at, comparison_id, "
        f"intake_id FROM {table}"
    )
    return {_text(row.get("image_id")): row for row in rows}


def load_queue(db, table: str = QUEUE_TABLE) -> Dict[str, Dict[str, Any]]:
    """The drainer's line, keyed on `image_id`. One row per photograph waiting."""
    rows = db.select(
        f"SELECT image_id, state, queued_at, source_url, intake_id, released_by "
        f"FROM {table}"
    )
    return {_text(row.get("image_id")): row for row in rows}


def load_readings() -> Tuple[Dict[str, Optional[str]], str]:
    """Which photographs already have a floor reading, and when it was read.

    **Out of the STAGE database, which is a different server.** The readings are
    not in the record database at all -- `app/core/floor_stage_record.py` writes
    them next door -- so this is the one piece of evidence that can be
    unavailable while everything else is readable, and the function returns the
    reason as well as the answer.

    An unreachable stage database is NOT fatal: eight of the nine states are
    still derivable, and a run that refused to do anything because the ninth was
    unavailable would leave the funnel empty, which is the problem this script
    exists for. What it does mean is that no row can be filed as `staged` and no
    existing `staged` row may be overwritten, and `report` says so in as many
    words rather than leaving somebody to notice a column of zeroes.
    """
    if not stage_db_enabled():
        return {}, (
            "STAGE_DB_HOST is not set, so no floor readings could be read and "
            "nothing is filed as staged."
        )
    try:
        from app.core.stage_db import get_stage_db

        rows = get_stage_db().select(
            f"SELECT image_id, read_at FROM {FLOOR_READINGS_TABLE}"
        )
    except Exception as exc:  # noqa: BLE001 -- eight states are still derivable
        return {}, (
            f"The stage database could not be read ({exc}), so nothing is filed "
            f"as staged."
        )
    return {_text(row.get("image_id")): _stamp(row.get("read_at")) for row in rows}, ""


# --- deriving one state ---------------------------------------------------------


class Derived:
    """One photograph's state, the moment it entered it, and the row's fields.

    A small class rather than a tuple because `report` prints the `why` beside
    the count and the writer needs the fields, and a five-tuple at three call
    sites is how those get transposed.
    """

    __slots__ = ("image_id", "state", "entered_at", "why", "fields", "unqueued")

    def __init__(self, image_id: str, state: str, entered_at: Optional[str], why: str,
                 fields: Dict[str, Any], unqueued: bool = False):
        self.image_id = image_id
        self.state = state
        self.entered_at = entered_at
        self.why = why
        self.fields = fields
        # True where the photograph is being filed `in_review` with NOTHING in
        # `image_reviews` for a person to act on. See the module docstring: it is
        # the honest state and it is also a hole, so it is counted.
        self.unqueued = unqueued


def _fields(intake: Dict[str, Any], queue: Dict[str, Any],
            challenge: Dict[str, Any]) -> Dict[str, Any]:
    """The metadata columns, from whichever log actually knows them.

    The intake row first, because it is the earliest gate that records an account
    and has one for everything that came in through `POST /main/ingest`. The queue
    row second, for the link and the check, because a photograph enqueued by a
    release carries both there. Absent last, and absent is honest -- a photograph
    uploaded by hand has no account at all, which is not the same as an account
    nobody recognises.

    `released` comes off the OBJECTION and is three-state, and it is the one
    field here that must survive the photograph moving on: gate 4 has to see
    every challenged photograph whatever gate 3 concluded, and `released` is what
    keeps it bound for that queue after the state has moved to `cleared`.

    Nothing is passed for `last_error`. A backfill has no failure to report and
    an invented sentence would be indistinguishable on the screen from one a real
    driver wrote.
    """
    return {
        "source_url": _text(intake.get("source_url")) or _text(queue.get("source_url")),
        "dh_id": _int(intake.get("dh_id")),
        "dealer_id": _text(intake.get("dealer_id")),
        "post_user": _text(intake.get("post_user")),
        "visit_date": _text(intake.get("visit_date")),
        "released": _smallint(challenge.get("released")),
        "intake_id": _text(intake.get("intake_id")) or _text(queue.get("intake_id")),
    }


def derive(
    image_id: str,
    *,
    intake: Dict[str, Any],
    challenge: Dict[str, Any],
    fraud: Dict[str, Any],
    review: Dict[str, Any],
    queue: Dict[str, Any],
    read_at: Optional[str],
    has_reading: bool,
    review_required: bool,
) -> Optional[Derived]:
    """Where the logs say this photograph is. None when they do not say.

    The ladder in the module docstring, walked from the far end backwards, and
    the ORDER is the whole of the logic: the furthest evidence is the true one. A
    photograph with a floor reading was also compared and also accepted, so
    matching on the comparison first would file it as `cleared` and lose the one
    state in which this service has delivered what it is for.

    Every branch carries its own `entered_at` from the row that establishes it,
    and falls back to the next-best moment on the same row rather than to now:
    `to_row` would stamp this run's clock, and a corpus that all arrived this
    afternoon makes the stuck filter meaningless everywhere at once.

    None is returned rather than a guess wherever nothing is known. It is counted
    and reported -- see the module docstring on why an invented state is worse
    than a missing row.
    """
    fields = _fields(intake, queue, challenge)
    decision = _smallint(review.get("decision"))
    opened_at = _stamp(review.get("opened_at"))
    decided_at = _stamp(review.get("decided_at"))
    compared_at = _stamp(fraud.get("compared_at"))
    checked_at = _stamp(intake.get("checked_at"))
    queued_at = _stamp(queue.get("queued_at"))
    released = fields["released"] == 1
    verdict = _text(intake.get("verdict")).lower()
    stage = _text(intake.get("stage")).lower()

    if has_reading:
        return Derived(image_id, STATE_STAGED,
                       read_at or decided_at or compared_at or checked_at,
                       "a floor reading exists", fields)

    if review:
        if decision == 0:
            return Derived(image_id, STATE_CLOSED, decided_at or opened_at,
                           "head office upheld the flag", fields)
        if decision == 1:
            return Derived(image_id, STATE_CLEARED, decided_at or opened_at,
                           "head office approved it", fields)
        # The row exists and nobody has ruled: `decision IS NULL` IS the queue,
        # and this is the only rung that can say `in_review` with something
        # actually queued for a person.
        return Derived(image_id, STATE_IN_REVIEW, opened_at,
                       "on the head office queue", fields)

    if fraud:
        if fraud.get("flagged"):
            # Flagged with no review row. `in_review` because that is where the
            # photograph honestly is -- held out of gate 5 and owed a person --
            # and `unqueued` because there is nobody it is owed BY. Reported.
            return Derived(image_id, STATE_IN_REVIEW, compared_at,
                           f"gate 3 said {fraud.get('call') or 'fraud'}", fields,
                           unqueued=True)
        if released and review_required:
            # The awkward case `REVIEW_REQUIRED_FOR_CHALLENGE` exists for: the
            # door refused this photograph, a field executive argued it through,
            # and gate 3 then found nothing whatever wrong with it -- which is an
            # ordinary outcome and not a reassuring one, because a reused
            # photograph of the right building at the right site is not the sort
            # of thing the intake rules refuse. It owes a person a look.
            return Derived(image_id, STATE_IN_REVIEW, compared_at,
                           "released past the door and never reviewed", fields,
                           unqueued=True)
        return Derived(image_id, STATE_CLEARED, compared_at,
                       "compared, and nothing said fraud", fields)

    if released:
        return Derived(image_id, STATE_RELEASED,
                       _stamp(challenge.get("released_at")) or checked_at,
                       "an objection released it, and it has not been compared", fields)

    if queue:
        queue_state = _text(queue.get("state")).lower()
        if queue_state in _QUEUE_UNFINISHED:
            return Derived(image_id, STATE_QUEUED_FRAUD, queued_at or checked_at,
                           f"in the ingest queue ({queue_state})", fields)
        if queue_state == STATE_DONE:
            # The drain finished and wrote no comparison, which is what a
            # photograph with no neighbours in the corpus looks like: nothing to
            # compare, nothing flagged, and `ingest_worker._run_one` marks it
            # cleared for exactly this reason.
            return Derived(image_id, STATE_CLEARED, queued_at or checked_at,
                           "the fraud check ran and found no pair to judge", fields)

    if intake:
        if verdict == REUPLOAD:
            if stage == STAGE_LOCAL:
                return Derived(image_id, STATE_REJECTED_LOCAL, checked_at,
                               "gate 0 refused the bytes", fields)
            return Derived(image_id, STATE_HELD, checked_at,
                           "gate 2 refused it and nobody has objected", fields)
        if verdict == ACCEPT:
            return Derived(image_id, STATE_QUEUED_FRAUD, checked_at,
                           "through the door, not yet compared", fields)
        # A check that ran and reached no verdict -- `status` error or disabled.
        # The probe had already happened by then, so `described` is evidenced:
        # the vector and the questionnaire exist and the door did not rule.
        return Derived(image_id, STATE_DESCRIBED, checked_at,
                       "the probe ran and the door reached no verdict", fields)

    return None


# --- the run --------------------------------------------------------------------


def plan(limit: Optional[int] = None) -> Tuple[List[Derived], Dict[str, Any]]:
    """Derive every photograph's state. Reads five tables and writes nothing.

    The candidate list is the union of the four record tables' keys rather than
    `image_intake` alone, because a photograph can be in the corpus without ever
    having been checked at the door: everything ingested before the intake gate
    existed, and everything filed through the Workflow screen. Taking the intake
    log as the spine would leave those out of the funnel for ever, which is the
    same shape of bug as the empty funnel this script is fixing.

    Sorted newest evidence first, so `--limit` takes the most recent N -- the
    slice somebody trying this out wants to look at, and the slice most likely to
    matter if the run is stopped half way.
    """
    db = get_record_db()
    intakes = load_intake(db)
    challenges = load_challenges(db)
    fraud = load_fraud(db)
    reviews = load_reviews(db)
    queue = load_queue(db)
    readings, readings_note = load_readings()

    keys = set(intakes) | set(fraud) | set(reviews) | set(queue) | set(readings)
    keys.discard("")

    derived: List[Derived] = []
    unknown = 0
    review_required = bool(getattr(get_settings(), "review_required_for_challenge", True))
    for image_id in keys:
        intake = intakes.get(image_id) or {}
        challenge = challenges.get(_text(intake.get("intake_id"))) or {}
        one = derive(
            image_id,
            intake=intake,
            challenge=challenge,
            fraud=fraud.get(image_id) or {},
            review=reviews.get(image_id) or {},
            queue=queue.get(image_id) or {},
            read_at=readings.get(image_id),
            has_reading=image_id in readings,
            review_required=review_required,
        )
        if one is None:
            unknown += 1
            continue
        derived.append(one)

    # Newest first, and rows with no timestamp anywhere LAST -- one of those
    # cannot be placed in time at all, and a `--limit` that put them at the front
    # would hand somebody the least informative slice of the corpus. The key is
    # `is not None` rather than `is None` because the whole sort is reversed: a
    # True sorts above a False, so the dated rows come first and are ordered
    # among themselves by descending timestamp.
    derived.sort(key=lambda one: (one.entered_at is not None, one.entered_at or ""),
                 reverse=True)
    if limit is not None and limit > 0:
        derived = derived[:limit]

    return derived, {
        "candidates": len(keys),
        "unknown": unknown,
        "readings_note": readings_note,
        "readings": len(readings),
    }


def existing_states(db) -> Dict[str, str]:
    """What `image_pipeline` already holds, so nothing live is dragged backwards.

    Read once for the whole run rather than per photograph. The states matter and
    not just the keys, because of the one guard `--refresh` keeps: a row already
    reading `staged` is left alone when the readings could not be read, since the
    only table that could contradict it is the one that could not be opened.
    """
    rows = db.select(f"SELECT image_id, state FROM {PIPELINE_TABLE}")
    return {_text(row.get("image_id")): _text(row.get("state")) for row in rows}


def write(derived: List[Derived], *, refresh: bool, readings_readable: bool) -> Dict[str, int]:
    """Put the derived rows into `image_pipeline`. The only write in this script.

    Through `PipelineStore.mark` rather than a hand-written INSERT, so that the
    one statement with the `entered_at` CASE in it stays the only way this table
    is ever written -- and so a row this script re-derives into the state it
    already holds does not reset the stuck clock, which is the property that
    makes the funnel's "how long has this been waiting" column mean anything.

    **`mark` swallows its own failures**, by design and at length -- see its
    docstring -- so a count of calls is not a count of rows. The row total is
    re-read from the table afterwards and `report` prints both, which is the only
    honest way to say what happened.
    """
    store = PipelineStore()
    already = existing_states(store.db)
    counted: Counter = Counter()
    for one in derived:
        held = already.get(one.image_id)
        if held is not None:
            if not refresh:
                counted["skipped_existing"] += 1
                continue
            if held == STATE_STAGED and not readings_readable:
                counted["skipped_staged"] += 1
                continue
        store.mark(one.image_id, one.state, entered_at=one.entered_at, **one.fields)
        counted["written"] += 1
        counted[one.state] += 1
    return dict(counted)


def _pct(part: int, whole: int) -> str:
    return "     -" if not whole else f"{100.0 * part / whole:5.1f}%"


def report(derived: List[Derived], stats: Dict[str, Any], written: Dict[str, int],
           *, dry_run: bool) -> int:
    """Print what was derived and what was done about it, and state the conclusion.

    The house shape for a script here -- `scripts/measure_intake_from_scenes.py`
    is the model -- and the READ THIS block at the bottom is not decoration: a
    backfill whose numbers are left to be interpreted is one somebody runs, reads
    a table of counts from, and draws the wrong conclusion about.
    """
    total = len(derived)
    by_state = Counter(one.state for one in derived)
    unqueued = [one for one in derived if one.unqueued]

    print()
    print("BACKFILL image_pipeline -- derived from the logs, nothing invented")
    print("=" * 72)
    print(f"  photographs the record database knows about: {stats['candidates']}")
    print(f"  states derived:                              {total}")
    print(f"  no evidence of any state, so no row written:  {stats['unknown']}")
    print(f"  floor readings found:                        {stats['readings']}")
    if stats["readings_note"]:
        print(f"  NOTE: {stats['readings_note']}")
    print()

    print("DERIVED STATES, in pipeline order")
    print("-" * 72)
    print(f"  {'state':<16} {'photographs':>11} {'share':>7}")
    for state in STATES:
        print(f"  {state:<16} {by_state.get(state, 0):11d} {_pct(by_state.get(state, 0), total):>7}")
    print(f"  {'TOTAL':<16} {total:11d}")
    print()

    print("WHY, the five most common reasons")
    print("-" * 72)
    for why, count in Counter(one.why for one in derived).most_common(5):
        print(f"  {count:6d}  {why}")
    print()

    if dry_run:
        print("DRY RUN -- nothing was written.")
    else:
        print("WRITTEN")
        print("-" * 72)
        print(f"  rows marked:                    {written.get('written', 0)}")
        print(f"  left alone, already had a row:  {written.get('skipped_existing', 0)}")
        if written.get("skipped_staged"):
            print(f"  left alone, already staged:     {written.get('skipped_staged', 0)}")
        try:
            held = int(get_record_db().scalar(f"SELECT COUNT(*) FROM {PIPELINE_TABLE}", (), 0))
            print(f"  rows in {PIPELINE_TABLE} now:      {held}")
            if held < written.get("written", 0):
                print("  WARNING: fewer rows than marks. `PipelineStore.mark` swallows its")
                print("  own failures, so some writes did not land -- check the log for")
                print("  warnings from app.core.pipeline_record.")
        except RecordDatabaseError as exc:
            print(f"  could not re-read the table to confirm: {exc}")
    print()

    print("READ THIS")
    print("-" * 72)
    if not total:
        print("  Nothing was derivable. Either the record database is empty or the")
        print("  logs this reads -- image_intake, image_comparisons, image_reviews,")
        print("  image_ingest_queue -- are not the ones this deployment writes.")
        print()
        return 0
    print(f"  The funnel will now show {total} photographs spread over "
          f"{len([s for s in STATES if by_state.get(s)])} of the nine states.")
    if stats["unknown"]:
        print(f"  {stats['unknown']} photographs were left out entirely. They are in the")
        print("  vector store or the scene log but nothing in the record database says")
        print("  what happened to them, and a guessed state is worse than a gap: it")
        print("  would claim money was spent, or refuse a photograph nobody refused.")
    if unqueued:
        print()
        print(f"  {len(unqueued)} photographs are filed `in_review` with NOTHING in")
        print("  image_reviews for a person to act on -- flagged by gate 3, or released")
        print("  past the door, before the head office queue existed. They are held out")
        print("  of gate 5, which is the safe half; the unsafe half is that nobody will")
        print("  ever see them. Open a review row for each, or they wait for ever:")
        for one in unqueued[:10]:
            print(f"    {one.image_id}  {one.why}")
        if len(unqueued) > 10:
            print(f"    ... and {len(unqueued) - 10} more")
    if stats["readings_note"]:
        print()
        print("  No photograph is filed `staged`, for the reason noted above. Run this")
        print("  again with the stage database reachable to fill that column in; until")
        print("  then the funnel understates what this service has actually delivered.")
    print()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Derive and report, write nothing")
    parser.add_argument("--limit", type=int, default=None,
                        help="Only the most recent N photographs")
    parser.add_argument("--refresh", action="store_true",
                        help="Re-derive photographs that already have a pipeline row. "
                             "Dangerous on a live deployment: it can drag a photograph "
                             "the application has moved on back to where the logs last "
                             "saw it.")
    args = parser.parse_args()

    if not record_db_enabled():
        print("RECORD_DB_HOST is not set, so there are no logs to derive anything from.")
        return 2

    try:
        derived, stats = plan(args.limit)
    except RecordDatabaseError as exc:
        print(f"Could not read the record database: {exc}")
        return 2

    written: Dict[str, int] = {}
    if not args.dry_run:
        try:
            written = write(derived, refresh=args.refresh,
                            readings_readable=not stats["readings_note"])
        except RecordDatabaseError as exc:
            print(f"Could not write {PIPELINE_TABLE}: {exc}")
            return 2

    return report(derived, stats, written, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

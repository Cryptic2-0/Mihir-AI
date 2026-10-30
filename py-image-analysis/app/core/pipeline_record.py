"""Where each photograph has got to: one row a piece, moved in place as it travels.

Every other record module in this package is an append-only log, because each of
them is a record of something that HAPPENED -- a link submitted, a candidate
considered, a check made, a verdict reached, a floor read. Nothing in any of them
is ever edited, and that is what makes them evidence: the refit scripts and the
measurement scripts under `scripts/` all read those tables on the assumption that
a row says what it said on the day it was written.

**This table is the exception, and it is deliberately the only one.** It is not a
log; it is a CURSOR. One row per photograph, `PRIMARY KEY (image_id)`, updated in
place every time the photograph moves a gate. No history at all: the fact that a
photograph was `held` on Tuesday and `released` on Wednesday lives in
`image_intake` and `image_intake_challenges`, which are both append-only and both
carry the reasons as well as the timestamps. Nothing is lost by mutating here,
because nothing here is the only copy of anything.

**Why it exists at all, given that the logs already hold everything in it.**
Because "where is everything, and what is stuck" is a question the logs answer
only by being folded, and folded across four tables, on every page load. The
funnel screen wants nine numbers; assembling them from the logs means an outer
join of `image_intake` against `image_ingest_queue` against `image_comparisons`
against the floor readings, with a NOT EXISTS for each stage a photograph has not
reached yet, and then the same shape again with a different anchor to find the
rows that have stopped moving. `app/core/workflow_build.py` exists because that
join, done in the browser, kept stitching four plausible rows from four different
uploads into one coherent-looking run -- read its docstring before writing any
joined response, the failure is worth understanding once. This table is the
cheaper half of the same lesson: `counts()` is ONE query with nine
`COUNT(*) FILTER` buckets, and `all(stuck_for_s=...)` is one indexed scan.

**The pipeline this table is a cursor over.** Nine states, three of them out of
the one gate:

    upload
      -> gate 0  local check      fail -> rejected_local   (free, nothing embedded)
      -> gate 1  embed + scenes           described        ($0.002828)
      -> gate 2  intake verdict  refuse -> held            ($0.000776, already spent)
                                   challenged -> released
                                 accept -> queued_fraud
                 tamper check    (no state of its own)     (free, accepted only)
      -> gate 3  fraud check              in_review | cleared  ($0.0009 to $0.0045)
      -> gate 4  head office              cleared | closed
      -> gate 5  per-floor stage          staged

**The tamper check moves nothing here, deliberately.** It is asked of a
photograph the door accepted and its answer goes to `image_tamper_checks`. A
finding is a GROUND and not a state: gate 3's worker reads it and sends the
photograph to `in_review` whatever the fraud check concluded, the same way a
released challenge is sent. See `app/core/tamper_check.py`.

`released` is a state AND a column, and they say different things. The state is
where the photograph is now; the column is the fact that it got past the door on
a field executive's objection rather than on the gate's own say-so, and that fact
has to survive the photograph moving on, because gate 4 must see every challenged
photograph whatever gate 3 concluded about it. A row can perfectly well read
`state = 'cleared', released = 1` on its way to head office.

**THE REORDER'S BUG, AND WHY THIS TABLE IS THE FIX.** The probe now runs ahead of
the door, so a REFUSED photograph HAS A VECTOR. `EmbeddingService._already_held`
asks the vector store what it holds and reads a hit as "this image is past the
door" -- which was true only while nothing but accepted images was ever embedded.
Left alone, re-POSTing a refused link a second time finds the vector, skips gate 2
entirely and returns success: the refusal is silently laundered into an accept,
and anybody who submits twice bypasses the challenge mechanism altogether.

So presence in the vector store is NO LONGER the gate bypass. The pipeline state
is. A photograph whose row here reads `held` must come back refused from the
STORED verdict -- `intake_reuse.stored_result`, no model call, nothing spent --
and one reading `released`, or past gate 4, goes through. This module holds the
fact; the policy lives in the callers, and the reason the fact is a state word
rather than a boolean somewhere is that `held`, `closed` and `rejected_local` all
mean "do not let this through" for three different reasons and with three
different answers to give the caller.

**`entered_at` is when the state last CHANGED, not when the row was last
touched.** Re-marking a photograph into the state it is already in leaves the
timestamp exactly where it was, and the `CASE` in the `ON CONFLICT DO UPDATE`
does it inside the one statement rather than through a read-then-write. That
distinction is the whole value of the column: "how long has this been stuck" is
the question the screen exists to answer, and a timestamp that any idempotent
re-mark refreshes answers "how long since something last touched it" instead,
which is a different number and a useless one. A drain that re-marks its
in-flight rows every pass would otherwise peg every stuck row at a few seconds
old for ever.

**A caller that knows only the state must not blank the dealer.** `mark` writes
the fields it was GIVEN and leaves every other column alone, so the ingest route
can put the metadata on the row once and gate 4 can move the same row months
later knowing nothing but an `image_id` and a word. That is why the `SET` clause
is assembled from the keyword arguments instead of being one fixed statement:
`COALESCE(EXCLUDED.x, table.x)` cannot tell "the caller said nothing" from "the
caller said blank" on a `TEXT NOT NULL DEFAULT ''` column, and `last_error` has to
be clearable -- a photograph that failed, was retried and succeeded, still
showing yesterday's traceback beside a `cleared` state, is a screen that lies.
The two nullable columns, `dh_id` and `released`, do use the COALESCE, because for
them NULL is the column's own "never said" and the way back to it is never to
have left it.

**Every write here is NEVER FATAL, in the full house sense.** `mark` catches,
logs at warning and swallows -- not just a database failure but a caller's own bad
arguments too, which is where it goes further than `IngestQueueStore.enqueue`,
which raises about the row it exists to write. This row is a bystander to the
work. The vector is the thing worth having, the verdict is the thing the caller
asked for, and neither may be lost because a cursor could not be updated. What is
lost when a write fails is a photograph missing from the funnel until something
marks it again, and that is a screen with a gap in it rather than an ingest with
a hole in it.

Timestamps are local strings at one-second resolution, like every other table
here, which is why every ordering in this module carries `image_id` as a
tiebreaker: a bulk submission puts dozens of rows in the same second, and a
funnel whose order changes between two reads is one nobody can reason about.
"""
import logging
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "PIPELINE_COLUMNS",
    "PipelineStore",
    "ALL_STATES",
    "STATES",
    "STATE_CORPUS",
    "STATE_CLEARED",
    "STATE_CLOSED",
    "STATE_DESCRIBED",
    "STATE_HELD",
    "STATE_IN_REVIEW",
    "STATE_QUEUED_FRAUD",
    "STATE_REJECTED_LOCAL",
    "STATE_RELEASED",
    "STATE_STAGED",
    "TABLE",
    "TERMINAL_STATES",
    "get_pipeline_store",
    "is_terminal",
    "normalise",
    "reset_pipeline_store",
    "to_row",
]

TABLE = "image_pipeline"

# --- the state vocabulary ----------------------------------------------------
#
# Defined HERE and nowhere else. Every other module and both new screens import
# these names rather than spelling the strings again, and the reason is the one
# `ingest_queue` gives for its four: `state` is what every query in this module
# selects on, so a row holding 'in-review' or 'Held' or 'queued' would be
# invisible to `all()`, to `counts()`'s buckets and to the stuck filter all at
# once, and nothing anywhere would report it as missing. A typo in a constant is
# an ImportError on the line that made it; a typo in a string literal inside a
# WHERE clause is a photograph that quietly falls out of the funnel.

# Gate 0 refused the bytes: unreadable, truncated, not an image at all. The only
# state that never cost anything -- `image_quality.inspect_image` is local
# arithmetic, about 4 ms -- and the reason gate 0 sits in front of gate 1 at all.
STATE_REJECTED_LOCAL = "rejected_local"

# Gate 1 is done: the vector is stored and the fifty-eight-field questionnaire
# with it, $0.002828 spent. The door has NOT ruled. This is the state the reorder
# created and the state the laundering bug lives in -- a photograph here has a
# vector and no verdict, which is exactly the combination `_already_held` used to
# treat as proof of an accept.
STATE_DESCRIBED = "described"

# Gate 2 refused it. Waiting on a person: either the photograph is retaken and
# resubmitted, or the field executive objects. Deliberately NOT terminal -- see
# `TERMINAL_STATES` -- because "held for eleven days and nobody has looked" is
# precisely what the stuck filter exists to surface.
STATE_HELD = "held"

# Gate 2 refused it and somebody argued it through. Bound for gate 4 whatever
# gate 3 concludes, which is the asymmetry `intake_challenge` argues for at
# length: the objector's own word is enough to spend the ingest, and the audit
# trail plus a second pair of eyes at head office is what keeps that safe.
STATE_RELEASED = "released"

# Gate 2 accepted it and the fraud check has not run yet. The drainer's line --
# `image_ingest_queue` holds the working detail of the wait, this holds only the
# fact of it, because a screen asking "where is everything" should not have to
# know that a queue exists.
STATE_QUEUED_FRAUD = "queued_fraud"

# On the head office queue. Reached from gate 3 with a flag, or from gate 2 with
# a release. `image_reviews` holds the reason, the reviewer and the decision;
# this holds only that the photograph is sitting there.
STATE_IN_REVIEW = "in_review"

# Through, and eligible for a stage reading. Either gate 3 said nothing was wrong
# or a reviewer approved it, which is the same pair of conditions
# `floor_stage_source` already admits on.
STATE_CLEARED = "cleared"

# Head office upheld the flag. End of the line, and the only state that means the
# service has finished with a photograph without learning anything about the
# building in it.
STATE_CLOSED = "closed"

# Gate 5 produced a floor reading. The last rung, and the only state in which
# this service has delivered what it is actually for.
STATE_STAGED = "staged"

# A photograph put into the corpus by the backfill (`scripts/fill_corpus.py`) so
# that later uploads have something to be compared with. It was never uploaded by
# a visit and goes through no gate, so it is counted apart from the funnel and is
# never "stuck".
STATE_CORPUS = "corpus"

# In pipeline order, which is the order `counts()` reports, the order the funnel
# is drawn in, and the order a reader should take them in.
STATES = (
    STATE_REJECTED_LOCAL,
    STATE_DESCRIBED,
    STATE_HELD,
    STATE_RELEASED,
    STATE_QUEUED_FRAUD,
    STATE_IN_REVIEW,
    STATE_CLEARED,
    STATE_CLOSED,
    STATE_STAGED,
)

# The funnel plus the one state outside it: every word `mark` accepts.
ALL_STATES = STATES + (STATE_CORPUS,)

# The states in which a photograph sitting still is not a fault, and so the ones
# `all(stuck_for_s=...)` excludes. Naming them is worth doing carefully, because a
# wrong entry here either hides real work or fills the screen with rows nobody
# can act on:
#
#   * `rejected_local` -- gate 0 refused unreadable bytes and nothing will ever
#     move the row again. Nothing was spent and there is nothing to chase; the
#     photograph has to be retaken, and that is the submitter's business.
#   * `closed` -- head office upheld the flag. A person took a decision and the
#     pipeline is done with it.
#   * `staged` -- a floor reading exists. This is success; a row that has been
#     `staged` since Tuesday is not stuck, it is finished.
#
# Everything else is chaseable, and three exclusions somebody will eventually
# argue for are deliberately absent:
#
#   * `held` is NOT terminal. It waits on a person, and the whole reason the
#     clock exists is to show how long it has waited. A refusal nobody has looked
#     at is a site visit whose comparison never happened.
#   * `in_review` is NOT terminal, for the same reason: head office is a queue of
#     people, and a queue of people is the likeliest place in this pipeline for
#     work to sit for a fortnight.
#   * `cleared` is NOT terminal. It means gate 5 is owed a reading and has not
#     produced one, and a photograph cleared weeks ago with no floor reading is a
#     stage detector that has stopped running.
TERMINAL_STATES = (STATE_REJECTED_LOCAL, STATE_CLOSED, STATE_STAGED, STATE_CORPUS)

# The terminal states as a SQL list, built once at import. Three compile-time
# constants and nothing a request can influence, so they go into the statement as
# literals and `all()` stays three parameters shorter.
_TERMINAL_SQL = ", ".join(f"'{state}'" for state in TERMINAL_STATES)

PIPELINE_COLUMNS = [
    # The hash of the bytes, so one row per photograph for ever, no matter how
    # many links it arrives under. The same key `image_ingest_queue`,
    # `image_workflow` and the vector store use, which is what makes this table
    # joinable to all three without a lookup table in between.
    "image_id",
    # One of the nine words above. TEXT rather than an enum because adding a gate
    # to this pipeline must not need an ALTER TYPE against a live database, and
    # `_as_state` is the guard a column with no constraint needs.
    "state",
    # When the state last CHANGED. See the module docstring: not when the row was
    # last touched, and the difference is the point.
    "entered_at",
    # Where the bytes can be fetched again, if anywhere. Empty for a bare upload,
    # whose only copy is `image_intake_photos.original` and only then because
    # INTAKE_KEEP_ORIGINAL is on. A photograph refused at gate 2 without it
    # cannot be released at all, which is a fact the screen has to be able to
    # show rather than one this table should hide.
    "source_url",
    # The `dealerhistory` row this came off, when it came off one. BIGINT NULL
    # because a hand-uploaded photograph has no such row, and 0 would be a lie
    # about a table this service does not own.
    "dh_id",
    # Who the photograph is about, and the column a screen filters on nearly as
    # often as it filters on state -- hence its own index.
    "dealer_id",
    # Who submitted it, as they identified themselves. This service has no
    # authentication and does not pretend to: a name, not an identity, exactly
    # like `challenger` on a challenge and `reviewer` on an approval.
    "post_user",
    # TEXT and not DATE, unlike `image_workflow.visit_date`, and the divergence
    # is on purpose. That table is derived and rebuildable, so it can afford to
    # reject a date it cannot parse. This one is written on the ingest path,
    # where a visit date `dealerhistory` holds in some shape the parser dislikes
    # must cost the row nothing at all. It is carried here, not interpreted.
    "visit_date",
    # Three-state, and the third state is the useful one. 1: a field executive
    # objected and the photograph came through on that objection, so gate 4 must
    # see it whatever gate 3 says. 0: somebody looked at the objection and
    # declined to release it. NULL: nobody ever objected, which is not the same
    # fact as either. The reading is `image_intake_challenges.released`'s,
    # copied here so the funnel does not have to join to learn it.
    "released",
    # The check that most recently ruled on this photograph. CHAR(64) to match
    # `image_intake.intake_id`, so the join back is a primary-key lookup -- and
    # blank-padded on read, which is why every read of it goes through `_text`
    # and any SQL comparison against it would need a TRIM.
    "intake_id",
    # Why it stopped, when it stopped for a reason worth showing a person. Kept
    # short on the grounds the other record modules record: a driver's traceback
    # is not a message, and this column is read on a screen.
    "last_error",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two as
# whitespace-normalised strings, so realigning this block is a failing test there
# and not a cosmetic edit.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  image_id     VARCHAR(128)  NOT NULL,
  state        TEXT          NOT NULL DEFAULT '',
  entered_at   TIMESTAMP     NULL,
  source_url   TEXT          NOT NULL DEFAULT '',
  dh_id        BIGINT        NULL,
  dealer_id    TEXT          NOT NULL DEFAULT '',
  post_user    TEXT          NOT NULL DEFAULT '',
  visit_date   TEXT          NOT NULL DEFAULT '',
  released     SMALLINT      NULL,
  intake_id    CHAR(64)      NOT NULL DEFAULT '',
  last_error   TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_state ON {TABLE} (state, entered_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer ON {TABLE} (dealer_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_entered_at ON {TABLE} (entered_at);"""

# `source_url` and `last_error` are TEXT and so have no length the database will
# enforce, but both arrive from outside. 2048 is what `url_record` caps a link
# at, so a link that fits there fits here; 1000 is what every other record module
# keeps a failure sentence to.
MAX_URL_LENGTH = 2048
MAX_ERROR_LENGTH = 1000

# The remaining TEXT columns are labels off the visit database, not prose. Capped
# so one malformed row cannot put a kilobyte of somebody's HTML in the funnel.
MAX_DEALER_LENGTH = 64
MAX_USER_LENGTH = 64
MAX_DATE_LENGTH = 32

# --- the one statement -------------------------------------------------------

# The two clauses every `mark` sets, whatever the caller supplied.
#
# `entered_at` moves only when the state actually changes. The `CASE` reads
# `image_pipeline.state`, which inside a `DO UPDATE` is the row as it stands
# BEFORE this statement's `SET` list is applied -- PostgreSQL evaluates every
# assignment against the old row, so the order of the clauses below does not
# matter and `state = EXCLUDED.state` sitting first does not spoil the
# comparison. Worth stating, because the statement reads as though it might.
_ALWAYS_SET = (
    "state = EXCLUDED.state",
    f"entered_at = CASE WHEN {TABLE}.state <> EXCLUDED.state "
    f"THEN EXCLUDED.entered_at ELSE {TABLE}.entered_at END",
)

# The columns `mark` will write when it is asked to. `image_id` is the key,
# `state` and `entered_at` are handled above, and nothing else is off limits.
#
# `entered_at`'s absence from this list is the mechanism by which no caller can
# reset the stuck clock: a value handed to `to_row` still reaches the INSERT, so a
# backfill script creating a row can say when the photograph really arrived, but
# no `mark` against an existing row can ever move it except by changing the state.
_WRITABLE_COLUMNS = tuple(
    column for column in PIPELINE_COLUMNS if column not in ("image_id", "state", "entered_at")
)

# The two nullable columns, updated through a COALESCE rather than plainly.
#
# For these two NULL is the column's own answer -- "no dealerhistory row",
# "nobody ever objected" -- so a caller naming the field with None means "leave
# it", and the way back to NULL is never to have left it rather than a write that
# un-records a decision. That is the reading `intake_challenge`'s
# `_COALESCE_ON_CONFLICT` settled on for `released`, and it is the same column
# carried across.
#
# The TEXT columns do NOT get this treatment and must not: they are NOT NULL
# DEFAULT '', so their "nothing" is the empty string, and a COALESCE over it
# could not distinguish a caller saying nothing from a caller clearing
# `last_error`. Clearing `last_error` is something the pipeline genuinely needs
# to do -- a photograph that failed, was retried and got through must not carry
# yesterday's traceback into `cleared`. Hence the assembled clause below.
_COALESCE_ON_CONFLICT = ("dh_id", "released")


def _update_clause(column: str) -> str:
    if column in _COALESCE_ON_CONFLICT:
        return f"{column} = COALESCE(EXCLUDED.{column}, {TABLE}.{column})"
    return f"{column} = EXCLUDED.{column}"


def _insert_sql(given: Iterable[str]) -> str:
    """The upsert, with a `SET` clause covering exactly the fields handed in.

    Assembled per call rather than held as a module constant, which is the one
    place this module departs from the shape of every other record store here.
    The reason is the guarantee in the module docstring: a caller that knows only
    the state must not blank the dealer, and a caller that means to clear
    `last_error` must be able to. One fixed statement can have either of those
    and not both.

    Nothing in the string comes from the caller. `given` is filtered against
    `_WRITABLE_COLUMNS` before it arrives, so every fragment is one of eleven
    compile-time constants and the values still travel as parameters. There is no
    interpolation of anything a request could influence.
    """
    clauses = list(_ALWAYS_SET) + [
        _update_clause(column) for column in _WRITABLE_COLUMNS if column in given
    ]
    return (
        f"INSERT INTO {TABLE} ({', '.join(PIPELINE_COLUMNS)}) "
        f"VALUES ({', '.join(['%s'] * len(PIPELINE_COLUMNS))}) "
        "ON CONFLICT (image_id) DO UPDATE SET "
        + ", ".join(clauses)
        # The visit that filed the photograph first keeps the row: the same
        # bytes filed on another visit (a copy) must not move it. A caller that
        # names no visit, or a row that has none yet, moves it as before.
        + f" WHERE {TABLE}.dh_id IS NULL OR EXCLUDED.dh_id IS NULL"
        + f" OR {TABLE}.dh_id = EXCLUDED.dh_id"
        # Read back with `.select` at the call site and not `.execute`, because
        # `RecordDatabase.execute` gives back a rowcount and throws the rows
        # away. `RETURNING *` is how `mark` hands the caller the row the database
        # really holds -- including the `entered_at` it decided not to move --
        # without a second read that could see a different row.
        + " RETURNING *"
    )


# Newest first, for the funnel and for every list a person reads as a log. The
# `entered_at IS NULL` guard is the house pattern and `ingest_queue` explains it
# at length: PostgreSQL's bare DESC already puts NULLs first, so writing the
# guard makes the position deterministic rather than a property of the planner,
# and `to_row` defaults the column to now, so the case should not arise at all.
_ORDER_RECENT = "ORDER BY entered_at IS NULL, entered_at DESC, image_id ASC"

# Oldest first, for the two places this table is read as a worklist rather than
# as a log: `all(stuck_for_s=...)` and `oldest_in()`. A stuck list sorted newest
# first buries the row that has been waiting longest under the ones that arrived
# this morning, which is precisely backwards for the person working through it.
# Here the NULL guard is load-bearing rather than belt and braces: a non-terminal
# row with no `entered_at` cannot be measured against any cutoff, the stuck
# filter deliberately includes it, and NULLs first puts it at the top of the
# worklist where somebody will see it.
_ORDER_OLDEST = "ORDER BY entered_at IS NULL, entered_at ASC, image_id ASC"


def _text(value: Any, limit: Optional[int] = None) -> str:
    """A column's text as one whitespace-normalised string, never None.

    The strip is not cosmetic. `intake_id` is CHAR(64) and PostgreSQL blank-pads
    CHAR on read, so a row with no intake check behind it comes back as
    sixty-four spaces rather than as ''. Untrimmed, `if row["intake_id"]:` is
    True for every such row and the caller goes looking in `image_intake` for a
    check filed under a key of whitespace. `app/core/ingest_queue.py` hit exactly
    this and documents it.
    """
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    """A three-state flag as 1, 0 or None.

    None where the caller did not say, which is a different fact from 0 and is
    the reason `released` is SMALLINT NULL rather than a boolean with a default.
    An empty string is treated as "did not say" for the same reason an unanswered
    enum is '' elsewhere in this schema: both spellings of silence reach this
    function from different callers and neither of them means False.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    text = str(value).strip().lower()
    if not text:
        return None
    return 1 if text in ("1", "true", "yes", "t") else 0


def _as_int(value: Any) -> Optional[int]:
    """An integer column, or None. Never raises on rubbish.

    `isinstance(value, bool)` first, because `int(True)` is 1 and a caller
    passing a flag where `dh_id` belongs would otherwise file the photograph
    against `dealerhistory` row 1, which exists and belongs to somebody else.
    `workflow_record._as_int` guards it the same way.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_timestamp(value: Any) -> Optional[str]:
    """Local time as '%Y-%m-%d %H:%M:%S', which is what every table here holds.

    Copied from `intake_challenge._as_timestamp` rather than from
    `intake_record`'s, which reaches the same rendering through
    `.isoformat(sep=" ")`. The two are not byte-identical on every input and the
    house rule is to follow the module beside you; this table's nearest
    neighbours are the queue and the challenge, which both use this one.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _now() -> str:
    """This machine's clock, as a string. `datetime.now()`, never `utcnow`.

    Every timestamp this service has ever written is local, so a UTC one here
    would sort five and a half hours behind the rest of them -- and `entered_at`
    is compared against the cutoff `_cutoff` computes from this same clock, so a
    mixture would make a fifteen-minute stuck window mean five and a half hours
    or nothing at all, depending on which row it landed on.
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _cutoff(older_than_s: Any) -> str:
    """The moment a row must predate to count as stuck, in the column's rendering.

    Computed from THIS process's clock, in the same local '%Y-%m-%d %H:%M:%S'
    string the column holds, so the comparison is between two values from one
    source. If the application and the database sit on machines whose clocks
    disagree, this function's idea of fifteen minutes is off by the difference;
    measure that before trusting a tight window. `ingest_queue.release_stale`
    computes its cutoff the same way and carries the same warning.

    Floored at one second. A zero or negative window would ask for rows older
    than the future, which is every row -- and a caller passing 0 almost
    certainly means "anything that has been sitting for any time at all" rather
    than "nothing".
    """
    seconds = max(1, int(older_than_s or 0))
    return datetime.fromtimestamp(datetime.now().timestamp() - seconds).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _as_state(value: Any) -> str:
    """One of the nine words, or '' for anything else.

    Unlike `ingest_queue._as_state` this has NO default, and the absence is the
    decision. A queue row whose state cannot be read is safely treated as
    `waiting`, where the worst case is one repeated claim. There is no equivalent
    safe guess here: `described` would claim $0.002828 was spent that may not
    have been, `held` would refuse a photograph nobody refused, and `cleared`
    would let a flagged one past head office. So an unrecognised state is refused
    by `mark` rather than corrected, and '' is how this function says so.
    """
    text = _text(value).lower()
    return text if text in ALL_STATES else ""


def is_terminal(state: Any) -> bool:
    """Whether a photograph in this state is finished rather than stuck.

    Exported because the screens and the stuck filter have to agree about it, and
    the alternative is `TERMINAL_STATES` re-spelled in a component where nobody
    will remember to add the tenth state to it.
    """
    return _as_state(state) in TERMINAL_STATES


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """One record as the values that go into `image_pipeline`.

    `entered_at` defaults to now, which is what keeps `_ORDER_RECENT`'s NULL
    guard a formality rather than a load-bearing branch. A value handed in is
    honoured -- for a backfill filling this table from the logs, where the honest
    timestamp is the log's and not this run's -- and it reaches the INSERT only:
    `_WRITABLE_COLUMNS` excludes the column, so no `mark` against an existing row
    can move it except by changing the state.

    `state` goes through `_as_state` and so may come back '', which is not a state
    any query matches. `mark` checks for that before it writes; this function's
    job is to shape values, not to police them.
    """
    return {
        "image_id": _text(record.get("image_id"), 128),
        "state": _as_state(record.get("state")),
        "entered_at": _as_timestamp(record.get("entered_at")) or _now(),
        "source_url": _text(record.get("source_url"), MAX_URL_LENGTH),
        "dh_id": _as_int(record.get("dh_id")),
        "dealer_id": _text(record.get("dealer_id"), MAX_DEALER_LENGTH),
        "post_user": _text(record.get("post_user"), MAX_USER_LENGTH),
        "visit_date": _text(record.get("visit_date"), MAX_DATE_LENGTH),
        "released": _as_smallint(record.get("released")),
        "intake_id": _text(record.get("intake_id"), 64),
        "last_error": _text(record.get("last_error"), MAX_ERROR_LENGTH),
    }


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row as the shape an API response and a screen both want.

    Three conversions, all of them wrong by default if nobody makes them:

      * `intake_id` is trimmed, because CHAR(64) blank-pads and an unpadded '' is
        the only value a caller can usefully test.
      * `dh_id` is a real int, so a screen can compare it without coercing first.
      * `released` comes back True, False or None, and the None is the answer that
        matters -- a screen drawing a cross for "nobody ever objected" would be
        inventing a decision nobody took.

    `state` goes through `_as_state`, so a row a hand-written INSERT left holding
    something unrecognisable reads as '' here rather than as a tenth state the
    funnel would then have to explain. `counts()`'s `total` is where such a row
    shows up as a number that does not add up.
    """
    released = row.get("released")
    return {
        "image_id": _text(row.get("image_id"), 128),
        "state": _as_state(row.get("state")),
        "entered_at": _as_timestamp(row.get("entered_at")),
        "source_url": _text(row.get("source_url"), MAX_URL_LENGTH),
        "dh_id": _as_int(row.get("dh_id")),
        "dealer_id": _text(row.get("dealer_id"), MAX_DEALER_LENGTH),
        "post_user": _text(row.get("post_user"), MAX_USER_LENGTH),
        "visit_date": _text(row.get("visit_date"), MAX_DATE_LENGTH),
        "released": None if released is None else bool(_as_smallint(released)),
        "intake_id": _text(row.get("intake_id"), 64),
        # '' rather than None: the column is NOT NULL, and a screen that renders a
        # sentence only when there is one reads the empty string perfectly well.
        "last_error": _text(row.get("last_error"), MAX_ERROR_LENGTH),
    }


class PipelineStore:
    """The `image_pipeline` table, keyed by `image_id`. One mutable row a photograph.

    The only store in this package whose rows are edited. See the module docstring
    for why that is safe here and nowhere else: every fact in a row is also in an
    append-only log, so this table can be dropped and rebuilt without losing
    anything, and what it buys is the funnel in one query.

    `mark` swallows everything. Every read raises, exactly as the other stores'
    reads do: a screen that cannot reach the database should say so rather than
    draw an empty funnel, which looks identical to a service with no work in it.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        # No `_ensure_columns` here, and that is not an omission. This table is
        # new in this change, so no deployment has an older shape of it to
        # migrate -- `ensure_table` creating it with all eleven columns is the
        # whole story.
        #
        # If it ever gains a twelfth, copy the pattern from
        # `app/core/intake_challenge.py` and not from `intake_record`, and mind
        # the trap that module records: `CREATE_TABLE_SQL` here ENDS IN THREE
        # `CREATE INDEX` STATEMENTS, one of them over `(state, entered_at)`, and
        # `ensure_table` runs every statement in the string even against a table
        # that already exists. Against an older table missing a column an index
        # names, that CREATE INDEX fails -- so the ALTERs have to run BEFORE
        # `ensure_table`, which is the reverse of the obvious order. It is a live
        # bug this repo has already hit once.
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- writing ------------------------------------------------------------

    def mark(self, image_id: str, state: str, **fields: Any) -> Dict[str, Any]:
        """Move one photograph to a state. The only write this table has.

        One statement -- `INSERT ... ON CONFLICT (image_id) DO UPDATE` -- so the
        first gate to touch a photograph creates its row and every gate after it
        moves that same row, and no caller has to know which case it is in.

        **`entered_at` is refreshed only when the state actually changes.** In the
        SQL, with a `CASE` on the excluded state, and not with a read-then-write:
        see `_ALWAYS_SET`. Re-marking a photograph into the state it already holds
        leaves the clock alone, because "how long has this been stuck" must not
        decay into "how long since something last touched it".

        **Fields given are written; fields not given are left alone.** So
        `mark(image_id, STATE_CLEARED)` from gate 4, months after the ingest, does
        not blank the dealer the ingest route recorded. `last_error=''` genuinely
        clears the column, which is why the `SET` clause is assembled from the
        keyword arguments rather than fixed. `dh_id` and `released` go through a
        COALESCE instead, so naming either with None leaves it alone: for those
        two NULL is the column's own "never said", and not a value a caller
        reaches by writing it.

        A keyword this table has no column for is dropped with a warning rather
        than silently ignored -- `mark(image_id, state, dealer='X')` is a typo
        somebody needs telling about, and the log line is the only place it can be
        told.

        **Never fatal, and further so than any other write here.** A database
        failure is caught, logged at warning and swallowed. So is a blank
        `image_id`, and so is a state outside `STATES` -- neither raises, where
        `IngestQueueStore.enqueue` raises on the first of them. The difference is
        what the row is for: a queue row IS the work, so losing it loses the
        ingest, while this row is a note about work that is happening anyway. The
        vector is the thing worth having, the verdict is the thing the caller
        asked for, and a cursor must never be the reason either is lost.

        Returns the row the database now holds, from `RETURNING *`. On any failure
        it returns the row it MEANT to write, so a caller composing a response is
        never handed None -- and that dict is honestly what was intended rather
        than what is stored, with the warning in the log as the only record that
        the two diverged. A refused state comes back as '', which is the one
        reading a caller can test for if it wants to.
        """
        row = to_row({**fields, "image_id": image_id, "state": state})
        try:
            if not row["image_id"]:
                # A row keyed on nothing could never be matched back to a
                # photograph by any later reader, so there is nothing to gain by
                # writing it. Warned rather than raised: see the docstring.
                logger.warning("Not marking a pipeline row with no image_id (state %r)", state)
                return normalise(row)
            if not row["state"]:
                logger.warning(
                    "Not marking %s: %r is not one of %s",
                    row["image_id"],
                    state,
                    ", ".join(ALL_STATES),
                )
                return normalise(row)
            unknown = sorted(name for name in fields if name not in PIPELINE_COLUMNS)
            if unknown:
                logger.warning(
                    "Ignoring field(s) %s: %s has no such column",
                    ", ".join(unknown),
                    TABLE,
                )
            given = [name for name in fields if name in _WRITABLE_COLUMNS]
            written = self.db.select(
                _insert_sql(given), [row[column] for column in PIPELINE_COLUMNS]
            )
            if written:
                return normalise(written[0])
            # No row back: the photograph's row belongs to another visit (the
            # `WHERE` on the update), so it stays as that visit left it.
            held = self.get(row["image_id"])
            if held is not None:
                logger.info("Left %s at %s: its row belongs to visit %s, not %s",
                            row["image_id"], held.get("state"), held.get("dh_id"), row.get("dh_id"))
                return held
            logger.warning("The pipeline upsert for %s returned no row", row["image_id"])
            return normalise(row)
        except Exception as exc:  # noqa: BLE001 -- never fatal, see the docstring
            logger.warning(
                "Could not move %s to %s in the pipeline: %s",
                row["image_id"],
                row["state"],
                exc,
            )
            return normalise(row)

    def clear(self) -> int:
        """Empty the table. For tests, and for rebuilding the cursor from the logs.

        Safe in a way `IngestQueueStore.clear` is not, and for the reason this
        table is mutable at all: every row here is derived from an append-only
        log, so a cleared table is a funnel that has to be rebuilt rather than a
        fact that has been destroyed.

        Counted first, so the caller learns how much went. The count and the
        delete are two statements and a row arriving between them is deleted
        without being counted; the number is a report and not a guarantee, which
        is the same bargain `ComparisonRecordStore.clear` makes.
        """
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        """Where one photograph has got to, or None if this table never heard of it.

        None is a real answer and not an error: a photograph ingested before this
        table existed has no row, and so does one whose `mark` was swallowed. A
        caller deciding whether to let bytes past the door must read None as
        "nothing recorded" and go and ask the logs, NOT as "never refused" --
        that second reading is the laundering bug in a new place.
        """
        key = _text(image_id, 128)
        if not key:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s", (key,))
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many photographs at once -- one query, not one per row.

        What every log screen needs: a page of photographs, each carrying where it
        has got to, without a round trip per row. Keyed by `image_id` on the way
        out so the caller can join it back to the page it already holds. An id
        with no row is simply absent, which is the honest answer -- there is no
        row, rather than a row saying nothing.
        """
        wanted = [key for key in {_text(one, 128) for one in image_ids} if key]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders})", wanted)
        return {_text(row.get("image_id"), 128): normalise(row) for row in rows}

    def all(
        self,
        limit: int = 50,
        offset: int = 0,
        state: Optional[str] = None,
        dealer_id: Optional[str] = None,
        stuck_for_s: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """A page of the pipeline.

        **The order depends on what was asked for.** Without `stuck_for_s` this is
        NEWEST first: the table is being read as a log, and the row a person is
        looking for in a log is the one that just happened. With `stuck_for_s` it
        is OLDEST first, because that call is a worklist and the row that has
        waited longest is the one to work on -- a stuck list sorted newest first
        buries it under this morning's arrivals. The same disagreement
        `ingest_queue.all` settles the same way.

        **`stuck_for_s` is the one filter with teeth.** Rows whose `entered_at` is
        older than that many seconds and whose state is not in `TERMINAL_STATES`
        -- see the long note there for which states count as finished and, more
        importantly, which deliberately do not: `held`, `in_review` and `cleared`
        are all chaseable, and all three are where this pipeline actually stalls.

        A non-terminal row with a NULL `entered_at` is INCLUDED, whatever the
        cutoff. It should not exist -- `to_row` defaults the column to now -- but
        one that does exist cannot be measured against any cutoff, and the
        alternative to including it is a photograph no query in this module can
        ever see again, which is exactly what the stuck filter is for.
        `_ORDER_OLDEST` puts NULLs first, so it lands at the top of the worklist.
        `ingest_queue.release_stale` treats a NULL `started_at` the same way and
        for the same reason.

        The filters are applied in the database and not by the caller, for the
        reason `ComparisonRecordStore.all` records: a page of fifty rows with
        three held ones in it is not a page of three held rows, and paging over
        the difference silently skips work.

        `state` and `stuck_for_s` together are honest and may well be empty:
        asking for the `staged` rows that are stuck returns nothing at all,
        because `staged` is finished by definition. That is the right answer
        rather than a case worth special-casing.
        """
        clauses: List[str] = []
        params: List[Any] = []
        wanted = _text(state).lower()
        if wanted:
            if wanted not in ALL_STATES:
                # A state that cannot exist narrows to nothing, rather than being
                # ignored and quietly returning the whole table as though the
                # filter had been honoured. The version of this that returns
                # everything is one of the four failures `workflow_build` was
                # written about.
                return []
            clauses.append("state = %s")
            params.append(wanted)
        else:
            # The backfilled corpus is not part of the funnel, so an unfiltered
            # page does not list it (and `counts()["total"]` does not count it).
            clauses.append(f"state <> '{STATE_CORPUS}'")
        dealer = _text(dealer_id, MAX_DEALER_LENGTH)
        if dealer:
            clauses.append("dealer_id = %s")
            params.append(dealer)
        if stuck_for_s is not None:
            clauses.append("(entered_at IS NULL OR entered_at < %s)")
            params.append(_cutoff(stuck_for_s))
            clauses.append(f"state NOT IN ({_TERMINAL_SQL})")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = _ORDER_OLDEST if stuck_for_s is not None else _ORDER_RECENT
        sql = f"SELECT * FROM {TABLE} {where} {order}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [max(0, int(limit)), max(0, int(offset))]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(max(0, int(offset)))
        return [normalise(row) for row in self.db.select(sql, params)]

    def counts(self) -> Dict[str, int]:
        """The nine buckets, plus the total. ONE query. This is the funnel.

        One statement with `COUNT(*) FILTER` rather than nine `SELECT COUNT(*)`s,
        because this is a header asked for on every page load -- the same argument
        `ComparisonRecordStore.verdict_mix` makes for grouping in the database
        instead of tallying in Python, and the reason this table exists at all
        rather than the screen folding four logs.

        The keys are the nine states in pipeline order plus `total`, so a caller
        can iterate `STATES` and draw the funnel without knowing anything else
        about this module.

        **`total` is not the sum of the other nine, and is carried for that
        reason.** `mark` refuses a state it does not recognise, so a row holding
        something else should be impossible -- but a hand-written INSERT or an
        older build could leave one, and a set of buckets that quietly did not add
        up to the table would be the only sign of it.
        """
        row = self.db.select_one(
            f"SELECT COUNT(*) FILTER (WHERE state <> '{STATE_CORPUS}') AS total, "
            + ", ".join(
                f"COUNT(*) FILTER (WHERE state = '{state}') AS {state}"
                for state in ALL_STATES
            )
            + f" FROM {TABLE}"
        ) or {}
        counted = {state: max(0, _as_int(row.get(state)) or 0) for state in ALL_STATES}
        # `corpus` is reported but is not part of the funnel or of its total.
        counted["total"] = max(0, _as_int(row.get("total")) or 0)
        return counted

    def oldest_in(self, state: str) -> Optional[str]:
        """When the longest-waiting photograph in one state entered it, or None.

        The other half of `counts()`, and the more useful half. Two hundred rows
        `in_review` is fine if the oldest of them arrived ninety seconds ago and
        is a broken process if it arrived on Tuesday -- a count alone cannot tell
        those apart, and it is this second reading that says whether anybody is
        actually working the queue.

        Read with `select_one` rather than `scalar` on purpose: `scalar` returns
        its default for a NULL, so it could not tell a state with no rows in it
        from one whose oldest row has no timestamp, and those are different
        faults. An unrecognised state is None as well, for the reason `all()`
        returns nothing for one.
        """
        wanted = _text(state).lower()
        if wanted not in ALL_STATES:
            return None
        row = self.db.select_one(
            f"SELECT entered_at FROM {TABLE} WHERE state = %s {_ORDER_OLDEST} LIMIT 1",
            (wanted,),
        )
        if row is None:
            return None
        return _as_timestamp(row.get("entered_at"))

    def count(self, state: Optional[str] = None) -> int:
        """Rows in the table, or rows in one state. The shape every store here has.

        `counts()` is what a screen wants; this is what `clear()` and a health
        check want. An unrecognised state counts zero rather than everything, for
        the reason `all()` returns nothing for one.
        """
        wanted = _text(state).lower()
        if not wanted:
            return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        if wanted not in ALL_STATES:
            return 0
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE state = %s", (wanted,), 0))


_pipeline: Optional[PipelineStore] = None


def get_pipeline_store() -> PipelineStore:
    global _pipeline
    if _pipeline is None:
        _pipeline = PipelineStore()
    return _pipeline


def reset_pipeline_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _pipeline
    _pipeline = None

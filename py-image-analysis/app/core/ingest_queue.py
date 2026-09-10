"""The waiting line: photographs the door accepted and nothing has fraud-checked yet.

**Read this before you read the table name.** The table is still called
`image_ingest_queue` and a row in it no longer means what that name says. It used
to mean "the front door admitted this photograph and nobody has bought its
embedding yet": phase one ran the intake gate inside the caller's request and
filed the two expensive steps -- the embed and the fifty-eight-field vision probe
-- here, for one background worker to buy later. That is what every sentence in
this module used to argue for, and it is why `want_scene` and `mime_type` are
columns at all.

It now means "this photograph is described, the door accepted it, and gate 3 has
not compared it against anything yet". The pipeline was reordered so that the
embed and the probe run BEFORE the gate rather than after it -- see
`INGEST_PROBE_BEFORE_GATE` -- because the gate's own refusals are the corpus any
re-fit of the gate has to be measured against, and under the old order a refused
photograph left no vector and no questionnaire to measure anything with. So by
the time a row reaches this table the $0.002828 has already been spent, the
vector is in the corpus, the questionnaire is in `image_scenes`, and what is
deferred is the comparing: candidates, cosines and one Gemini verdict, at
$0.0009 to $0.0045 a photograph.

The name did not change with the meaning because the DDL below is compared
against `scripts/postgres_init.sql` as an exact whitespace-normalised string by
tests/test_record_db.py, and renaming a live table to improve a docstring is not
a trade worth making. The next reader is who this paragraph is for.

**What did not change is why anything is deferred at all.** The caller is a field
executive standing in front of a building with two bars of signal, and the only
question they asked is the door's -- "send this again" or "that is filed". The
verdict is not their business and it is not answerable inside their request
anyway: a fraud check reads back neighbours the corpus may only be about to
learn. So the request stops when the door has ruled and this table holds the
rest, exactly as before.

**Why a table and not an in-process queue.** An `asyncio.Queue` would have been
four lines and would have lost its contents on every deployment, which in this
service means losing the fraud check for photographs the caller was already told
were accepted -- and the caller was told that in a 200, so nothing would ever ask
again. A row survives a restart, survives the `docker compose down` this repo's
operators do often enough that the forty-second hang it causes is written down,
and can be read by a person who wants to know why a photograph taken this morning
has no verdict against it yet. The cost of that is a table with a state column,
which is the cost being paid here.

**The primary key is the photograph, not the event.** `PRIMARY KEY (image_id)`,
and `image_id` is a hash of the bytes -- so one row per photograph, for ever, no
matter how many links it arrives under. It has a consequence worth stating
plainly rather than discovering: a second challenge, on a second `intake_id`, for
the same bytes overwrites the first row's `intake_id`. The row records which
check most recently sent this photograph down the line, not every check that ever
did; `image_intake` is append-only and is where the full history lives.

**`state` is a four-word machine and `enqueue` is one statement.**

    (no row) --enqueue--> waiting --claim_next--> running --finish--> done
                             ^                       |                 |
                             |                       +--finish--> error
                             +---- requeue / release_stale / enqueue --+

  * `waiting` re-enqueued is refreshed but **does not move**. The place in the
    line is the moment the photograph was accepted, and re-submitting the same
    photograph must not let it jump ahead of everything queued behind it. What
    does get refreshed is the working set -- an `intake_id`, a link, the
    metadata -- because the second submission may know something the first did
    not, most usefully a `dealer_id` where the first arrival carried none.
  * `running` and `done` are left **entirely** alone. A running row belongs to
    the worker holding it, and resetting it under that worker would run one
    photograph past the judge twice and file two verdicts about it. A done row
    has already been checked; re-queueing it would buy a second Gemini call to
    reach the answer already sitting in `image_comparisons`.
  * `error` resets to `waiting` and goes to the **back** of the line, with
    `attempts` kept. Kept rather than reset because the count is the only thing
    that distinguishes a photograph that failed once from one that has failed
    eleven times, and a drain script or a screen needs to be able to stop
    retrying something. Back of the line rather than the front because a retry
    must not starve the photographs that arrived while it was failing.

**`done` means the check RAN, not that the photograph is innocent.** This is the
one thing about the new meaning that is easiest to read backwards. A photograph
the judge called fraudulent, and a clean one that came through a challenge and
therefore still has to go past head office, both finish `done` here: the queue's
question is "has gate 3 happened", and it has. Where the photograph went next is
`image_pipeline.state` -- `cleared` or `in_review` -- and what has to be decided
about it is a row in `image_reviews`. `error` is kept for the narrow case of a
check that could not be made at all, so that it is tried again; spending it on
"the verdict was bad news" would put every fraudulent photograph in front of the
judge three more times at up to $0.0045 a go and then give up on it.

All of the state machine lives in the `ON CONFLICT (image_id) DO UPDATE ...
WHERE` of a single `INSERT`, and not in a read-then-write. Two callers can
genuinely race here -- the same bytes submitted twice in the same second, or a
challenge landing while a re-submission is in flight -- and a read-then-write
loses that race silently, in the direction of resetting a row somebody is working
on. The database decides.

**One worker, and `FOR UPDATE SKIP LOCKED` is not a contradiction of that.**
Runs are sequential everywhere in this service; the concurrency machinery was
deliberately deleted rather than pinned to one, and nothing here reintroduces it
-- no pool, no semaphore, no lanes, one item at a time in `queued_at` order. The
`SKIP LOCKED` in `claim_next` is row-level correctness for the claim itself, and
it earns its place because the single worker is not the only thing that can
claim: drains under `scripts/` exist, and an operator running one by hand while
the watcher is up would otherwise hand the same row to both. It costs nothing
when there is only one claimant, which is the ordinary case.

**Timestamps are local strings at one-second resolution**, as everywhere else
here, and that resolution is why the ordering carries `image_id` as a tiebreaker.
A bulk submission puts twenty rows in the same second; without a second key the
order within that second is whatever the planner felt like, and a queue whose
order changes between two reads is a queue nobody can reason about.

`meta` is JSON text and comes back as a dict. It carries the provenance the route
would have stamped on the vector -- the `dh_id`, the dealer number, the posting
user, the visit date -- and it is load-bearing now in a way it was not before.
The worker picks a photograph's candidates out of `dealerhistory` by DEALER,
minutes later, with no request around it to ask; a row whose `meta` lost its
`dealer_id` still gets a fraud check, but two of the four ways of looking
(`same_dealer` and `nearest_date`) come back empty and the verdict is reached on
a thinner dossier than it should have been.

**`want_scene` and `mime_type` are VESTIGIAL. Nothing writes them any more.**

Both were about buying the embed, and the embed no longer happens here.
`mime_type` told the worker what kind of file it was about to fetch and hand to
`ingest_image`; nothing downstream of the door reads bytes at all now, so there
is no fetch and no file. `want_scene` told the worker whether to buy the
fifty-eight-field probe, and by the time a row exists the probe has already been
run -- or deliberately not run, which is `SCENE_ANALYSIS_ENABLED`'s decision and
was taken one gate earlier.

They are still columns, and deliberately so. The DDL below is a hand-kept copy of
`scripts/postgres_init.sql`, and tests/test_record_db.py compares the two as
exact whitespace-normalised strings -- so dropping a column here is a failing
test there and a migration nobody has written yet. `to_row` therefore writes `''`
and NULL into them whatever a caller passes, so that no NEW row records a value
that could only mislead the next reader, while `normalise` still reads them back,
because rows written before the reorder do carry values and a screen listing the
queue must not raise on one. They should both go in a later migration, from
`scripts/postgres_init.sql` first and this copy second.
"""
import json
import logging
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "IngestQueueStore",
    "QUEUE_COLUMNS",
    "STATES",
    "STATE_DONE",
    "STATE_ERROR",
    "STATE_RUNNING",
    "STATE_WAITING",
    "TABLE",
    "get_ingest_queue_store",
    "normalise",
    "reset_ingest_queue_store",
    "to_row",
]

TABLE = "image_ingest_queue"

# The four words `state` holds. Constants rather than literals scattered through
# the SQL because three of the statements below select on them and one writes
# them, and a typo in a string literal inside an f-string inside a WHERE clause
# is a queue that silently never drains rather than an error anybody sees.
STATE_WAITING = "waiting"
STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_ERROR = "error"

# In the order a row passes through them, which is also the order `counts()`
# reports and the order a screen should read.
STATES = (STATE_WAITING, STATE_RUNNING, STATE_DONE, STATE_ERROR)

# The two `finish()` accepts. The check ran or it could not be made; there is no
# third ending, and `waiting` or `running` arriving here would be a caller trying
# to un-claim a row, which is `requeue`'s job and not this one's. Note that
# `done` is not a verdict -- a photograph the judge called fraudulent finishes
# `done` as surely as a clean one, because the queue's question is whether gate 3
# happened. What it found is in `image_comparisons` and `image_pipeline`.
_FINAL_STATES = (STATE_DONE, STATE_ERROR)

# `source_url` and `message` are TEXT and so have no length the database will
# enforce, but both arrive from outside and neither is worth an unbounded column
# in practice. 2048 is what `url_record` caps a link at, so a link that fits
# there fits here; 1000 is what the other record modules keep a failure sentence
# to, on the measured grounds that a driver's traceback is not a message.
MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

# Who sent the photograph down the line: 'ingest' for the ordinary front door,
# 'challenge' for one a field executive argued back into the queue, 'watcher' or
# a script name for a fill-in. Capped short because it is a label and not a
# sentence -- the sentence is the challenge's `reason`, on its own row.
#
# It is read as well as written now, and by the one place it matters most. A row
# whose `released_by` is 'challenge' arrived past a refusal somebody objected to,
# and gate 3 must send it to head office EVEN IF THE VERDICT IS CLEAN -- see
# `IngestQueueWorker._run_one` and REVIEW_REQUIRED_FOR_CHALLENGE. Losing this
# label would not fail anything visibly; it would quietly let a challenged
# photograph walk straight into a stage reading, which is the one outcome the
# challenge mechanism exists to prevent.
MAX_RELEASED_BY_LENGTH = 64

QUEUE_COLUMNS = [
    "image_id",
    # The check that admitted or released this photograph. CHAR(64) to match
    # `image_intake.intake_id`, so the join back is a primary-key lookup -- and
    # blank-padded on read, which is why every comparison against it below is
    # wrapped in TRIM. See `_text` and `normalise`.
    "intake_id",
    # The link the photograph arrived under, and now an IDENTIFIER rather than a
    # source: the worker no longer fetches anything. It is what `image_urls`,
    # `image_comparisons` and `dealerhistory` are all keyed by, so it is how one
    # row's photograph is set against its neighbours' -- and it is legitimately
    # blank for an upload, which arrived up a request and has no link at all.
    # Gate 3 still runs on a blank one, off the `image_id`; what it loses is the
    # saved pair rows, which are keyed by two links. See the worker.
    "source_url",
    # VESTIGIAL. It told the old worker what kind of file it was about to fetch;
    # nothing past the door reads bytes any more. Kept because the DDL is
    # compared against scripts/postgres_init.sql. See the module docstring.
    "mime_type",
    # The place in the line, and the only thing the drain order reads.
    "queued_at",
    "released_by",
    "state",
    "attempts",
    # VESTIGIAL, like `mime_type`. It decided whether the deferred ingest bought
    # the fifty-eight-field probe; the probe is now bought one gate earlier, so
    # by the time a row exists the question has already been answered and the
    # answer is in `image_scenes`. NULL on every row written from here on.
    "want_scene",
    # The provenance as JSON text -- dh_id, dealer_id, post_user, visit_date --
    # because the worker runs with no request around it to ask again, and picks
    # this photograph's candidates out of `dealerhistory` by dealer.
    "meta",
    "started_at",
    "finished_at",
    "message",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two as
# whitespace-normalised strings, so an alignment change here is a failing test
# there and not a cosmetic edit.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  image_id     VARCHAR(128)  NOT NULL,
  intake_id    CHAR(64)      NOT NULL DEFAULT '',
  source_url   TEXT          NOT NULL DEFAULT '',
  mime_type    TEXT          NOT NULL DEFAULT '',
  queued_at    TIMESTAMP     NULL,
  released_by  TEXT          NOT NULL DEFAULT '',
  state        TEXT          NOT NULL DEFAULT 'waiting',
  attempts     SMALLINT      NOT NULL DEFAULT 0,
  want_scene   SMALLINT      NULL,
  meta         TEXT          NOT NULL DEFAULT '',
  started_at   TIMESTAMP     NULL,
  finished_at  TIMESTAMP     NULL,
  message      TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (image_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_state ON {TABLE} (state, queued_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_queued_at ON {TABLE} (queued_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_intake ON {TABLE} (intake_id);"""

# The drain order, and the only order in which this queue is fair.
#
# `queued_at IS NULL` first is the house guard -- the shape `IntakeRecordStore.all`
# uses -- and it matters here for a reason that reads backwards at first. In
# PostgreSQL a bare ASC already sorts NULLs last, so a row whose timestamp write
# somehow failed sits behind every timestamped row and is drained only when the
# queue empties. Writing the guard makes that deterministic rather than a
# property of the planner, and `to_row` never writes NULL in the first place --
# it defaults `queued_at` to now -- so the case should not arise at all. Belt and
# braces, on a column whose NULL would strand work.
#
# `image_id ASC` is the tiebreaker, and it is not decoration. Timestamps here are
# '%Y-%m-%d %H:%M:%S' -- one-second resolution -- and a bulk submission puts
# dozens of rows in the same second. Without a second key the order inside that
# second is arbitrary and can differ between two reads of the same queue.
_ORDER_WAITING = "ORDER BY queued_at IS NULL, queued_at ASC, image_id ASC"

# Newest first, for every view that is not the drain order. See `all()`.
_ORDER_RECENT = "ORDER BY queued_at IS NULL, queued_at DESC, image_id ASC"

# One statement for the whole state machine.
#
# The `WHERE` on the DO UPDATE is what protects a `running` or a `done` row: a
# conflict against one of those updates nothing at all and returns nothing, and
# `enqueue` then reads the row back to hand the caller what is really there. The
# alternative -- read the state, then decide, then write -- loses the race
# between two submissions of the same bytes, and loses it in the worst
# direction, by resetting a row a worker is holding.
#
# Every one of the five refreshed columns keeps its existing value when the
# incoming one is blank, rather than overwriting it with the blank. That is what
# makes a challenge release safe: the challenge knows the `intake_id` and the
# `released_by` and nothing else, and must not wipe the `source_url` the original
# submission recorded. `want_scene` keeps its COALESCE and `mime_type` its CASE
# purely so that a row written before the reorder is not blanked by a re-enqueue
# after it; `to_row` now supplies NULL and '' for both, so neither clause can do
# anything on a new row. See the module docstring on why they are vestigial.
#
# `queued_at` moves only out of `error`, which is the retry going to the back of
# the line; a `waiting` row keeps the place it has held since it arrived.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(QUEUE_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(QUEUE_COLUMNS))}) "
    "ON CONFLICT (image_id) DO UPDATE SET "
    f"intake_id = CASE WHEN TRIM(EXCLUDED.intake_id) <> '' "
    f"THEN EXCLUDED.intake_id ELSE {TABLE}.intake_id END, "
    f"source_url = CASE WHEN EXCLUDED.source_url <> '' "
    f"THEN EXCLUDED.source_url ELSE {TABLE}.source_url END, "
    f"mime_type = CASE WHEN EXCLUDED.mime_type <> '' "
    f"THEN EXCLUDED.mime_type ELSE {TABLE}.mime_type END, "
    f"released_by = CASE WHEN EXCLUDED.released_by <> '' "
    f"THEN EXCLUDED.released_by ELSE {TABLE}.released_by END, "
    # '{}' is what `_meta_to_json` renders an empty dict as, so both spellings
    # of "the caller said nothing about metadata" are treated as saying nothing.
    # A plain string and not an f-string, so the braces stay braces.
    "meta = CASE WHEN EXCLUDED.meta NOT IN ('', '{}') "
    f"THEN EXCLUDED.meta ELSE {TABLE}.meta END, "
    f"want_scene = COALESCE(EXCLUDED.want_scene, {TABLE}.want_scene), "
    f"queued_at = CASE WHEN {TABLE}.state = '{STATE_ERROR}' "
    f"THEN EXCLUDED.queued_at ELSE {TABLE}.queued_at END, "
    f"state = '{STATE_WAITING}', "
    # Explicit, though omitting the column would have the same effect. The rule
    # that a retry keeps its count is the kind of thing a later reader checks
    # for in the statement, and an absence is not an answer to that question.
    f"attempts = {TABLE}.attempts, "
    "started_at = NULL, "
    "finished_at = NULL, "
    "message = '' "
    f"WHERE {TABLE}.state IN ('{STATE_WAITING}', '{STATE_ERROR}') "
    "RETURNING *"
)

# The claim, as one statement. The inner SELECT picks the oldest waiting row and
# locks it; the outer UPDATE marks it running and hands it back. `RETURNING *`
# means the worker never has to re-read, and never has to wonder whether what it
# read is still what it claimed.
#
# `attempts + 1` on the claim rather than on the failure is deliberate: a process
# killed mid-item never reaches a failure handler, and the count has to include
# the attempts that died silently or `release_stale` would hand a poisoned
# photograph round for ever with the counter still reading zero.
_CLAIM_SQL = (
    f"UPDATE {TABLE} SET state = '{STATE_RUNNING}', started_at = %s, "
    "attempts = attempts + 1 "
    f"WHERE image_id = (SELECT image_id FROM {TABLE} "
    f"WHERE state = '{STATE_WAITING}' {_ORDER_WAITING} "
    "LIMIT 1 FOR UPDATE SKIP LOCKED) "
    "RETURNING *"
)


def _text(value: Any, limit: Optional[int] = None) -> str:
    """A column's text as one whitespace-normalised string, never None.

    The strip matters more here than it looks. `intake_id` is CHAR(64) and
    PostgreSQL blank-pads CHAR on read, so a row with no intake check behind it
    comes back as sixty-four spaces rather than as ''. Untrimmed,
    `if row["intake_id"]:` is True for every such row, and the worker files a
    head office review naming an intake check that is sixty-four spaces -- a
    string no join in this schema will ever match back to anything.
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
    the whole reason `want_scene` is SMALLINT NULL rather than a boolean with a
    default. An empty string is treated as "did not say" for the same reason an
    unanswered enum is '' elsewhere in this schema: the two spellings of silence
    reach this function from different callers and neither means False.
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
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_timestamp(value: Any) -> Optional[str]:
    """Local time as '%Y-%m-%d %H:%M:%S', which is what every table here holds.

    Copied from `intake_challenge._as_timestamp` and not from
    `intake_record._as_timestamp`, which reaches the same rendering through
    `.isoformat(sep=" ")`. The two are not byte-identical on every input and the
    house rule is to follow the module beside you; this table's nearest
    neighbour is the challenge that feeds it.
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
    would sort five and a half hours behind the rest of them -- and the sort is
    the queue's fairness. `started_at` and `queued_at` are compared against each
    other and against the cutoff `release_stale` computes, so all three have to
    come from the same clock.
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _as_state(value: Any, default: str = STATE_WAITING) -> str:
    """One of the four words, or the default.

    An unrecognised state is corrected rather than stored, because `state` is
    what every query in this module selects on: a row holding 'Waiting' or
    'queued' would be invisible to the drain, to `depth()` and to `counts()`'s
    four buckets at once, and nothing anywhere would report it as missing.
    `counts()` carries a `total` for exactly the residual case this guard is
    meant to make impossible.
    """
    text = _text(value).lower()
    return text if text in STATES else default


def _meta_to_json(value: Any) -> str:
    """The ingest metadata as JSON text for storage.

    Accepts a dict, a JSON string, or None, and always returns valid JSON --
    '{}' for empty or unusable, never a bare Python repr. A repr would be the
    silently worst outcome: it stores, it reads back, and `json.loads` refuses it
    months later when the row is drained, by which time nobody remembers what
    wrote it. Modelled on `floor_stage_record._floor_stages_to_json`, which took
    the same decision about a list.
    """
    if value is None:
        return "{}"
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "{}"
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            logger.warning("Ignoring unparseable ingest metadata for the queue")
            return "{}"
        if isinstance(parsed, dict):
            return json.dumps(parsed, separators=(",", ":"), default=str)
        return "{}"
    if isinstance(value, dict):
        try:
            # `default=str` because this metadata carries dates and Decimals off
            # the visit database, and a row that refuses to serialise is a
            # photograph that never gets a fraud check. A date rendered as its
            # string is what the columns elsewhere in this schema hold anyway --
            # and `visit_date` is read back out of here as a string by the
            # worker, which hands it straight to `candidates.gather`.
            return json.dumps(value, separators=(",", ":"), default=str)
        except (TypeError, ValueError) as exc:
            logger.warning("Could not store the ingest metadata as JSON: %s", exc)
            return "{}"
    return "{}"


def _meta_from_json(value: Any) -> Dict[str, Any]:
    """The metadata back as a dict. Always a dict, never None and never raising.

    An unparseable column is logged and becomes {}. Raising would be worse than
    losing it: the caller is a worker draining a queue or a screen listing it,
    and one malformed row from a hand-written INSERT would stop either of them
    dead on every subsequent row as well.
    """
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    text = str(value).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("Unreadable %s.meta, treating it as empty: %s", TABLE, exc)
        return {}
    if isinstance(parsed, dict):
        return parsed
    logger.warning("%s.meta held %s rather than an object", TABLE, type(parsed).__name__)
    return {}


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """One record as the values that go into `image_ingest_queue`.

    `queued_at` defaults to now rather than being left NULL, which is what makes
    `_ORDER_WAITING`'s NULL guard a formality instead of a load-bearing branch.
    `state` defaults to waiting because the only thing that ever inserts a row is
    an enqueue; `claim_next` and `finish` move a row's state with their own
    statements and never through here.

    **`mime_type` and `want_scene` are written blank whatever the caller passed,
    and that is the one surprising line in this function.** Both are vestigial --
    the module docstring argues it at length -- and the choice here was between
    quietly honouring a value nothing will ever read and refusing to record one.
    Refusing is the honest half: a queue row carrying `image/jpeg` invites the
    next reader to believe the drainer fetches a file, which it has not done
    since the probe moved in front of the gate, and a row carrying `want_scene=1`
    invites them to believe this row is what buys the questionnaire. Neither is
    true, and a column that lies is worse than a column that is empty.

    `normalise` still reads both back, because rows written before the reorder do
    carry values, and a screen listing the queue has to render those rows without
    raising. The columns go in a later migration, not here: the DDL above is
    compared against `scripts/postgres_init.sql` as an exact string.
    """
    return {
        "image_id": _text(record.get("image_id"), 128),
        "intake_id": _text(record.get("intake_id"), 64),
        "source_url": _text(record.get("source_url"), MAX_URL_LENGTH),
        "mime_type": "",
        "queued_at": _as_timestamp(record.get("queued_at")) or _now(),
        "released_by": _text(record.get("released_by"), MAX_RELEASED_BY_LENGTH),
        "state": _as_state(record.get("state")),
        # A count, so never negative and never NULL -- the column is NOT NULL.
        "attempts": max(0, _as_int(record.get("attempts")) or 0),
        "want_scene": None,
        "meta": _meta_to_json(record.get("meta")),
        "started_at": _as_timestamp(record.get("started_at")),
        "finished_at": _as_timestamp(record.get("finished_at")),
        "message": _text(record.get("message"), MAX_MESSAGE_LENGTH),
    }


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row as the shape an API response and a worker both want.

    Three conversions, all of them the sort of thing that is wrong by default:

      * `intake_id` is trimmed, because CHAR(64) blank-pads and an unpadded ''
        is the only value a caller can usefully test.
      * `state` is one of the four words and `attempts` is a real int, so a
        screen can compare them without coercing first.
      * `meta` comes back a dict rather than the JSON text it is stored as. The
        worker reads the dealer number and the visit date straight out of it to
        pick this photograph's candidates, and a string would answer `.get` with
        a TypeError rather than with a dealer.

    `want_scene` still comes back three-state -- True, False or None -- for rows
    written before the reorder, when the difference between the three was two
    thirds of the bill. Nothing writes it any more and nothing reads it; see the
    module docstring.
    """
    want_scene = row.get("want_scene")
    return {
        "image_id": _text(row.get("image_id")),
        "intake_id": _text(row.get("intake_id"), 64),
        "source_url": _text(row.get("source_url"), MAX_URL_LENGTH),
        "mime_type": _text(row.get("mime_type"), 128),
        "queued_at": _as_timestamp(row.get("queued_at")),
        "released_by": _text(row.get("released_by"), MAX_RELEASED_BY_LENGTH),
        "state": _as_state(row.get("state")),
        "attempts": max(0, _as_int(row.get("attempts")) or 0),
        "want_scene": None if want_scene is None else bool(_as_smallint(want_scene)),
        "meta": _meta_from_json(row.get("meta")),
        "started_at": _as_timestamp(row.get("started_at")),
        "finished_at": _as_timestamp(row.get("finished_at")),
        # '' rather than None: the column is NOT NULL and a screen that renders
        # a message only when there is one reads the empty string perfectly well.
        "message": _text(row.get("message"), MAX_MESSAGE_LENGTH),
    }


class IngestQueueStore:
    """The `image_ingest_queue` table, keyed by `image_id`.

    Every method here is a single statement against the database wherever a
    single statement can do the job, because the two callers -- the route that
    enqueues and the one worker that drains -- can and do run at the same moment.
    The two places that need a second statement (`enqueue` reading back a row it
    deliberately did not touch, `clear` counting before it deletes) are both
    cases where the second statement is a read and losing the race changes
    nothing but the number reported.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        # No `_ensure_columns` here, and that is not an omission. This table is
        # new in this change, so no deployment has an older shape of it to
        # migrate -- `ensure_table` creating it with every column is the whole
        # story. `intake_challenge` needs the migration because its table
        # already exists in the live database and gained two columns; if this
        # one ever gains a fourteenth, copy the pattern from there rather than
        # from `intake_record`, and mind the ordering trap recorded in it.
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- writing ------------------------------------------------------------

    def enqueue(self, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Put one photograph in the line, or leave it where it already is.

        This is the "check it once" guarantee at the queue's level. What comes
        back is what the table now holds for this `image_id`, whether this call
        changed it or not, so the route can answer `status='queued'` off a row it
        knows is real rather than off the assumption that its INSERT landed.

        **It is NOT a gate, and after the reorder that distinction has teeth.**
        `EmbeddingService._already_held` used to be the "this photograph is past
        the door" test, on the reasoning that only accepted photographs were ever
        embedded. That reasoning died with the reorder -- a refused photograph now
        has a vector too -- and nothing in this module has ever asked whether a
        photograph was accepted. A caller that enqueues one the door refused gets
        a queue row and, in time, a fraud check on a photograph nobody admitted.
        The pipeline state is what decides admission now; see
        `app/core/pipeline_record.py` and the state `held`.

        The five outcomes, all decided by the database inside one statement:

          * no row        -> inserted, `waiting`, `queued_at` now.
          * `waiting`     -> link, `intake_id`, `released_by` and metadata
                             refreshed where the caller supplied them;
                             `queued_at` untouched, so it keeps its place.
          * `running`     -> untouched, and the existing row read back. A worker
                             is holding it.
          * `done`        -> untouched, and the existing row read back. Gate 3
                             has already run on it, and running it again would
                             buy a second verdict about one photograph at up to
                             $0.0045 -- and file a second set of pair rows for a
                             screen to disagree with itself over.
          * `error`       -> `waiting` again, `attempts` kept, `queued_at` moved
                             to now (a retry joins the back of the line) and
                             `message` cleared.

        Returns None only when there is genuinely nothing to report -- a record
        with no `image_id` raises instead, because a queue row keyed on nothing
        is not a row a later reader could ever match to a photograph.
        """
        row = to_row(record)
        if not row["image_id"]:
            raise ValueError("A queue row needs an image_id")
        # `.select` and not `.execute`: `RecordDatabase.execute` returns a
        # rowcount and throws the rows away, and this statement's `RETURNING *`
        # is the whole point -- it is how the caller learns what the database
        # decided without a second read that could see a different row.
        written = self.db.select(_INSERT_SQL, [row[column] for column in QUEUE_COLUMNS])
        if written:
            return normalise(written[0])
        # The DO UPDATE's WHERE declined: the row is `running` or `done`. Read it
        # back so the caller learns which, rather than being told nothing
        # happened and guessing why. A snapshot, and honestly so -- a `running`
        # row may finish between the two statements, and the caller's answer is
        # then a moment stale. It is not wrong in a way that matters: both
        # readings mean "this photograph is in hand, do not queue it again".
        existing = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE image_id = %s", (row["image_id"],)
        )
        return normalise(existing) if existing is not None else None

    def claim_next(self) -> Optional[Dict[str, Any]]:
        """The oldest waiting row, atomically marked `running`. None if none waits.

        One statement: the inner SELECT locks the row it picks and the outer
        UPDATE claims it, so nothing can be handed out twice even when a manual
        drain script is running beside the worker. `RETURNING *` hands back the
        row as claimed, which is the only version of it the worker should trust
        -- and it is read with `.select`, because `.execute` would give back a
        rowcount and lose the row.

        `attempts` goes up here, on the claim, and not later on the failure --
        see the note on `_CLAIM_SQL`. A process killed mid-item never reaches a
        failure handler, so counting at the failure would leave a poisonous
        photograph circulating with `attempts` still reading zero.
        """
        claimed = self.db.select(_CLAIM_SQL, (_now(),))
        return normalise(claimed[0]) if claimed else None

    def finish(self, image_id: str, state: str, message: str = "") -> bool:
        """Close a claimed row out as `done` or `error`, stamping `finished_at`.

        Not constrained to a row that is currently `running`, and the reason is
        worth writing down because the obvious constraint does not buy what it
        looks like it buys. If a worker is killed mid-item, `release_stale` hands
        its row back, a later claim marks it `running` again, and the original
        process -- if it somehow survives to report -- would find the constraint
        satisfied and overwrite a live claim anyway. The constraint would block
        only the harmless version of the race and not the harmful one, so the row
        is simply written and `attempts` is left as the record that it was
        claimed more than once.

        Returns False for an unknown `image_id` or a state that is not one of
        the two endings, so a caller can tell "nothing to close" from "closed".
        """
        key = _text(image_id, 128)
        final = _text(state).lower()
        if not key:
            return False
        if final not in _FINAL_STATES:
            logger.warning(
                "Refusing to finish %s as %r; a queue row ends done or error", key, state
            )
            return False
        return bool(
            self.db.execute(
                f"UPDATE {TABLE} SET state = %s, finished_at = %s, message = %s "
                "WHERE image_id = %s",
                (final, _now(), _text(message, MAX_MESSAGE_LENGTH), key),
            )
        )

    def requeue(self, image_id: str) -> bool:
        """A finished row back into the line, at the back of it.

        For the two cases a person asks for by hand: a photograph whose fraud
        check errored -- an unreachable judge, a candidate scan that fell over --
        and is worth another go, and one marked `done` that is worth checking
        again because the corpus has since learned the neighbour it should have
        been set against. A `waiting` row is already in the line and a `running`
        one is being worked on, so both are declined rather than reset under
        whoever holds them.

        The second case is the one to think twice about. Re-checking is not free
        and it is not idempotent on the screens: it files a fresh set of rows in
        `image_comparisons` beside the old ones, so a reviewer looking at the
        photograph sees two verdicts and has to know which is the later. That is
        the right trade for a photograph whose dossier has genuinely changed and
        the wrong one for a button somebody presses because a screen looked
        empty.

        The back of the line, not the front: `queued_at` moves to now. A retry
        that jumped the queue would starve the photographs that arrived while it
        was failing, and those have a caller waiting on them who has not yet been
        given a wrong answer. `attempts` is kept, so the count of tries survives
        the retry and a drain can give up on a photograph that will never work.
        """
        key = _text(image_id, 128)
        if not key:
            return False
        return bool(
            self.db.execute(
                f"UPDATE {TABLE} SET state = '{STATE_WAITING}', queued_at = %s, "
                "started_at = NULL, finished_at = NULL, message = '' "
                f"WHERE image_id = %s AND state IN ('{STATE_DONE}', '{STATE_ERROR}')",
                (_now(), key),
            )
        )

    def release_stale(self, older_than_s: int = 900) -> int:
        """Rows stuck `running` longer than that, handed back to `waiting`.

        The worker is started and stopped with the auto watcher, and a process
        killed between `claim_next` and `finish` -- a deployment, a
        `docker compose down`, an operator's Ctrl-C -- leaves its row `running`
        with nobody holding it. Nothing else would ever move that row:
        `claim_next` only looks at `waiting`, `enqueue` deliberately refuses to
        touch `running`, and so the photograph would sit there for ever while the
        caller who submitted it was told it was queued. This is the only path
        that unwedges it, and it belongs on the worker's start-up.

        **`queued_at` is deliberately not moved.** Unlike a retry after an error,
        a row released here did nothing wrong -- it was picked up and the machine
        went away underneath it -- so it keeps the place in the line it earned
        when it arrived and is drained before the work that queued up behind it.
        The trace that it was ever abandoned is `attempts`, which `claim_next`
        already incremented; `message` is left alone so that a `waiting` row
        still means "nothing to say yet" to every screen that reads it.

        A `running` row with a NULL `started_at` is released too. That should be
        impossible -- the claim writes the timestamp in the same statement as the
        state -- but the alternative to handling it is a row no query in this
        module can ever see again, and the whole point of this method is that
        such a row must not exist.

        The cutoff is computed from this process's clock, in the same local
        rendering the column holds. If the application and the database sit on
        machines whose clocks disagree, this method's idea of fifteen minutes is
        off by the difference; measure that before trusting a tight window.
        """
        seconds = max(1, int(older_than_s or 0))
        cutoff = datetime.fromtimestamp(datetime.now().timestamp() - seconds)
        released = self.db.execute(
            f"UPDATE {TABLE} SET state = '{STATE_WAITING}', started_at = NULL "
            f"WHERE state = '{STATE_RUNNING}' "
            "AND (started_at IS NULL OR started_at < %s)",
            (cutoff.strftime("%Y-%m-%d %H:%M:%S"),),
        )
        if released:
            logger.warning(
                "Released %s queue row(s) abandoned mid-check for more than %ss",
                released,
                seconds,
            )
        return int(released)

    def delete(self, image_id: str) -> bool:
        """Withdraw a row that has not started. Only a `waiting` one.

        A `running` row is not withdrawable because the worker holding it would
        then finish into nothing, and a `done` one because deleting it is not
        undoing it -- the verdict is in `image_comparisons` either way, and a
        table that forgot the row would put the same photograph in front of the
        judge again on its next arrival and pay for it a second time. Removing
        one of those is `clear()`'s business or an operator's, with the
        consequences understood.
        """
        key = _text(image_id, 128)
        if not key:
            return False
        return bool(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE image_id = %s AND state = '{STATE_WAITING}'",
                (key,),
            )
        )

    def clear(self) -> int:
        """Empty the whole queue, whatever state anything is in. Tests and resets.

        Counted first so the caller learns how much was thrown away. The count
        and the delete are two statements and a row arriving between them is
        deleted without being counted; the number is a report and not a
        guarantee, which is the same bargain `ComparisonRecordStore.clear` makes.
        """
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        key = _text(image_id, 128)
        if not key:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s", (key,))
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many photographs at once -- one query, not one per row.

        What a log screen needs: a page of ingested images, each carrying
        whatever the queue currently says about it, without a round trip per row.
        Keyed by `image_id` on the way out so the caller can join it back to the
        page it already has. An id with no queue row is simply absent, which is
        the honest answer -- there is no row, rather than a row saying nothing.
        """
        wanted = [key for key in {_text(one, 128) for one in image_ids} if key]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders})", wanted
        )
        return {_text(row.get("image_id")): normalise(row) for row in rows}

    def all(
        self,
        limit: int = 50,
        offset: int = 0,
        state: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """A page of the queue.

        **The order depends on what was asked for, and deliberately.** Asked for
        `waiting`, this returns the drain order -- oldest first, exactly what
        `claim_next` will take and in the sequence it will take them, so a screen
        showing the line shows the line rather than a differently sorted list of
        the same rows. Asked for anything else, or for everything, it returns
        newest first: `running`, `done` and `error` are a log, and the row a
        person is looking for in a log is the one that just happened. The two
        orders are the same disagreement `comparison_record` settled the same way
        -- an append log is read forward, a worklist from the top.

        The filter is applied in the database and not by the caller, for the
        reason `ComparisonRecordStore.all` records: a page of fifty rows with
        three waiting ones in it is not a page of three waiting rows, and paging
        over the difference silently skips work.
        """
        wanted = _text(state).lower()
        clause = ""
        params: List[Any] = []
        if wanted:
            if wanted not in STATES:
                # A state that cannot exist narrows to nothing, rather than
                # being ignored and quietly returning the whole table as though
                # the filter had been honoured.
                return []
            clause = "WHERE state = %s"
            params.append(wanted)
        order = _ORDER_WAITING if wanted == STATE_WAITING else _ORDER_RECENT
        sql = f"SELECT * FROM {TABLE} {clause} {order}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [max(0, int(limit)), max(0, int(offset))]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(max(0, int(offset)))
        return [normalise(row) for row in self.db.select(sql, params)]

    def depth(self) -> int:
        """How many photographs are waiting. The one number a health check wants.

        Not "how many rows": `done` rows accumulate for ever and a queue reported
        by its row count would look permanently backed up. A depth that climbs
        and does not fall is the shape of a worker that has died, which is the
        thing this number exists to make visible.
        """
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} WHERE state = '{STATE_WAITING}'", (), 0
            )
        )

    def oldest(self) -> Optional[str]:
        """When the longest-waiting photograph was queued, or None if none is.

        The other half of `depth()`, and the more useful half. A depth of two
        hundred is fine if the oldest of them arrived ninety seconds ago and is a
        broken service if it arrived on Tuesday. Read with `select_one` rather
        than `scalar` on purpose: `scalar` returns its default for a NULL, so it
        could not tell a queue with no waiting rows from one whose oldest row has
        no timestamp, and those are different faults.
        """
        row = self.db.select_one(
            f"SELECT queued_at FROM {TABLE} WHERE state = '{STATE_WAITING}' "
            f"{_ORDER_WAITING} LIMIT 1"
        )
        if row is None:
            return None
        return _as_timestamp(row.get("queued_at"))

    def counts(self) -> Dict[str, int]:
        """The four buckets, plus the total, in one query.

        One statement with `COUNT(*) FILTER` rather than four `SELECT COUNT(*)`s,
        because this is a header and it is asked for on every page load -- the
        same argument `ComparisonRecordStore.verdict_mix` makes for grouping in
        the database instead of tallying in Python.

        `total` is not the sum of the other four and is carried for that reason.
        `_as_state` corrects an unrecognised state on the way in, so a row
        holding something else should be impossible -- but a hand-written INSERT
        or an older build could leave one, and a set of buckets that quietly did
        not add up to the table would be the only sign of it.
        """
        row = self.db.select_one(
            "SELECT COUNT(*) AS total, "
            + ", ".join(
                f"COUNT(*) FILTER (WHERE state = '{state}') AS {state}"
                for state in STATES
            )
            + f" FROM {TABLE}"
        ) or {}
        counted = {state: max(0, _as_int(row.get(state)) or 0) for state in STATES}
        counted["total"] = max(0, _as_int(row.get("total")) or 0)
        return counted

    def count(self, state: Optional[str] = None) -> int:
        """Rows in the table, or rows in one state. The shape every store here has."""
        wanted = _text(state).lower()
        if not wanted:
            return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        if wanted not in STATES:
            return 0
        return int(
            self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE state = %s", (wanted,), 0)
        )


_ingest_queue: Optional[IngestQueueStore] = None


def get_ingest_queue_store() -> IngestQueueStore:
    global _ingest_queue
    if _ingest_queue is None:
        _ingest_queue = IngestQueueStore()
    return _ingest_queue


def reset_ingest_queue_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _ingest_queue
    _ingest_queue = None

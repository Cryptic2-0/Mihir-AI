"""The old waiting line, `image_ingest_queue`, kept readable and no longer written.

A row here once meant "this photograph is described, the door accepted it, and
gate 3 has not compared it against anything yet". One background drainer worked
the table in `queued_at` order, judging each photograph. The step queues
(`pipeline_jobs`, see `app/core/job_store.py`) replaced that drainer, and
`scripts/migrate_step_queues.py` moved the waiting rows across as verdict jobs.

**Why the table and this module stay.** The rows are history a screen still
reads: `GET /intake` shows what the queue last said about a photograph, and
`scripts/backfill_pipeline.py` reads the states to rebuild the pipeline cursor.
So this keeps the read side -- the store's lookups, `normalise`, the state words
and the DDL -- and nothing that writes a row. Nothing live enqueues, claims or
finishes any more.

**The table name and the vestigial columns.** The table is still called
`image_ingest_queue` although it never deferred the embed after the pipeline was
reordered, and `want_scene` and `mime_type` are still columns although nothing
wrote them after that. The DDL below is compared against
`scripts/postgres_init.sql` as an exact whitespace-normalised string by
tests/test_record_db.py, so dropping a column or renaming the table is a
migration, not an edit here. Rows written before the reorder do carry values in
both, so `normalise` still reads them back.

**`done` meant the check RAN, not that the photograph is innocent.** A photograph
the judge called fraudulent finished `done` as surely as a clean one; where it
went next is `image_pipeline.state`, and what had to be decided about it is a row
in `image_reviews`. `error` was a check that could not be made at all.

**Timestamps are local strings at one-second resolution**, as everywhere else
here, and that resolution is why the ordering carries `image_id` as a tiebreaker.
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
]

TABLE = "image_ingest_queue"

# The four words `state` holds. Constants rather than literals, because the
# queries below select on them and a typo inside an f-string inside a WHERE
# clause is a query that silently matches nothing rather than an error.
STATE_WAITING = "waiting"
STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_ERROR = "error"

# In the order a row passed through them, which is also the order `counts()`
# reports and the order a screen should read.
STATES = (STATE_WAITING, STATE_RUNNING, STATE_DONE, STATE_ERROR)

# How long a read-back field may be. 2048 is what `url_record` caps a link at;
# 1000 is what the other record modules keep a failure sentence to.
MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

# Who sent the photograph down the line: 'ingest' for the ordinary front door,
# 'challenge' for one a field executive argued back into the queue, 'watcher' or
# a script name for a fill-in. A label, not a sentence.
MAX_RELEASED_BY_LENGTH = 64

QUEUE_COLUMNS = [
    "image_id",
    # The check that admitted or released this photograph. CHAR(64) to match
    # `image_intake.intake_id`, so the join back is a primary-key lookup -- and
    # blank-padded on read, which is why `normalise` trims it.
    "intake_id",
    # The link the photograph arrived under: what `image_urls`,
    # `image_comparisons` and `dealerhistory` are keyed by. Legitimately blank
    # for an upload, which arrived up a request and has no link at all.
    "source_url",
    # VESTIGIAL. Nothing past the door read bytes after the reorder. Kept because
    # the DDL is compared against scripts/postgres_init.sql.
    "mime_type",
    # The place in the line, and the only thing the drain order read.
    "queued_at",
    "released_by",
    "state",
    "attempts",
    # VESTIGIAL, like `mime_type`: the probe moved one gate earlier.
    "want_scene",
    # The provenance as JSON text -- dh_id, dealer_id, post_user, visit_date.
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

# The drain order: oldest first. `queued_at IS NULL` first is the house guard, so
# a row whose timestamp is missing sorts deterministically rather than wherever
# the planner puts it. `image_id ASC` is the tiebreaker, because timestamps here
# have one-second resolution and a bulk submission put dozens of rows in the
# same second.
_ORDER_WAITING = "ORDER BY queued_at IS NULL, queued_at ASC, image_id ASC"

# Newest first, for every view that is not the drain order. See `all()`.
_ORDER_RECENT = "ORDER BY queued_at IS NULL, queued_at DESC, image_id ASC"


def _text(value: Any, limit: Optional[int] = None) -> str:
    """A column's text as one whitespace-normalised string, never None.

    The strip matters more here than it looks. `intake_id` is CHAR(64) and
    PostgreSQL blank-pads CHAR on read, so a row with no intake check behind it
    comes back as sixty-four spaces rather than as ''. Untrimmed,
    `if row["intake_id"]:` is True for every such row.
    """
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    """A three-state flag as 1, 0 or None.

    None where the row did not say, which is a different fact from 0 and is the
    whole reason `want_scene` is SMALLINT NULL rather than a boolean with a
    default. An empty string is treated as "did not say" too.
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
    """Local time as '%Y-%m-%d %H:%M:%S', which is what every table here holds."""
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


def _as_state(value: Any, default: str = STATE_WAITING) -> str:
    """One of the four words, or the default.

    An unrecognised state is corrected on the way out, so a screen comparing
    against the four constants never meets a fifth spelling.
    """
    text = _text(value).lower()
    return text if text in STATES else default


def _meta_from_json(value: Any) -> Dict[str, Any]:
    """The metadata back as a dict. Always a dict, never None and never raising.

    An unparseable column is logged and becomes {}. Raising would be worse than
    losing it: the caller is a screen listing rows, and one malformed row from a
    hand-written INSERT would stop it dead on every row after it.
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


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row as the shape an API response and a script both want.

    Three conversions, all of them the sort of thing that is wrong by default:

      * `intake_id` is trimmed, because CHAR(64) blank-pads and an unpadded ''
        is the only value a caller can usefully test.
      * `state` is one of the four words and `attempts` is a real int, so a
        screen can compare them without coercing first.
      * `meta` comes back a dict rather than the JSON text it is stored as.
        `scripts/migrate_step_queues.py` reads the dealer number and the visit
        date straight out of it.

    `want_scene` comes back three-state -- True, False or None -- for rows written
    before the reorder. Nothing reads it; see the module docstring.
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
    """The `image_ingest_queue` table, keyed by `image_id`. Read only."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        # Created if missing, so a read on a fresh database answers "no rows"
        # rather than raising on a table that was never made.
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        key = _text(image_id, 128)
        if not key:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s", (key,))
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many photographs at once -- one query, not one per row.

        What a log screen needs: a page of images, each carrying whatever the
        queue says about it, without a round trip per row. Keyed by `image_id` so
        the caller can join it back to the page it already has. An id with no
        queue row is simply absent, which is the honest answer.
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

        Asked for `waiting`, this returns the drain order, oldest first; asked for
        anything else, or for everything, newest first -- `running`, `done` and
        `error` are a log, and the row a person looks for in a log is the latest.
        The filter is applied in the database, because paging over a filter
        applied afterwards silently skips rows.
        """
        wanted = _text(state).lower()
        clause = ""
        params: List[Any] = []
        if wanted:
            if wanted not in STATES:
                # A state that cannot exist narrows to nothing, rather than being
                # ignored and returning the whole table as though it were honoured.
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
        """How many photographs are still `waiting`."""
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} WHERE state = '{STATE_WAITING}'", (), 0
            )
        )

    def oldest(self) -> Optional[str]:
        """When the longest-waiting photograph was queued, or None if none is.

        Read with `select_one` rather than `scalar`: `scalar` returns its default
        for a NULL, so it could not tell a queue with no waiting rows from one
        whose oldest row has no timestamp.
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

        `total` is not the sum of the other four and is carried for that reason:
        a hand-written INSERT or an older build could leave a row in some other
        state, and buckets that quietly did not add up would be the only sign.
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

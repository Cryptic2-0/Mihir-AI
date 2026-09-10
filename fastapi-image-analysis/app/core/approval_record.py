"""A person's own tick or cross on a saved verdict -- kept apart from it.

`image_comparisons` holds what the *pipeline* concluded: the model's verdict,
the fraud call, the four flags. This table holds a different fact -- whether a
reviewer looked at that row and approved or disapproved the image -- and it is
a table of its own rather than three more columns on that one, because the two
answers come from different places and must never be confused. A verdict is
recomputed every time the pair is re-compared; an approval is a person's own
decision and a re-judged pair must not silently erase it.

**Keyed on `comparison_id`**, the same stable hash `app/core/comparison_record
.comparison_id` computes -- one photograph pair, one row here too, so the join
back is a primary-key lookup and not a second key to keep in step.

`approved` is nullable and three-state, for the reason every flag column in
this service is: NULL means nobody has decided, which is not the same as
`False`. A row is written only when somebody presses the tick or the cross;
"undecided" is the absence of a row, not a value in one.
"""
import logging
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "APPROVAL_COLUMNS",
    "CREATE_TABLE_SQL",
    "ApprovalRecordStore",
    "TABLE",
    "get_approval_record_store",
    "reset_approval_record_store",
]

TABLE = "image_approvals"

APPROVAL_COLUMNS = ["comparison_id", "approved", "reviewer", "decided_at"]

# Kept in step with `scripts/postgres_init.sql` by hand, the same rule every
# other table in this file follows -- that file is the authority and this copy
# is the safety net, applied through `RecordDatabase.ensure_table`.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  comparison_id  CHAR(64)      NOT NULL,
  approved       SMALLINT      NULL,
  reviewer       VARCHAR(64)   NOT NULL DEFAULT '',
  decided_at     TIMESTAMP     NULL,
  PRIMARY KEY (comparison_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_approved ON {TABLE} (approved);"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(APPROVAL_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(APPROVAL_COLUMNS))}) "
    f"ON CONFLICT (comparison_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in APPROVAL_COLUMNS[1:])
)


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    """A tick, a cross, or nobody having pressed either. See the module docstring."""
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    text = str(value).strip().lower()
    if not text:
        return None
    return 1 if text in ("1", "true", "yes", "t") else 0


def _as_timestamp(value: Any) -> Optional[str]:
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


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "comparison_id": _text(record.get("comparison_id"), 64),
        "approved": _as_smallint(record.get("approved")),
        "reviewer": _text(record.get("reviewer"), 64),
        # Local time, like `Comparison.compared_at` -- one clock for every
        # timestamp this service writes, so the two can be read side by side.
        "decided_at": _as_timestamp(record.get("decided_at")) or _as_timestamp(datetime.now()),
    }


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    approved = row.get("approved")
    return {
        "comparison_id": row.get("comparison_id") or "",
        "approved": None if approved is None else bool(_as_smallint(approved)),
        "reviewer": row.get("reviewer") or None,
        "decided_at": _as_timestamp(row.get("decided_at")),
    }


class ApprovalRecordStore:
    """The `image_approvals` table, keyed by `comparison_id`."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- writing --------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Record one tick or cross. Replaces an earlier decision on the same pair."""
        row = to_row(record)
        if not row["comparison_id"]:
            raise ValueError("An approval needs a comparison_id")
        self.db.execute(_INSERT_SQL, [row[column] for column in APPROVAL_COLUMNS])
        return normalise(row)

    def delete(self, comparison_id: str) -> bool:
        """Take the decision off, back to undecided. Not the same as approving neither."""
        if not comparison_id:
            return False
        return bool(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE comparison_id = %s", (comparison_id,)
            )
        )

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ----------------------------------------------------------

    def get(self, comparison_id: str) -> Optional[Dict[str, Any]]:
        if not comparison_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE comparison_id = %s", (comparison_id,)
        )
        return normalise(row) if row is not None else None

    def for_ids(self, comparison_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many pairs at once -- one query, not one per row.

        What `GET /compare` needs: a page of verdicts, each carrying whatever
        approval was recorded against it, without a round trip per row.
        """
        wanted = [comparison_id for comparison_id in {*comparison_ids} if comparison_id]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE comparison_id IN ({placeholders})", wanted
        )
        return {row["comparison_id"]: normalise(row) for row in rows}

    def count(self, approved: Optional[bool] = None) -> int:
        if approved is None:
            return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} WHERE approved = %s",
                (1 if approved else 0,),
                0,
            )
        )


_approval_records: Optional[ApprovalRecordStore] = None


def get_approval_record_store() -> ApprovalRecordStore:
    global _approval_records
    if _approval_records is None:
        _approval_records = ApprovalRecordStore()
    return _approval_records


def reset_approval_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _approval_records
    _approval_records = None

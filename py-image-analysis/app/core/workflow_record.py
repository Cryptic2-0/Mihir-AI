"""One row per photograph, holding what each of the four stages made of it.

**This table exists because the join was being done in the browser, and it kept
joining the wrong things together.** The Workflow screen asked four questions of
four different tables -- the arrival, the intake check, the verdict, the stage
reading -- and stitched the answers into one picture. Every stitch was a chance
to pick a row belonging to a different photograph, and it took them: a step
scoped by a link found nothing when the photograph had been filed twice under two
links; a filter the running server did not have was silently ignored and returned
the newest row in the whole table; an anchor that meant "the newest upload"
disagreed with the row somebody had actually opened. Four plausible rows from four
uploads render exactly like one coherent run, which is what makes the failure
worth designing out rather than fixing again.

So the join happens ONCE, here, server-side, keyed by `image_id` -- the only
identity every stage shares. A caller asks for one photograph and gets the four
answers that are certainly about it.

**It is derived, and it is never the source of truth.** Every column is copied
from `image_intake`, `image_comparisons`, `floor_readings` or the run tables, and
`build_for` can reproduce any row from them at any time. Nothing writes here that
is not written somewhere else first, so the table can be dropped and rebuilt
without losing a fact. That is the trade: a cache that can be wrong is acceptable
only while it is cheap to rebuild, and this one is -- no model call, no spend,
four indexed reads.

**`reached` is the number the screen animates**: the FURTHEST stage that produced
something -- 1 the photograph arrived, 2 the front door checked it, 3 a verdict
was reached, 4 a stage was read. Not the first gap, because a missing stage is
usually a recording gap rather than a stop: an intake check is written at ingest,
and a photograph the corpus already holds is not ingested again. `stages_present`
says which of the four actually have a row.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "COLUMNS",
    "CREATE_TABLE_SQL",
    "TABLE",
    "WorkflowStore",
    "get_workflow_store",
    "normalise",
    "reset_workflow_store",
    "to_row",
]

TABLE = "image_workflow"

# `image_id` is the key, and the choice is the point of the table: it is the one
# identity every stage shares. A link is not -- the same photograph filed twice
# has two of them, and the intake check is recorded against the first.
COLUMNS: List[str] = [
    "image_id",
    "subject",
    "built_at",
    # --- what it is -----------------------------------------------------------
    "source_url",
    "dealer_id",
    "visit_date",
    "dh_id",
    # --- 1. it arrived --------------------------------------------------------
    "filed_at",
    "filled_from",
    "forced",
    # --- 2. the front door ----------------------------------------------------
    "intake_id",
    "intake_verdict",
    "intake_reason",
    "intake_checked_at",
    # --- 3. the verdict -------------------------------------------------------
    "comparison_id",
    "verdict",
    "fraud",
    "flagged",
    "judged",
    "similarity",
    # --- 4. the stage ---------------------------------------------------------
    "headline_stage",
    "headline_floor",
    "headline_basis",
    "floors_estimated",
    "floors_observed",
    # --- the summary the screen animates --------------------------------------
    "reached",
    # Which of the four actually have a row, as "1011". `reached` is the furthest
    # of them; this says whether anything in between is merely unrecorded, which
    # is a different thing from the pipeline having stopped.
    "stages_present",
    "note",
]

TIMESTAMP_COLUMNS = ("built_at", "filed_at", "intake_checked_at")
DATE_COLUMNS = ("visit_date",)
BIGINT_COLUMNS = ("dh_id",)
SMALLINT_COLUMNS = ("headline_floor", "floors_estimated", "floors_observed", "reached")
# Three-state, stored as SMALLINT and read back as a real bool or None. NULL is
# "the stage never ran", which is not the same as false -- the distinction
# `beyond_estimate` lost once already, in floor_stage_record.
BOOL_COLUMNS = ("forced", "flagged", "judged")
FLOAT_COLUMNS = ("similarity",)
MAX_URL_LENGTH = 2048


def _column_type(column: str) -> str:
    """The SQL type one column takes. Generated, so the DDL cannot drift."""
    if column == "image_id":
        return "VARCHAR(128) NOT NULL"
    if column in TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in DATE_COLUMNS:
        return "DATE NULL"
    if column == "comparison_id":
        return "CHAR(64) NOT NULL DEFAULT ''"
    if column in ("dealer_id", "intake_id"):
        return "VARCHAR(64) NOT NULL DEFAULT ''"
    if column in BIGINT_COLUMNS:
        return "BIGINT NULL"
    if column in SMALLINT_COLUMNS or column in BOOL_COLUMNS:
        return "SMALLINT NULL"
    if column in FLOAT_COLUMNS:
        return "DECIMAL(9,6) NULL"
    if column == "source_url":
        return f"VARCHAR({MAX_URL_LENGTH}) NOT NULL DEFAULT ''"
    return "TEXT NOT NULL DEFAULT ''"


CREATE_TABLE_SQL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} (\n"
    + "".join(f"  {column} {_column_type(column)},\n" for column in COLUMNS)
    + "  PRIMARY KEY (image_id)\n"
    + ");\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_built_at ON {TABLE} (built_at);\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer_id ON {TABLE} (dealer_id);\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_reached ON {TABLE} (reached);"
)

_UPDATED = [c for c in COLUMNS if c != "image_id"]
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(COLUMNS))}) "
    f"ON CONFLICT (image_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _UPDATED)
)


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    body = " ".join(str(value).split())
    return body[:limit] if limit else body


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_bool_smallint(value: Any) -> Optional[int]:
    """1, 0 or NULL. NULL means the stage never ran, which is not false."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    word = str(value).strip().lower()
    if not word:
        return None
    if word in ("true", "1", "yes", "t"):
        return 1
    if word in ("false", "0", "no", "f"):
        return 0
    return None


def _as_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes", "t")


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    body = _text(value)
    return body.replace("T", " ")[:19] or None


def _as_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    body = _text(value)[:10]
    return body or None


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """One assembled workflow as the values that go into the table."""
    row: Dict[str, Any] = {}
    for column in COLUMNS:
        value = record.get(column)
        if column in TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in DATE_COLUMNS:
            row[column] = _as_date(value)
        elif column in BOOL_COLUMNS:
            row[column] = _as_bool_smallint(value)
        elif column in SMALLINT_COLUMNS or column in BIGINT_COLUMNS:
            row[column] = _as_int(value)
        elif column in FLOAT_COLUMNS:
            number = _as_float(value)
            row[column] = None if number is None else round(number, 6)
        elif column == "source_url":
            row[column] = _text(value, MAX_URL_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row in the shape the API hands out."""
    out: Dict[str, Any] = {column: row.get(column) for column in COLUMNS}
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    for column in DATE_COLUMNS:
        out[column] = _as_date(out.get(column))
    for column in SMALLINT_COLUMNS + BIGINT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    return out


class WorkflowStore:
    """Reads and writes `image_workflow`. Derived: see the module docstring."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            from app.core.record_db import get_record_db

            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._ensure_columns(self._db)
        return self._db

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add any column an older copy of the table is missing.

        `ensure_table` is `CREATE TABLE IF NOT EXISTS`, so it does nothing to a
        table that already exists -- and a column added to `COLUMNS` after the
        table was created makes every INSERT fail with "column does not exist".
        The same probe-and-ALTER `scene_record` uses, and for the same reason:
        this table is derived, so the alternative to healing it is dropping it.

        One pass per process, and a failure is logged rather than raised: the
        rows can still be rebuilt, and a warning beats taking the route down.
        """
        from app.core.record_db import RecordDatabaseError

        if getattr(db, "_workflow_columns_ensured", False):
            return
        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet; `ensure_table` is about to make it with every column.
            return
        for column in COLUMNS:
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} {_column_type(column)}")
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        db._workflow_columns_ensured = True

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        image_id = _text(record.get("image_id"))
        if not image_id:
            raise ValueError("A workflow row needs an image_id")
        row = to_row({**record, "image_id": image_id,
                      "built_at": record.get("built_at") or datetime.now()})
        self.db.execute(_INSERT_SQL, [row[column] for column in COLUMNS])
        return normalise(row)

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        if not image_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE image_id = %s", (str(image_id).strip(),)
        )
        return normalise(row) if row is not None else None

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        dealer_id: Optional[str] = None,
        reached: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if dealer_id:
            clauses.append("dealer_id = %s")
            params.append(str(dealer_id).strip())
        if reached is not None:
            clauses.append("reached = %s")
            params.append(int(reached))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM {TABLE} {where} ORDER BY built_at DESC NULLS LAST, image_id DESC"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        return [normalise(row) for row in self.db.select(sql, params)]

    def count(self, dealer_id: Optional[str] = None, reached: Optional[int] = None) -> int:
        clauses: List[str] = []
        params: List[Any] = []
        if dealer_id:
            clauses.append("dealer_id = %s")
            params.append(str(dealer_id).strip())
        if reached is not None:
            clauses.append("reached = %s")
            params.append(int(reached))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def delete(self, image_id: str) -> bool:
        if not image_id:
            return False
        return bool(
            self.db.execute(f"DELETE FROM {TABLE} WHERE image_id = %s", (str(image_id).strip(),))
        )

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed


_store: Optional[WorkflowStore] = None


def get_workflow_store() -> WorkflowStore:
    global _store
    if _store is None:
        _store = WorkflowStore()
    return _store


def reset_workflow_store() -> None:
    global _store
    _store = None

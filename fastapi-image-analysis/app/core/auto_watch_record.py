"""One row per upload the watcher picked up, and what it did about it.

The verdicts themselves are not here. Every pair the watcher judges is written
to `image_comparisons` through `app/core/comparison.save_comparison` -- the same
table, through the same function, that a reviewer pressing the button on Side by
side writes to. A separate table of watcher verdicts would be a second answer to
the same question, and the Verdict screen would show one of them.

What this table holds is the thing that has no other home: **what happened to one
upload**. The circle around it, how many photographs were in it, how many the
corpus was missing and what filling them in cost, how many pairs were judged, how
many came back flagged -- and, when nothing came back at all, why. A judgement
that was never made leaves no row in `image_comparisons` to look for, so without
this table an upload the watcher failed on is indistinguishable from one it never
saw.

**Keyed on `dh_id`.** `dealerhistory`'s own primary key, already unique and
already an integer, so there is nothing to hash: one visit row is one upload is
one row here. Re-processing the same upload replaces the row rather than adding a
second, which is the same rule `image_comparisons` follows on a re-compared pair
and is right for the same reason -- what is worth keeping is the current account
of an upload, not a stack of attempts.

**Ordered newest first**, because this is a worklist like the verdicts are: the
row anyone wants is the one that just arrived.

The DDL below is kept in step with `scripts/postgres_init.sql` by hand; that file
is the authority and this copy is the safety net, applied through
`RecordDatabase.ensure_table`.
"""
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "AUTO_RUN_COLUMNS",
    "CREATE_TABLE_SQL",
    "AutoRunRecordStore",
    "LIST_SEPARATOR",
    "STATUSES",
    "TABLE",
    "get_auto_run_store",
    "normalise",
    "reset_auto_run_store",
    "to_row",
]

TABLE = "auto_watcher_runs"

MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

# The same separator every other flattened list in this service uses, and for the
# same measured reason: a model writes items containing commas, so splitting a
# re-read cell on "," turns one reason into two.
LIST_SEPARATOR = "; "

# What became of one upload. `done` is not a finding -- it means the pipeline ran
# to the end, whatever it concluded.
#
#   done        judged, and the verdicts are in `image_comparisons`
#   no_circle   the upload has no usable GPS fix, or nothing else is filed near
#               it, so there was nothing to compare it against
#   stopped     the per-upload cost ceiling stopped it partway
#   failed      something raised; `error` says what
STATUSES = ("done", "no_circle", "stopped", "failed")

AUTO_RUN_COLUMNS: List[str] = [
    # --- which upload ---------------------------------------------------------
    "dh_id",
    "source_url",
    "dealer_id",
    "post_user",
    "visit_date",
    "entry_timestamp",
    "latitude",
    "longitude",
    "location",
    # --- what the watcher did about it ---------------------------------------
    "detected_at",
    "processed_at",
    "status",
    "radius_m",
    # The circle, in the same three counts `AreaReport` reports them in, so a row
    # here and the Side by side screen mean the same thing by each word.
    "in_radius",
    "already_indexed",
    "embedded",
    # Links the circle had no vector for that turned out, once downloaded, to be
    # a photograph the corpus already holds under another link. Nothing was
    # bought for these, so they are held apart from `embedded`.
    "embed_reused",
    "embed_failed",
    "embed_skipped",
    # Neighbours in the circle that were never paid for because their account is
    # not the kind this check looks at. Held apart from `embed_skipped`, which
    # means the ceiling would not pay: one says "too expensive", the other says
    # "not our business", and reading either as the other misprices the session.
    "embed_wrong_kind",
    # --- what it concluded ----------------------------------------------------
    # How many photographs were picked to set this upload against, four ways.
    # The number the bill scales with: one call carries all of them, at about
    # 700 tokens each, so this is what a run's cost is read against.
    "candidates",
    "compared",
    "judged",
    "flagged",
    # The pairs, as `comparison_id`s. This is the join back to the verdicts: the
    # screen reads these and fetches the rows from `image_comparisons` rather
    # than this table carrying a second copy of a finding that lives there.
    "comparison_ids",
    # The strongest thing found about this upload, copied from the worst of its
    # pairs -- so a worklist can be ordered and filtered without reading every
    # verdict of every row first. A summary of rows that exist elsewhere, never
    # the only copy.
    "worst_verdict",
    "worst_fraud",
    "top_similarity",
    "stage",
    "cost_usd",
    "elapsed_ms",
    "message",
    "error",
]

TIMESTAMP_COLUMNS = ("detected_at", "processed_at")
INT_COLUMNS = (
    "dh_id", "in_radius", "already_indexed", "embedded", "embed_reused",
    "embed_failed", "embed_skipped", "embed_wrong_kind", "candidates", "compared",
    "judged", "flagged",
)
FLOAT_COLUMNS = ("latitude", "longitude", "radius_m", "top_similarity", "elapsed_ms")
URL_COLUMNS = ("source_url",)
LIST_COLUMNS = ("comparison_ids",)


def _column_type(column: str) -> str:
    if column == "dh_id":
        return "BIGINT NOT NULL"
    if column in TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in INT_COLUMNS:
        # Nullable, unlike a count that defaults to 0: a run that failed before
        # it read the circle counted nothing, and 0 there would read as "looked,
        # and found none" -- a different and much stronger claim.
        return "BIGINT NULL"
    if column in ("latitude", "longitude"):
        return "DECIMAL(12,8) NULL"
    if column == "top_similarity":
        return "DECIMAL(9,6) NULL"
    if column in ("radius_m", "elapsed_ms"):
        return "DECIMAL(14,3) NULL"
    if column == "cost_usd":
        return "DECIMAL(16,8) NOT NULL DEFAULT 0"
    if column in URL_COLUMNS:
        return "VARCHAR(2048) NOT NULL DEFAULT ''"
    if column in ("dealer_id", "post_user", "visit_call"):
        return "VARCHAR(64) NOT NULL DEFAULT ''"
    if column in ("visit_date", "entry_timestamp", "status", "worst_verdict", "worst_fraud"):
        return "VARCHAR(32) NOT NULL DEFAULT ''"
    if column in LIST_COLUMNS or column in ("message", "error", "location"):
        return "TEXT NOT NULL DEFAULT ''"
    return "VARCHAR(255) NOT NULL DEFAULT ''"


CREATE_TABLE_SQL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} (\n"
    + "".join(f"  {column} {_column_type(column)},\n" for column in AUTO_RUN_COLUMNS)
    + "  PRIMARY KEY (dh_id)\n"
    + ");\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_detected_at ON {TABLE} (detected_at);\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer_id ON {TABLE} (dealer_id);\n"
    # The worklist filter: the reason anybody opens the screen is to see what was
    # flagged, and `status` is what separates "found nothing" from "could not look".
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_worst_fraud ON {TABLE} (worst_fraud);\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_status ON {TABLE} (status);"
)

_UPDATED = [c for c in AUTO_RUN_COLUMNS if c != "dh_id"]

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(AUTO_RUN_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(AUTO_RUN_COLUMNS))}) "
    f"ON CONFLICT (dh_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in _UPDATED)
)

# Newest first. `dh_id` breaks the tie because it increases with insert order, so
# two uploads detected in the same second still come back in the order they
# arrived.
_ORDER_BY = "ORDER BY detected_at IS NULL, detected_at DESC, dh_id DESC"


def _flatten(text: str) -> str:
    return " ".join(str(text).split())


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, Decimal):
        return float(value)
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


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


def join_list(values) -> str:
    if values is None:
        return ""
    if isinstance(values, str):
        return _flatten(values)
    return LIST_SEPARATOR.join(_flatten(str(v)) for v in values if str(v).strip())


def split_list(value) -> List[str]:
    if value is None:
        return []
    return [part.strip() for part in str(value).split(LIST_SEPARATOR.strip()) if part.strip()]


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into the table."""
    row: Dict[str, Any] = {}
    for column in AUTO_RUN_COLUMNS:
        value = record.get(column)
        if column in TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in INT_COLUMNS:
            row[column] = _as_int(value)
        elif column == "top_similarity":
            number = _as_float(value)
            row[column] = None if number is None else round(number, 6)
        elif column in FLOAT_COLUMNS:
            number = _as_float(value)
            row[column] = None if number is None else round(number, 8)
        elif column == "cost_usd":
            row[column] = round(_as_float(value) or 0.0, 8)
        elif column in URL_COLUMNS:
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column in LIST_COLUMNS:
            row[column] = join_list(value)
        elif column in ("message", "error"):
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row in the shape the API hands out."""
    out: Dict[str, Any] = {column: row.get(column) for column in AUTO_RUN_COLUMNS}
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    out["cost_usd"] = _as_float(out.get("cost_usd")) or 0.0
    for column in LIST_COLUMNS:
        out[column] = split_list(out.get(column))
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    # An enum stored as '' was never answered. Handed back as None rather than as
    # an empty string, for the reason `comparison_record.normalise` states: a
    # screen drawing an em dash for a null and a blank chip for '' would show two
    # different things for one state.
    for column in ("worst_verdict", "worst_fraud", "stage", "error"):
        out[column] = (str(out.get(column) or "").strip() or None)
    return out


class AutoRunRecordStore:
    """The `auto_watcher_runs` table, keyed by `dh_id`."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._ensure_columns(self._db)
        return self._db

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add any column this table predates.

        `_INSERT_SQL` names every column in `AUTO_RUN_COLUMNS`, so the first
        `put()` against an older table raises on the missing one -- and the
        watcher swallows that as "could not record the run". The work would have
        happened and the verdicts would be in `image_comparisons`; what would be
        lost is the account of the upload, silently, on every poll.

        One pass per process. Each probe is a `LIMIT 0`. The same shape
        `comparison_record._ensure_columns` uses, deliberately -- two tables that
        both outlive their schema should age the same way.
        """
        if getattr(db, "_auto_run_columns_ensured", False):
            return
        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Deliberately not memoised: `ensure_table` creates it
            # with every column, and a later caller must still find them rather
            # than find this having declared victory.
            return
        for column in AUTO_RUN_COLUMNS:
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(
                        f"ALTER TABLE {TABLE} ADD COLUMN {column} {_column_type(column)}"
                    )
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        db._auto_run_columns_ensured = True

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Save one upload's account of itself. Replaces an earlier one."""
        row = to_row(record)
        if row.get("dh_id") is None:
            raise ValueError("An auto-watcher run needs the dh_id of the upload it is about")
        self.db.execute(_INSERT_SQL, [row[column] for column in AUTO_RUN_COLUMNS])
        return row

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, dh_id: int) -> Optional[Dict[str, Any]]:
        key = _as_int(dh_id)
        if key is None:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE dh_id = %s", (key,))
        return normalise(row) if row is not None else None

    def many(self, dh_ids) -> Dict[int, Dict[str, Any]]:
        """What became of several uploads, keyed by `dh_id`.

        One `= ANY(...)` rather than a `get` each: the decoy screen holds a page
        of filed uploads and asks what became of every one of them at once, and
        a round trip per row against a remote PostgreSQL is most of the cost of
        drawing that page.

        An id with no row is absent from the answer rather than present empty --
        "the watcher has not reached this one yet" and "it reached it and
        recorded nothing" are different states, and only the first is normal.
        """
        ids = [number for number in (_as_int(value) for value in dh_ids) if number is not None]
        if not ids:
            return {}
        rows = self.db.select(f"SELECT * FROM {TABLE} WHERE dh_id = ANY(%s)", [ids])
        found: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            clean = normalise(row)
            key = _as_int(clean.get("dh_id"))
            if key is not None:
                found[key] = clean
        return found

    @staticmethod
    def _where(
        status: Optional[str] = None,
        fraud: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
    ):
        """The filter shared by `all` and `count`, so the two cannot disagree.

        `since` is what scopes the screen to one watching session: the watcher
        is continuous, so "this run's results" is a time span rather than a set
        of ids, and the span starts when somebody pressed the button.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("LOWER(status) = %s")
            params.append(str(status).strip().lower())
        if fraud:
            clauses.append("LOWER(worst_fraud) = %s")
            params.append(str(fraud).strip().lower())
        if dealer_id:
            clauses.append("dealer_id = %s")
            params.append(str(dealer_id).strip())
        if since:
            clauses.append("detected_at >= %s")
            params.append(_as_timestamp(since))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        fraud: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where, params = self._where(status, fraud, dealer_id, since)
        sql = f"SELECT * FROM {TABLE} {where} {_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def count(
        self,
        status: Optional[str] = None,
        fraud: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
    ) -> int:
        where, params = self._where(status, fraud, dealer_id, since)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def fraud_mix(self, since: Optional[str] = None) -> List[Dict[str, Any]]:
        """How many uploads reached each fraud call, commonest first.

        Rows nothing was judged on group under `unknown`, which is the honest
        word for them: the watcher looked and could not conclude, which is not
        the same as concluding that nothing is wrong.
        """
        where, params = self._where(since=since)
        expression = "COALESCE(NULLIF(TRIM(worst_fraud), ''), 'unknown')"
        rows = self.db.select(
            f"SELECT {expression} AS fraud, COUNT(*) AS uploads FROM {TABLE} {where} "
            f"GROUP BY {expression} ORDER BY COUNT(*) DESC, {expression} ASC",
            params,
        )
        return [{"fraud": row["fraud"], "uploads": _as_int(row["uploads"]) or 0} for row in rows]


_auto_runs: Optional[AutoRunRecordStore] = None


def get_auto_run_store() -> AutoRunRecordStore:
    global _auto_runs
    if _auto_runs is None:
        _auto_runs = AutoRunRecordStore()
    return _auto_runs


def reset_auto_run_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _auto_runs
    _auto_runs = None

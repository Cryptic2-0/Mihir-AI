"""The per-floor stage records: one row per image read, and one row per dealer's
CRM lookup.

Two tables in the stage database (`uzi_stage_detection`), each with its own
store class:

  * **`floor_readings`** — keyed by `(image_id, subject)`. Every photograph that passed
    the verdict gate gets a row here carrying the per-floor reading, the
    headline, and the CRM context that frames it. Re-processing the same
    photograph replaces the row (INSERT ... ON CONFLICT DO UPDATE), which is
    the same last-write-wins rule the record database follows on every table
    it owns.

  * **`project_floors`** — keyed by `dealer_id`. The CRM lookup that found
    the project and the floor estimate, cached so the join is paid once per
    dealer and not once per image. Replaced when the same dealer is looked up
    again, because a newer project row is a newer estimate.

**`floor_stages` is JSON, not a delimited string.** It is an array of objects
(each with `floor_index`, `stage`, `work_complete`, `evidence`) and a
delimiter cannot carry that. Stored as TEXT in the column, `json.dumps` on
write, `json.loads` on read. On read it comes back as a `list[dict]` — never
`None` and never a raw string. An empty list is the ordinary answer for a
photograph where no floor could be read separately.

**Lists flatten with `\"; \"` and never a comma** — the same rule the other two
databases use, because the model writes sentences containing commas.
`floor_stages` is the one exception and is JSON, for the reason above.

The DDL below is kept in step with `scripts/stage_init.sql` by hand; that file
is the authority and this copy is the safety net, applied through
`StageDatabase.ensure_table`.
"""
import json
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.stage_db import StageDatabaseError, get_stage_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_FLOOR_READINGS_SQL",
    "CREATE_PROJECT_FLOORS_SQL",
    "FLOOR_READINGS_COLUMNS",
    "FLOOR_READINGS_TABLE",
    "FloorReadingStore",
    "LIST_SEPARATOR",
    "PROJECT_FLOORS_COLUMNS",
    "PROJECT_FLOORS_TABLE",
    "ProjectFloorStore",
    "get_floor_reading_store",
    "get_project_floor_store",
    "normalise_floor_reading",
    "normalise_project_floor",
    "reset_floor_reading_store",
    "reset_project_floor_store",
    "stage_db_enabled",
    "to_floor_reading_row",
    "to_project_floor_row",
]

# The same separator `app/core/scene_record.py` and `app/core/comparison_record.py`
# flatten a list with, and for the same measured reason: a model writes items
# containing commas, so splitting a re-read cell on "," turns one indicator
# into two. `floor_stages` is the one exception — it is JSON.
LIST_SEPARATOR = "; "

# ---------------------------------------------------------------------------
# floor_readings
# ---------------------------------------------------------------------------

FLOOR_READINGS_TABLE = "floor_readings"

FLOOR_READINGS_COLUMNS = [
    "image_id",
    "subject",
    "read_at",
    "source_url",
    "comparison_id",
    # HOW the photograph got through the gate, and who said so. Kept because
    # "which of these did a person clear" is a question somebody will ask of these
    # readings, and the verdict row that answered it can be re-decided or removed
    # afterwards -- so the provenance has to be copied onto the reading rather
    # than looked up through `comparison_id` later.
    #
    # `passed_gate` is `ho_approved` or `model_pass`. `approved` is three-state:
    # TRUE a reviewer ticked it, NULL nobody decided. FALSE never reaches here at
    # all -- a cross vetoes the photograph, so a stored reading cannot carry one.
    "passed_gate",
    "approved",
    "approved_by",
    "dealer_id",
    "visit_date",
    "project_id",
    "floors_estimated",
    "floor_estimate_raw",
    "floor_estimate_alt",
    "project_count",
    "crm_current_stage",
    "floors_observed",
    "headline_floor",
    "headline_stage",
    "headline_basis",
    "beyond_estimate",
    "floor_stages",
    "whole_building_stage",
    "note",
]

# The column list is the single source of truth — the CREATE TABLE is generated
# from it, so adding a column here adds it to the schema and to every INSERT in
# one edit. The same pattern `comparison_record.py` uses for `image_comparisons`.

TIMESTAMP_COLUMNS = ("read_at",)
DATE_COLUMNS = ("visit_date",)
# Nullable integers that come back from the CRM lookup.
SMALLINT_COLUMNS = (
    "floors_estimated",
    "floor_estimate_raw",
    "floor_estimate_alt",
    "project_count",
    "crm_current_stage",
    "floors_observed",
    "headline_floor",
)
# Three-state, and the third state is the common one. Stored as SMALLINT and read
# back as a real bool or None, exactly as `comparison_record.BOOL_COLUMNS` is.
#
# It went through `SMALLINT_COLUMNS` before, which collapsed False into None --
# `int(float("False"))` raises and falls back to None -- and that loses the one
# distinction this column exists to carry: NULL means there was no estimate to
# compare against, and 0 means we compared and the building is within it. A
# reader that cannot tell those apart cannot answer "is anything built beyond
# its estimate", which is the question the column was added for.
BOOL_COLUMNS = ("beyond_estimate", "approved")
BIGINT_COLUMNS = ("project_id",)
URL_COLUMNS = ("source_url",)
MAX_URL_LENGTH = 2048


def _column_type(column: str) -> str:
    """The PostgreSQL type for one column of `floor_readings`.

    Generated from the column name, so the CREATE TABLE cannot disagree with
    what `to_floor_reading_row` produces — the same trick
    `comparison_record._column_type` uses.
    """
    if column == "image_id":
        return "VARCHAR(128) NOT NULL"
    if column in TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in DATE_COLUMNS:
        return "DATE NULL"
    if column == "comparison_id":
        return "CHAR(64) NOT NULL DEFAULT ''"
    if column in ("dealer_id", "approved_by"):
        return "VARCHAR(64) NOT NULL DEFAULT ''"
    if column in BIGINT_COLUMNS:
        return "BIGINT NULL"
    if column in SMALLINT_COLUMNS:
        return "SMALLINT NULL"
    # Three-state, so nullable is load bearing: NULL is "there was no estimate to
    # compare against" and 0 is "compared, and within it". See BOOL_COLUMNS.
    if column in BOOL_COLUMNS:
        return "SMALLINT NULL"
    if column in URL_COLUMNS:
        return "VARCHAR(2048) NOT NULL DEFAULT ''"
    # headline_stage, headline_basis, floor_stages, whole_building_stage, note
    return "TEXT NOT NULL DEFAULT ''"


CREATE_FLOOR_READINGS_SQL = (
    f"CREATE TABLE IF NOT EXISTS {FLOOR_READINGS_TABLE} (\n"
    + "".join(f"  {col} {_column_type(col)},\n" for col in FLOOR_READINGS_COLUMNS)
    + "  PRIMARY KEY (image_id, subject)\n"
    + ");\n"
    + f"CREATE INDEX IF NOT EXISTS {FLOOR_READINGS_TABLE}_idx_dealer_id"
    + f" ON {FLOOR_READINGS_TABLE} (dealer_id);\n"
    + f"CREATE INDEX IF NOT EXISTS {FLOOR_READINGS_TABLE}_idx_headline_stage"
    + f" ON {FLOOR_READINGS_TABLE} (headline_stage);\n"
    + f"CREATE INDEX IF NOT EXISTS {FLOOR_READINGS_TABLE}_idx_read_at"
    + f" ON {FLOOR_READINGS_TABLE} (read_at);"
)

# INSERT ... ON CONFLICT DO UPDATE — last write wins on a stable key.
# `image_id` is the conflict target. Every other column is overwritten.
_FR_UPDATED = [c for c in FLOOR_READINGS_COLUMNS if c not in ("image_id", "subject")]

_FR_INSERT_SQL = (
    f"INSERT INTO {FLOOR_READINGS_TABLE} ({', '.join(FLOOR_READINGS_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(FLOOR_READINGS_COLUMNS))}) "
    f"ON CONFLICT (image_id, subject) DO UPDATE SET "
    + ", ".join(f"{col} = EXCLUDED.{col}" for col in _FR_UPDATED)
)

# Newest first — the reading a caller wants is the one just saved.
_FR_ORDER_BY = "ORDER BY read_at IS NULL, read_at DESC, image_id ASC, subject ASC"


def _reading_filters(dealer_id=None, headline_stage=None, image_id=None,
                     source_url=None, subject=None):
    """The same scope for counts, key projections and full reading pages."""
    clauses, params = [], []
    if subject is not None:
        clauses.append("subject = %s")
        params.append(subject)
    for column, value in (("image_id", image_id), ("source_url", source_url), ("dealer_id", dealer_id)):
        if value:
            clauses.append(f"{column} = %s")
            params.append(str(value).strip())
    if headline_stage:
        from app.core.stage_ladder import stage_filter

        clause, names = stage_filter("headline_stage", headline_stage)
        clauses.append(clause)
        params.extend(names)
    return clauses, params


# ---------------------------------------------------------------------------
# project_floors
# ---------------------------------------------------------------------------

PROJECT_FLOORS_TABLE = "project_floors"

PROJECT_FLOORS_COLUMNS = [
    "dealer_id",
    "read_at",
    "project_id",
    "project_date",
    "total_floor_raw",
    "floors_estimated",
    "noof_floor",
    "pro_current_status",
    "project_count",
    "account_type_id",
    "message",
]

PF_TIMESTAMP_COLUMNS = ("read_at",)
PF_DATE_COLUMNS = ("project_date",)
PF_SMALLINT_COLUMNS = (
    "total_floor_raw",
    "floors_estimated",
    "noof_floor",
    "pro_current_status",
    "project_count",
    "account_type_id",
)
PF_BIGINT_COLUMNS = ("project_id",)


def _pf_column_type(column: str) -> str:
    """The PostgreSQL type for one column of `project_floors`."""
    if column == "dealer_id":
        return "VARCHAR(64) NOT NULL"
    if column in PF_TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in PF_DATE_COLUMNS:
        return "DATE NULL"
    if column in PF_BIGINT_COLUMNS:
        return "BIGINT NULL"
    if column in PF_SMALLINT_COLUMNS:
        return "SMALLINT NULL"
    # message
    return "TEXT NOT NULL DEFAULT ''"


CREATE_PROJECT_FLOORS_SQL = (
    f"CREATE TABLE IF NOT EXISTS {PROJECT_FLOORS_TABLE} (\n"
    + "".join(f"  {col} {_pf_column_type(col)},\n" for col in PROJECT_FLOORS_COLUMNS)
    + "  PRIMARY KEY (dealer_id)\n"
    + ");"
)

_PF_UPDATED = [c for c in PROJECT_FLOORS_COLUMNS if c != "dealer_id"]

_PF_INSERT_SQL = (
    f"INSERT INTO {PROJECT_FLOORS_TABLE} ({', '.join(PROJECT_FLOORS_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(PROJECT_FLOORS_COLUMNS))}) "
    f"ON CONFLICT (dealer_id) DO UPDATE SET "
    + ", ".join(f"{col} = EXCLUDED.{col}" for col in _PF_UPDATED)
)

_PF_ORDER_BY = "ORDER BY read_at IS NULL, read_at DESC, dealer_id ASC"


# ---------------------------------------------------------------------------
# Coercion helpers — the same family comparison_record uses
# ---------------------------------------------------------------------------

def _flatten(text: str) -> str:
    return " ".join(str(text).split())


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_smallint(value: Any) -> Optional[int]:
    """A nullable integer as an int or None. None means 'never computed'."""
    return _as_int(value)


def _as_bool_smallint(value: Any) -> Optional[int]:
    """A three-state flag on the way IN: 1, 0, or NULL.

    A real bool becomes 1 or 0 and only None becomes NULL. `_as_int` cannot do
    this -- `int(float("False"))` raises and it answers None -- which is how False
    and 'never compared' became the same stored value. See `BOOL_COLUMNS`.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    word = str(value).strip().lower()
    if not word:
        return None
    if word in ("true", "1", "yes", "y", "t"):
        return 1
    if word in ("false", "0", "no", "n", "f"):
        return 0
    return None


def _as_bool(value: Any) -> Optional[bool]:
    """The same flag on the way OUT: True, False, or None.

    None for a blank cell, because blank is 'never compared' and that is not
    False -- the same rule `scene_record._as_bool` states for the questionnaire's
    presence flags, for the same reason.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes", "y", "t")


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


def _now() -> str:
    """This machine's clock as a local string. Never UTC: see `pipeline_record._now`."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stamped(record: Dict[str, Any]) -> Dict[str, Any]:
    """The record with `read_at` set to now when it carries none.

    The column has no default and no caller set it, so every stored reading was
    NULL and "newest first" sorted by image id. A caller that names its own time
    (a backfill copying an older reading) keeps it.
    """
    if record.get("read_at"):
        return record
    return {**record, "read_at": _now()}


def _as_date(value: Any) -> Optional[str]:
    """A date column as 'YYYY-MM-DD' or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = _text(value)
    if not text:
        return None
    return text[:10]


def _floor_stages_to_json(value: Any) -> str:
    """The per-floor array as a JSON string for storage.

    Accepts a list of dicts, a JSON string, or None. Always returns a valid
    JSON string — '[]' for empty or missing, never a bare Python repr.
    """
    if value is None:
        return "[]"
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "[]"
        # Already a JSON string — validate it round-trips.
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return json.dumps(parsed, separators=(",", ":"))
        except (json.JSONDecodeError, TypeError):
            pass
        return "[]"
    if isinstance(value, list):
        return json.dumps(value, separators=(",", ":"))
    return "[]"


def _floor_stages_from_json(value: Any) -> List[Dict[str, Any]]:
    """The per-floor array back from storage.

    Always returns a list of dicts — never None, never a raw string. An empty
    list means no floor could be read separately, which is the ordinary answer
    for a close-up or a shopfront.
    """
    if value is None:
        return []
    if isinstance(value, list):
        return value
    text = str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return []


# ---------------------------------------------------------------------------
# to_row / normalise for floor_readings
# ---------------------------------------------------------------------------

def to_floor_reading_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into `floor_readings`."""
    row: Dict[str, Any] = {}
    for column in FLOOR_READINGS_COLUMNS:
        value = record.get(column)
        if column in TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in DATE_COLUMNS:
            row[column] = _as_date(value)
        elif column in BOOL_COLUMNS:
            row[column] = _as_bool_smallint(value)
        elif column in SMALLINT_COLUMNS:
            row[column] = _as_smallint(value)
        elif column in BIGINT_COLUMNS:
            row[column] = _as_int(value)
        elif column == "floor_stages":
            row[column] = _floor_stages_to_json(value)
        elif column in URL_COLUMNS:
            row[column] = _text(value, MAX_URL_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise_floor_reading(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row in the shape the API hands out.

    Numbers come back as `Decimal` and timestamps as `datetime`; a caller
    comparing a floor count should not have to know that. `floor_stages` is
    deserialized back to a list of dicts — never None and never a raw string.
    """
    out: Dict[str, Any] = {col: row.get(col) for col in FLOOR_READINGS_COLUMNS}
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    for column in DATE_COLUMNS:
        out[column] = _as_date(out.get(column))
    for column in SMALLINT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    for column in BIGINT_COLUMNS:
        out[column] = _as_int(out.get(column))
    out["floor_stages"] = _floor_stages_from_json(out.get("floor_stages"))
    return out


# ---------------------------------------------------------------------------
# to_row / normalise for project_floors
# ---------------------------------------------------------------------------

def to_project_floor_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into `project_floors`."""
    row: Dict[str, Any] = {}
    for column in PROJECT_FLOORS_COLUMNS:
        value = record.get(column)
        if column in PF_TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in PF_DATE_COLUMNS:
            row[column] = _as_date(value)
        elif column in PF_SMALLINT_COLUMNS:
            row[column] = _as_smallint(value)
        elif column in PF_BIGINT_COLUMNS:
            row[column] = _as_int(value)
        else:
            row[column] = _text(value)
    return row


def normalise_project_floor(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored `project_floors` row in the shape the API hands out."""
    out: Dict[str, Any] = {col: row.get(col) for col in PROJECT_FLOORS_COLUMNS}
    for column in PF_TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    for column in PF_DATE_COLUMNS:
        out[column] = _as_date(out.get(column))
    for column in PF_SMALLINT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in PF_BIGINT_COLUMNS:
        out[column] = _as_int(out.get(column))
    return out


# ---------------------------------------------------------------------------
# stage_db_enabled — mirrors record_db_enabled
# ---------------------------------------------------------------------------

def stage_db_enabled(settings=None) -> bool:
    """Whether a stage database is configured at all.

    An unconfigured `STAGE_DB_HOST` means the readings are computed and not
    kept — exactly as `record_db_enabled` behaves for the record database.
    This is tested before any write, so an install with no stage database never
    hits a connection error on a code path that expects to log.
    """
    resolved = settings or get_settings()
    return bool(resolved.stage_db_host)


# ---------------------------------------------------------------------------
# FloorReadingStore
# ---------------------------------------------------------------------------

class FloorReadingStore:
    """The `floor_readings` table, keyed by `(image_id, subject)`."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_stage_db()
        self._db.ensure_table(FLOOR_READINGS_TABLE, CREATE_FLOOR_READINGS_SQL)
        from app.core.submission_verdict import ensure_subject_key
        ensure_subject_key(self._db, FLOOR_READINGS_TABLE)
        return self._db

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Save one floor reading. Replaces an earlier one on the same image.

        Returns the row as written, so a caller does not have to re-read to
        learn the shape the record was coerced into.
        """
        row = to_floor_reading_row(_stamped(record))
        if not row.get("image_id"):
            raise ValueError("A floor reading needs an image_id")
        self.db.execute(
            _FR_INSERT_SQL,
            [row[col] for col in FLOOR_READINGS_COLUMNS],
        )
        return row

    def delete(self, image_id: str, subject: str = "") -> bool:
        """Remove one reading by its image_id."""
        if not image_id:
            return False
        return bool(
            self.db.execute(
                f"DELETE FROM {FLOOR_READINGS_TABLE} WHERE image_id = %s AND subject = %s",
                (image_id, subject),
            )
        )

    def clear(self) -> int:
        """Remove every row. Returns the count deleted."""
        removed = self.count()
        self.db.execute(f"DELETE FROM {FLOOR_READINGS_TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, image_id: str, subject: str = "") -> Optional[Dict[str, Any]]:
        """One reading by its image_id, or None."""
        if not image_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {FLOOR_READINGS_TABLE} WHERE image_id = %s AND subject = %s",
            (image_id, subject),
        )
        return normalise_floor_reading(row) if row is not None else None

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        dealer_id: Optional[str] = None,
        headline_stage: Optional[str] = None,
        image_id: Optional[str] = None,
        source_url: Optional[str] = None,
        subject: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """All readings, newest first, optionally narrowed.

        `image_id` narrows to ONE photograph, which is what a screen following a
        single upload through the pipeline needs -- without it the only way to
        ask "what did this upload read" is to page the whole table and match by
        hand, and a screen that took the newest row instead would show a reading
        of somebody else's photograph.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if subject is not None:
            clauses.append("subject = %s")
            params.append(subject)
        if image_id:
            clauses.append("image_id = %s")
            params.append(str(image_id).strip())
        # The link, which is how a screen that has the UPLOAD scopes to its
        # reading. `image_id` needs the corpus id, and a caller following one
        # decoy through the pipeline has the link and not the id -- the verdict
        # row's `left_image_id` is empty on every row measured, so chaining
        # through it does not work.
        if source_url:
            clauses.append("source_url = %s")
            params.append(str(source_url).strip())
        if dealer_id:
            clauses.append("dealer_id = %s")
            params.append(str(dealer_id).strip())
        if headline_stage:
            # Widened to every name the stage has had, so a renamed stage still
            # finds the readings stored under its old name.
            from app.core.stage_ladder import stage_filter

            clause, names = stage_filter("headline_stage", headline_stage)
            clauses.append(clause)
            params.extend(names)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM {FLOOR_READINGS_TABLE} {where} {_FR_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise_floor_reading(row) for row in self.db.select(sql, params)]

    def count(
        self,
        dealer_id: Optional[str] = None,
        headline_stage: Optional[str] = None,
        image_id: Optional[str] = None,
        source_url: Optional[str] = None,
        subject: Optional[str] = None,
    ) -> int:
        """How many readings, optionally narrowed. Same clauses as `all`."""
        clauses: List[str] = []
        params: List[Any] = []
        if subject is not None:
            clauses.append("subject = %s")
            params.append(subject)
        if image_id:
            clauses.append("image_id = %s")
            params.append(str(image_id).strip())
        # The link, which is how a screen that has the UPLOAD scopes to its
        # reading. `image_id` needs the corpus id, and a caller following one
        # decoy through the pipeline has the link and not the id -- the verdict
        # row's `left_image_id` is empty on every row measured, so chaining
        # through it does not work.
        if source_url:
            clauses.append("source_url = %s")
            params.append(str(source_url).strip())
        if dealer_id:
            clauses.append("dealer_id = %s")
            params.append(str(dealer_id).strip())
        if headline_stage:
            # Widened to every name the stage has had, so a renamed stage still
            # finds the readings stored under its old name.
            from app.core.stage_ladder import stage_filter

            clause, names = stage_filter("headline_stage", headline_stage)
            clauses.append(clause)
            params.extend(names)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {FLOOR_READINGS_TABLE} {where}",
                params,
                0,
            )
        )

    def key_page(self, limit: int = 500, after=None, *, dealer_id=None,
                 headline_stage=None, image_id=None, source_url=None,
                 subject=None) -> List[Dict[str, Any]]:
        """A bounded projection in stable reading order, without JSON payloads.

        `after` is the last projected row from the preceding page. Keyset
        pagination avoids repeatedly skipping an ever-growing SQL OFFSET while
        the API checks all filing keys for its authorized count.
        """
        clauses, params = _reading_filters(
            dealer_id, headline_stage, image_id, source_url, subject,
        )
        if after is not None:
            key = (after["image_id"], after.get("subject") or "")
            if after.get("read_at") is None:
                clauses.append("(read_at IS NULL AND (image_id, subject) > (%s, %s))")
                params.extend(key)
            else:
                clauses.append(
                    "(read_at < %s OR read_at IS NULL OR "
                    "(read_at = %s AND (image_id, subject) > (%s, %s)))"
                )
                params.extend((after["read_at"], after["read_at"], *key))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.db.select(
            f"SELECT image_id, subject, read_at FROM {FLOOR_READINGS_TABLE} "
            f"{where} {_FR_ORDER_BY} LIMIT %s",
            [*params, max(1, min(500, int(limit)))],
        )

    def get_many(self, keys, *, dealer_id=None, headline_stage=None,
                 image_id=None, source_url=None, subject=None) -> List[Dict[str, Any]]:
        """Materialize exact (image_id, subject) keys in the requested order.

        Filters are applied again so a source/dealer/stage change between the
        projection and payload reads cannot escape the request's scope.
        """
        wanted = list(dict.fromkeys((str(key[0]), str(key[1] or "")) for key in keys))
        found = {}
        for start in range(0, len(wanted), 500):
            batch = wanted[start:start + 500]
            clauses, params = _reading_filters(
                dealer_id, headline_stage, image_id, source_url, subject,
            )
            clauses.append("(image_id, subject) IN (" + ", ".join(["(%s, %s)"] * len(batch)) + ")")
            params.extend(value for key in batch for value in key)
            rows = self.db.select(
                f"SELECT * FROM {FLOOR_READINGS_TABLE} WHERE {' AND '.join(clauses)}",
                params,
            )
            for row in rows:
                found[(row["image_id"], row.get("subject") or "")] = normalise_floor_reading(row)
        return [found[key] for key in wanted if key in found]

    def stage_history(self, dealer_ids) -> Dict[str, List[Dict[str, Any]]]:
        """Every reading's date and headline stage, per account, for many accounts.

        One query. What the priority label is worked out from: a page of readings
        shows a few photographs of each site, and the label needs all of them.
        """
        wanted = [text for text in dict.fromkeys(str(one or "").strip() for one in dealer_ids)
                  if text]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT dealer_id, visit_date, headline_stage FROM {FLOOR_READINGS_TABLE} "
            f"WHERE dealer_id IN ({placeholders})",
            wanted,
        )
        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            found.setdefault(str(row.get("dealer_id") or ""), []).append(
                {"visit_date": row.get("visit_date"), "headline_stage": row.get("headline_stage")}
            )
        return found

    # Alias for consistency with other stores
    list = all


# ---------------------------------------------------------------------------
# ProjectFloorStore
# ---------------------------------------------------------------------------

class ProjectFloorStore:
    """The `project_floors` table, keyed by `dealer_id`."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_stage_db()
        self._db.ensure_table(PROJECT_FLOORS_TABLE, CREATE_PROJECT_FLOORS_SQL)
        return self._db

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Save one project-floor lookup. Replaces an earlier one on the same dealer.

        Returns the row as written.
        """
        row = to_project_floor_row(_stamped(record))
        if not row.get("dealer_id"):
            raise ValueError("A project floor row needs a dealer_id")
        self.db.execute(
            _PF_INSERT_SQL,
            [row[col] for col in PROJECT_FLOORS_COLUMNS],
        )
        return row

    def delete(self, dealer_id: str) -> bool:
        """Remove one lookup by its dealer_id."""
        if not dealer_id:
            return False
        return bool(
            self.db.execute(
                f"DELETE FROM {PROJECT_FLOORS_TABLE} WHERE dealer_id = %s",
                (dealer_id,),
            )
        )

    def clear(self) -> int:
        """Remove every row. Returns the count deleted."""
        removed = self.count()
        self.db.execute(f"DELETE FROM {PROJECT_FLOORS_TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, dealer_id: str) -> Optional[Dict[str, Any]]:
        """One lookup by its dealer_id, or None."""
        if not dealer_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {PROJECT_FLOORS_TABLE} WHERE dealer_id = %s",
            (dealer_id,),
        )
        return normalise_project_floor(row) if row is not None else None

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """All lookups, newest first."""
        params: List[Any] = []
        sql = f"SELECT * FROM {PROJECT_FLOORS_TABLE} {_PF_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise_project_floor(row) for row in self.db.select(sql, params)]

    def count(self) -> int:
        """How many lookups are cached."""
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {PROJECT_FLOORS_TABLE}",
                (),
                0,
            )
        )

    # Alias for consistency with other stores
    list = all


# ---------------------------------------------------------------------------
# Module-level singletons — the same pattern comparison_record.py uses
# ---------------------------------------------------------------------------

_floor_reading_store: Optional[FloorReadingStore] = None
_project_floor_store: Optional[ProjectFloorStore] = None


def get_floor_reading_store() -> FloorReadingStore:
    global _floor_reading_store
    if _floor_reading_store is None:
        _floor_reading_store = FloorReadingStore()
    return _floor_reading_store


def reset_floor_reading_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _floor_reading_store
    _floor_reading_store = None


def get_project_floor_store() -> ProjectFloorStore:
    global _project_floor_store
    if _project_floor_store is None:
        _project_floor_store = ProjectFloorStore()
    return _project_floor_store


def reset_project_floor_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _project_floor_store
    _project_floor_store = None

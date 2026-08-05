"""The log of every match check, one CSV row per candidate considered.

`/main/match` writes nothing to Pinecone -- it is a read against the corpus --
so without this file a check leaves no trace at all. That is the wrong shape for
the job: "was this selfie already submitted, and what did we compare it against"
is precisely the question an auditor asks, and it is asked *after* the answer was
given.

One row per candidate rather than one per request, because the useful form in
SQL is a join:

    SELECT m.query_url, m.image_score, u.source_url
    FROM image_matches m JOIN image_urls u ON u.image_id = m.candidate_image_id
    WHERE m.is_primary = 1 AND m.image_score >= 0.90;

`match_id` groups the rows of one request; `candidate_rank` is the position
within it, 0 first (spelled out rather than `rank`, which MySQL 8.0 reserved for
the window function). A check that found nothing still writes a single row, rank
0 and no candidate, so "we looked and the corpus held nothing" is recorded rather
than inferred from an absence.

The MySQL formatting rules are the same as the URL log's, and for the same
reasons -- see app/core/url_record.py for why each one is there:

  * every field quoted, quotes doubled, `ESCAPED BY ''`;
  * rows end in `\n` alone, CR/LF/TAB stripped from values;
  * `checked_at` as `YYYY-MM-DD HH:MM:SS`, a `DATETIME` literal;
  * booleans `1`/`0`, and never a blank cell where a number belongs.

`CREATE TABLE` and `LOAD DATA` are written next to the CSV as
`<name>_schema.sql` the first time the file is created.

Unlike the URL log this is append-only in spirit: a check that happened cannot
un-happen, so deleting an image leaves its match history in place. Only a full
database wipe clears it.
"""
import csv
import hashlib
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Identity of the row, then of the request, then the query, then the candidate,
# then the scores, then the outcome, then what it cost.
MATCH_COLUMNS = [
    "match_row_id",
    "match_id",
    "checked_at",
    "query_image_id",
    "query_url",
    "query_scene",
    "query_construction_state",
    "candidate_rank",
    "is_primary",
    "candidate_image_id",
    "candidate_url",
    "candidate_scene",
    "candidate_construction_state",
    "candidate_ingested_at",
    "image_score",
    "scene_score",
    "agreement",
    "combined_score",
    "threshold",
    "primary_match_found",
    "verdict",
    "ranked_by",
    "matched_fields",
    "differing_fields",
    "total_candidates",
    "total_tokens",
    "cost_usd",
    "message",
    "metadata_json",
]

INT_COLUMNS = ("candidate_rank", "total_candidates", "total_tokens")
BOOL_COLUMNS = ("is_primary", "primary_match_found")
# Scores keep six decimals: cosine differences in the fourth place are what the
# fraud thresholds turn on.
SCORE_COLUMNS = ("image_score", "scene_score", "agreement", "combined_score", "threshold")
FLOAT_COLUMNS = ("cost_usd",)

MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

# Semicolon, not comma: a field name never contains one, and splitting a
# re-read cell on "," would be ambiguous the moment one did.
LIST_SEPARATOR = "; "

MYSQL_TABLE = "image_matches"

# `match_id` indexed but not unique -- that is the point, it groups the rows of
# one check. `candidate_image_id` indexed because joining back to the ingested
# image is the main reason to query this table at all.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {MYSQL_TABLE} (
  match_row_id                 CHAR(64)       NOT NULL,
  match_id                     CHAR(64)       NOT NULL DEFAULT '',
  checked_at                   DATETIME       NULL,
  query_image_id               VARCHAR(128)   NOT NULL DEFAULT '',
  query_url                    VARCHAR({MAX_URL_LENGTH})  NOT NULL DEFAULT '',
  query_scene                  VARCHAR(128)   NOT NULL DEFAULT '',
  query_construction_state     VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_rank               INT UNSIGNED   NOT NULL DEFAULT 0,
  is_primary                   TINYINT(1)     NOT NULL DEFAULT 0,
  candidate_image_id           VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_url                VARCHAR({MAX_URL_LENGTH})  NOT NULL DEFAULT '',
  candidate_scene              VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_construction_state VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_ingested_at        VARCHAR(32)    NOT NULL DEFAULT '',
  image_score                  DECIMAL(9,6)   NOT NULL DEFAULT 0,
  scene_score                  DECIMAL(9,6)   NOT NULL DEFAULT 0,
  agreement                    DECIMAL(9,6)   NOT NULL DEFAULT 0,
  combined_score               DECIMAL(9,6)   NOT NULL DEFAULT 0,
  threshold                    DECIMAL(9,6)   NOT NULL DEFAULT 0,
  primary_match_found          TINYINT(1)     NOT NULL DEFAULT 0,
  verdict                      VARCHAR(16)    NOT NULL DEFAULT '',
  ranked_by                    VARCHAR(16)    NOT NULL DEFAULT '',
  matched_fields               VARCHAR(512)   NOT NULL DEFAULT '',
  differing_fields             VARCHAR(512)   NOT NULL DEFAULT '',
  total_candidates             INT UNSIGNED   NOT NULL DEFAULT 0,
  total_tokens                 INT UNSIGNED   NOT NULL DEFAULT 0,
  cost_usd                     DECIMAL(16,8)  NOT NULL DEFAULT 0,
  message                      VARCHAR({MAX_MESSAGE_LENGTH + 24})  NOT NULL DEFAULT '',
  metadata_json                TEXT           NULL,
  PRIMARY KEY (match_row_id),
  KEY idx_match_id (match_id),
  KEY idx_candidate (candidate_image_id),
  KEY idx_query_image (query_image_id),
  KEY idx_checked_at (checked_at),
  KEY idx_verdict (verdict)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;"""


def load_data_sql(csv_path: str, local: bool = True) -> str:
    """The `LOAD DATA` statement that imports this file as written.

    `REPLACE` for the same reason as the URL log: the CSV is an append log, so
    the last row for a key wins on import exactly as it does on read here.
    """
    columns = ",\n  ".join(MATCH_COLUMNS)
    # Doubling backslashes: MySQL parses escapes inside the quoted path.
    literal = str(csv_path).replace("\\", "\\\\").replace("'", "''")
    return (
        f"LOAD DATA {'LOCAL ' if local else ''}INFILE '{literal}'\n"
        f"REPLACE INTO TABLE {MYSQL_TABLE}\n"
        "CHARACTER SET utf8mb4\n"
        "FIELDS TERMINATED BY ',' ENCLOSED BY '\"' ESCAPED BY ''\n"
        "LINES TERMINATED BY '\\n'\n"
        "IGNORE 1 LINES\n"
        f"(\n  {columns}\n);"
    )


def schema_sql(csv_path: str) -> str:
    """The whole import: table definition, then the load."""
    return (
        f"-- Schema for {Path(csv_path).name}, written by app/core/match_record.py.\n"
        "-- LOCAL INFILE needs local_infile=1 on the server and --local-infile=1\n"
        "-- on the client; drop the word LOCAL to read the file from the server.\n"
        f"-- Join to the ingest side on {MYSQL_TABLE}.candidate_image_id = image_urls.image_id.\n\n"
        f"{CREATE_TABLE_SQL}\n\n"
        f"{load_data_sql(csv_path)}\n"
    )


def match_id_for(query_image_id: str, checked_at: str, query_url: str = "", nonce: Optional[str] = None) -> str:
    """Id for one check, shared by every row it wrote.

    The nonce is what keeps two checks distinct, and it is not optional in
    practice: `checked_at` is second-precision (a `DATETIME` column holds no
    more), so the same image checked twice against the same URL inside one
    second would otherwise hash to one id and the second check would silently
    overwrite the first. Two identical checks are still two events, and an audit
    log that loses one is not an audit log.

    Pass a nonce explicitly to make the id reproducible -- which is what the
    tests do, and what a caller re-writing a known row would do.
    """
    if nonce is None:
        nonce = uuid.uuid4().hex
    payload = f"{query_image_id}|{checked_at}|{(query_url or '').strip()}|{nonce}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def row_key(match_id: str, rank: Any) -> str:
    """Primary key of one row: the check it belongs to, plus its position."""
    return hashlib.sha256(f"{match_id}:{rank}".encode("utf-8")).hexdigest()


def _flatten(text: str) -> str:
    """Remove what would break a line-per-row CSV."""
    cleaned = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return "".join(character for character in cleaned if character >= " " or character == " ")


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = LIST_SEPARATOR.join(str(item).strip() for item in value if str(item).strip())
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        # Marked, so a truncated value is never mistaken for the real one.
        out = out[: limit - 3] + "..."
    return out


def _as_int(value: Any) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes")


def split_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value:
        return []
    return [part.strip() for part in str(value).split(";") if part.strip()]


def to_row(record: Dict[str, Any]) -> Dict[str, str]:
    """Render one record as the cells that go on disk.

    Typed per column, which is where "MySQL will take it without a warning" is
    actually enforced. A null score is written as 0 rather than left blank: a
    candidate with no scene vector has no scene score, and `LOAD DATA` turns an
    empty numeric cell into 0 *plus* a warning either way.
    """
    row: Dict[str, str] = {}
    for column in MATCH_COLUMNS:
        value = record.get(column)
        if column in INT_COLUMNS:
            row[column] = str(_as_int(value))
        elif column in SCORE_COLUMNS:
            row[column] = f"{_as_float(value):.6f}"
        elif column in FLOAT_COLUMNS:
            row[column] = f"{_as_float(value):.8f}"
        elif column in BOOL_COLUMNS:
            row[column] = "1" if _as_bool(value) else "0"
        elif column in ("query_url", "candidate_url"):
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column == "message":
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a raw CSV row back into typed values for the API to hand out."""
    out: Dict[str, Any] = {column: row.get(column) or "" for column in MATCH_COLUMNS}
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in SCORE_COLUMNS + FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    for column in ("matched_fields", "differing_fields"):
        out[column] = split_list(out.get(column))
    out["checked_at"] = out.get("checked_at") or None
    return out


class MatchRecordStore:
    """CSV-backed log of match checks, keyed by `match_row_id`.

    Every public method takes the lock: several requests can be writing at
    once, and an interleaved write would split a row across two lines.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self._lock = threading.Lock()
        # match_row_id -> raw row. Loaded once, then kept in step with the file.
        self._rows: Optional[Dict[str, Dict[str, Any]]] = None

    @property
    def schema_path(self) -> Path:
        return self.path.with_name(f"{self.path.stem}_schema.sql")

    # --- loading ------------------------------------------------------------

    def _ensure_loaded(self) -> Dict[str, Dict[str, Any]]:
        if self._rows is not None:
            return self._rows
        rows: Dict[str, Dict[str, Any]] = {}
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        key = (row.get("match_row_id") or "").strip()
                        if key:
                            rows[key] = row
            except OSError as exc:
                logger.warning("Could not read the match CSV at %s: %s", self.path, exc)
        self._rows = rows
        return rows

    def _header(self) -> Optional[List[str]]:
        """The column names currently in the file, or None if there is no file."""
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8", newline="") as handle:
                return next(csv.reader(handle), None)
        except OSError:
            return None

    def _writer(self, handle):
        """A writer that produces the dialect the generated SQL declares."""
        return csv.DictWriter(
            handle,
            fieldnames=MATCH_COLUMNS,
            quoting=csv.QUOTE_ALL,
            doublequote=True,
            escapechar=None,
            lineterminator="\n",
        )

    # --- writing ------------------------------------------------------------

    def put_many(self, records: Iterable[Dict[str, Any]]) -> List[Dict[str, str]]:
        """Append every row of one check in a single pass over the file.

        One open/append for the whole check rather than one per candidate: a
        match with 20 alternatives is one request, and it should cost one write.
        """
        prepared = [to_row(record) for record in records]
        prepared = [row for row in prepared if row.get("match_row_id")]
        if not prepared:
            return []

        with self._lock:
            rows = self._ensure_loaded()
            header = self._header()
            if header is not None and header != MATCH_COLUMNS:
                # The columns changed between releases. Rewrite rather than
                # append, or DictReader would map values to the wrong names
                # from the next read onwards.
                logger.info("Rewriting %s: the match CSV columns have changed", self.path)
                for row in prepared:
                    rows[row["match_row_id"]] = row
                self._rewrite(rows)
                return prepared

            self.path.parent.mkdir(parents=True, exist_ok=True)
            if header is None:
                self._write_schema()
            with self.path.open("a", encoding="utf-8", newline="") as handle:
                writer = self._writer(handle)
                if header is None:
                    writer.writeheader()
                for row in prepared:
                    writer.writerow(row)
            for row in prepared:
                rows[row["match_row_id"]] = row
            return prepared

    def put(self, record: Dict[str, Any]) -> Optional[Dict[str, str]]:
        written = self.put_many([record])
        return written[0] if written else None

    def _write_schema(self) -> None:
        """Drop the CREATE TABLE / LOAD DATA file next to the CSV.

        Best effort and never fatal: a missing .sql file costs the reader a trip
        to this module's docstring, while a failed write costs a record.
        """
        try:
            self.schema_path.write_text(schema_sql(str(self.path.resolve())), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not write the match CSV schema to %s: %s", self.schema_path, exc)

    def _rewrite(self, rows: Dict[str, Dict[str, Any]]) -> None:
        """Replace the file with exactly `rows`. Caller holds the lock."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = self._writer(handle)
            writer.writeheader()
            for row in rows.values():
                writer.writerow({column: row.get(column, "") for column in MATCH_COLUMNS})
        os.replace(temp, self.path)
        self._rows = rows
        self._write_schema()

    def clear(self) -> int:
        with self._lock:
            removed = len(self._ensure_loaded())
            self._rows = {}
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove the match CSV at %s: %s", self.path, exc)
            return removed

    # --- reading ------------------------------------------------------------

    def get(self, match_row_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._ensure_loaded().get(match_row_id)
        return normalise(row) if row is not None else None

    def for_match(self, match_id: str) -> List[Dict[str, Any]]:
        """Every row of one check, in rank order."""
        with self._lock:
            rows = [
                row
                for row in self._ensure_loaded().values()
                if (row.get("match_id") or "").strip() == match_id
            ]
        return sorted((normalise(row) for row in rows), key=lambda row: row["candidate_rank"])

    def for_candidate(self, image_id: str) -> List[Dict[str, Any]]:
        """Every check an ingested image was ever a candidate in."""
        if not image_id:
            return []
        with self._lock:
            rows = [
                row
                for row in self._ensure_loaded().values()
                if (row.get("candidate_image_id") or "").strip() == image_id
            ]
        return [normalise(row) for row in rows]

    def all(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._ensure_loaded().values())
        window = rows[offset : offset + limit] if limit is not None else rows[offset:]
        return [normalise(row) for row in window]

    def count(self) -> int:
        with self._lock:
            return len(self._ensure_loaded())

    def totals(self) -> Dict[str, Any]:
        """How many checks ran, and how many of them found their image."""
        rows = self.all()
        checks = {row.get("match_id") for row in rows if row.get("match_id")}
        matched = {
            row.get("match_id") for row in rows if row.get("match_id") and row.get("is_primary")
        }
        # Usage is stamped on every row of a check, so summing all rows would
        # multiply it by the number of candidates. Count each check once.
        seen: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            seen.setdefault(row.get("match_id") or row.get("match_row_id"), row)
        return {
            "rows": len(rows),
            "checks": len(checks),
            "matched": len(matched),
            "unmatched": len(checks) - len(matched),
            "candidates_considered": sum(1 for row in rows if row.get("candidate_image_id")),
            "total_tokens": sum(row.get("total_tokens") or 0 for row in seen.values()),
            "total_cost_usd": round(sum(row.get("cost_usd") or 0.0 for row in seen.values()), 8),
        }

    def to_csv(self) -> str:
        """The whole log as CSV text, for download. Same dialect as the file."""
        import io

        buffer = io.StringIO()
        writer = self._writer(buffer)
        writer.writeheader()
        with self._lock:
            rows = list(self._ensure_loaded().values())
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in MATCH_COLUMNS})
        return buffer.getvalue()


_match_records: Optional[MatchRecordStore] = None


def get_match_record_store() -> MatchRecordStore:
    global _match_records
    if _match_records is None:
        from app.config import get_settings

        _match_records = MatchRecordStore(get_settings().match_csv_path)
    return _match_records


def reset_match_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _match_records
    _match_records = None

"""The log of every image URL the main API was given, one CSV row per URL.

The main API takes links now, not uploads, so the URL *is* the input -- and a
link is the one thing neither Pinecone nor `scenes.csv` is keyed by. This is
that missing side: which URLs were submitted, what each one became, and whether
it made it into the index.

Written to be loadable straight into MySQL, which is the reason for every
formatting decision in here that would otherwise look fussy:

  * every field is quoted, and a quote inside a field is doubled -- the shape
    `FIELDS ENCLOSED BY '"' ESCAPED BY ''` reads back losslessly, and disabling
    backslash escapes means a URL containing `\\` survives intact;
  * rows end in `\n` alone, and CR/LF/TAB are stripped out of values, so
    `LINES TERMINATED BY '\n'` cannot split a row down the middle;
  * `ingested_at` is `YYYY-MM-DD HH:MM:SS`, which is what a `DATETIME` column
    accepts -- an ISO 8601 string with its `T` and `+00:00` is rejected;
  * booleans are `1`/`0` for `TINYINT(1)`, and no cell is ever empty where a
    number belongs, because `LOAD DATA` turns `''` into 0 *and a warning*.

`CREATE TABLE` and the matching `LOAD DATA` statement are written next to the
CSV as `<name>_schema.sql` the first time the file is created, so the import is
a copy-paste rather than a column-counting exercise.

The key is the URL, not the image: two links to the same picture are two rows
that share one `image_id`, and a link that failed to download has a row with no
`image_id` at all. `image_id` is the join back to the vectors and to
`scenes.csv`.

Like the scene CSV this is an append log with last-write-wins on read, so
re-submitting a URL costs one line rather than a rewrite of the whole file.
"""
import csv
import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Identity of the link first, then what it resolved to, then what it cost.
URL_COLUMNS = [
    "url_sha256",
    "source_url",
    "image_id",
    "ingested_at",
    "status",
    "message",
    "mime_type",
    "content_sha256",
    "size_bytes",
    "vector_indexed",
    "scene_indexed",
    "dimensions",
    "total_tokens",
    "cost_usd",
    "metadata_json",
]

INT_COLUMNS = ("size_bytes", "dimensions", "total_tokens")
BOOL_COLUMNS = ("vector_indexed", "scene_indexed")
FLOAT_COLUMNS = ("cost_usd",)

# Long enough for a signed S3 link; the column below is sized to match.
MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

MYSQL_TABLE = "image_urls"

# One row per URL, and `image_id` indexed but not unique: the same picture may
# legitimately arrive from two different links.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {MYSQL_TABLE} (
  url_sha256      CHAR(64)        NOT NULL,
  source_url      VARCHAR({MAX_URL_LENGTH})   NOT NULL,
  image_id        VARCHAR(128)    NOT NULL DEFAULT '',
  ingested_at     DATETIME        NULL,
  status          VARCHAR(16)     NOT NULL DEFAULT '',
  message         VARCHAR({MAX_MESSAGE_LENGTH + 24})   NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)     NOT NULL DEFAULT '',
  content_sha256  VARCHAR(64)     NOT NULL DEFAULT '',
  size_bytes      INT UNSIGNED    NOT NULL DEFAULT 0,
  vector_indexed  TINYINT(1)      NOT NULL DEFAULT 0,
  scene_indexed   TINYINT(1)      NOT NULL DEFAULT 0,
  dimensions      INT UNSIGNED    NOT NULL DEFAULT 0,
  total_tokens    INT UNSIGNED    NOT NULL DEFAULT 0,
  cost_usd        DECIMAL(16,8)   NOT NULL DEFAULT 0,
  metadata_json   TEXT            NULL,
  PRIMARY KEY (url_sha256),
  KEY idx_image_id (image_id),
  KEY idx_status (status),
  KEY idx_ingested_at (ingested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;"""


def load_data_sql(csv_path: str, local: bool = True) -> str:
    """The `LOAD DATA` statement that imports this file as written.

    `REPLACE` rather than `IGNORE`, because the CSV is an append log: a URL
    submitted twice appears twice, oldest first, and replacing means the last
    row wins on import exactly as it does on read here.
    """
    columns = ",\n  ".join(URL_COLUMNS)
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
        f"-- Schema for {Path(csv_path).name}, written by app/core/url_record.py.\n"
        "-- LOCAL INFILE needs local_infile=1 on the server and --local-infile=1\n"
        "-- on the client; drop the word LOCAL to read the file from the server.\n\n"
        f"{CREATE_TABLE_SQL}\n\n"
        f"{load_data_sql(csv_path)}\n"
    )


def url_key(url: str) -> str:
    """Stable key for one URL.

    A hash rather than the URL itself: MySQL cannot index 2,048 characters of
    utf8mb4 as a primary key, and a fixed 64-char key can be joined and
    de-duplicated without worrying about length limits anywhere.
    """
    return hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()


def _flatten(text: str) -> str:
    """Remove what would break a line-per-row CSV.

    Newlines and tabs become spaces and other C0 controls are dropped, so no
    value can terminate a row or a field early no matter what a URL, an error
    message or a metadata blob contains.
    """
    cleaned = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return "".join(character for character in cleaned if character >= " " or character == " ")


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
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


def to_row(record: Dict[str, Any]) -> Dict[str, str]:
    """Render one record as the cells that go on disk.

    Typed per column rather than stringified wholesale: this is where "MySQL
    will take it without a warning" is actually enforced.
    """
    row: Dict[str, str] = {}
    for column in URL_COLUMNS:
        value = record.get(column)
        if column in INT_COLUMNS:
            row[column] = str(_as_int(value))
        elif column in FLOAT_COLUMNS:
            row[column] = f"{_as_float(value):.8f}"
        elif column in BOOL_COLUMNS:
            row[column] = "1" if _as_bool(value) else "0"
        elif column == "source_url":
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column == "message":
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a raw CSV row back into typed values for the API to hand out."""
    out: Dict[str, Any] = {column: row.get(column) or "" for column in URL_COLUMNS}
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    out["ingested_at"] = out.get("ingested_at") or None
    return out


class UrlRecordStore:
    """CSV-backed log of submitted image URLs, keyed by `url_sha256`.

    Every public method takes the lock: ingestion runs a batch concurrently, so
    two threads can be appending at once and an interleaved write would split a
    row across two lines.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self._lock = threading.Lock()
        # url_sha256 -> raw row. Loaded once, then kept in step with the file.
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
                        key = (row.get("url_sha256") or "").strip()
                        if key:
                            # Last row for a URL wins: that is what makes the
                            # append log behave like an upsert.
                            rows[key] = row
            except OSError as exc:
                logger.warning("Could not read the URL CSV at %s: %s", self.path, exc)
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
            fieldnames=URL_COLUMNS,
            quoting=csv.QUOTE_ALL,
            doublequote=True,
            escapechar=None,
            lineterminator="\n",
        )

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, str]:
        """Append one URL's outcome. Overwrites an earlier row for the same URL."""
        url = _text(record.get("source_url"), MAX_URL_LENGTH)
        if not url:
            raise ValueError("A URL record needs a source_url")
        row = to_row({**record, "source_url": url, "url_sha256": url_key(url)})
        key = row["url_sha256"]

        with self._lock:
            rows = self._ensure_loaded()
            header = self._header()
            if header is not None and header != URL_COLUMNS:
                # The columns changed between releases. Rewrite rather than
                # append, or DictReader would map values to the wrong names
                # from the next read onwards.
                logger.info("Rewriting %s: the URL CSV columns have changed", self.path)
                rows[key] = row
                self._rewrite(rows)
                return row

            self.path.parent.mkdir(parents=True, exist_ok=True)
            if header is None:
                self._write_schema()
            with self.path.open("a", encoding="utf-8", newline="") as handle:
                writer = self._writer(handle)
                if header is None:
                    writer.writeheader()
                writer.writerow(row)
            rows[key] = row
            return row

    def _write_schema(self) -> None:
        """Drop the CREATE TABLE / LOAD DATA file next to the CSV.

        Best effort and never fatal: a missing .sql file costs the reader a
        trip to this module's docstring, while a failed ingest costs an image.
        """
        try:
            self.schema_path.write_text(
                schema_sql(str(self.path.resolve())), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning("Could not write the URL CSV schema to %s: %s", self.schema_path, exc)

    def _rewrite(self, rows: Dict[str, Dict[str, Any]]) -> None:
        """Replace the file with exactly `rows`. Caller holds the lock.

        Written to a sibling temp file and renamed, so an interrupted rewrite
        leaves the previous file intact rather than a half-written one.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = self._writer(handle)
            writer.writeheader()
            for row in rows.values():
                writer.writerow({column: row.get(column, "") for column in URL_COLUMNS})
        os.replace(temp, self.path)
        self._rows = rows
        self._write_schema()

    def delete(self, url: str) -> bool:
        with self._lock:
            rows = self._ensure_loaded()
            key = url_key(url)
            if key not in rows:
                return False
            rows.pop(key)
            self._rewrite(rows)
            return True

    def delete_by_image_id(self, image_id: str) -> int:
        """Drop every URL that resolved to one image, so the log cannot outlive it."""
        if not image_id:
            return 0
        with self._lock:
            rows = self._ensure_loaded()
            doomed = [
                key for key, row in rows.items() if (row.get("image_id") or "").strip() == image_id
            ]
            if not doomed:
                return 0
            for key in doomed:
                rows.pop(key)
            self._rewrite(rows)
            return len(doomed)

    def clear(self) -> int:
        with self._lock:
            removed = len(self._ensure_loaded())
            self._rows = {}
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove the URL CSV at %s: %s", self.path, exc)
            return removed

    # --- reading ------------------------------------------------------------

    def get(self, url: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._ensure_loaded().get(url_key(url))
        return normalise(row) if row is not None else None

    def for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every URL that resolved to one image -- the join, read the other way."""
        with self._lock:
            rows = [
                row
                for row in self._ensure_loaded().values()
                if (row.get("image_id") or "").strip() == image_id
            ]
        return [normalise(row) for row in rows]

    def for_images(self, image_ids: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
        wanted = set(image_ids)
        found: Dict[str, List[Dict[str, Any]]] = {}
        with self._lock:
            rows = list(self._ensure_loaded().values())
        for row in rows:
            image_id = (row.get("image_id") or "").strip()
            if image_id in wanted:
                found.setdefault(image_id, []).append(normalise(row))
        return found

    def all(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._ensure_loaded().values())
        window = rows[offset : offset + limit] if limit is not None else rows[offset:]
        return [normalise(row) for row in window]

    def count(self) -> int:
        with self._lock:
            return len(self._ensure_loaded())

    def totals(self) -> Dict[str, Any]:
        """How many links were submitted, and how many of them landed."""
        rows = self.all()
        indexed = sum(1 for row in rows if row.get("vector_indexed"))
        failed = sum(1 for row in rows if row.get("status") == "error")
        return {
            "urls": len(rows),
            "indexed": indexed,
            "failed": failed,
            "images": len({row.get("image_id") for row in rows if row.get("image_id")}),
            "total_tokens": sum(row.get("total_tokens") or 0 for row in rows),
            "total_cost_usd": round(sum(row.get("cost_usd") or 0.0 for row in rows), 8),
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
            writer.writerow({column: row.get(column, "") for column in URL_COLUMNS})
        return buffer.getvalue()


_url_records: Optional[UrlRecordStore] = None


def get_url_record_store() -> UrlRecordStore:
    global _url_records
    if _url_records is None:
        from app.config import get_settings

        _url_records = UrlRecordStore(get_settings().url_csv_path)
    return _url_records


def reset_url_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _url_records
    _url_records = None

"""The log of every image URL the main API was given, one row per URL.

The main API takes links now, not uploads, so the URL *is* the input -- and a
link is the one thing neither `image_vectors` nor `scenes.csv` is keyed by. This is
that missing side: which URLs were submitted, what each one became, and whether
it made it into the index.

This was a CSV until now, written in a dialect a bulk loader could read, with a
generated `urls_schema.sql` beside it. The file was always a staging post on the
way to a table; the table is `image_urls` in `uzi_image_analysis` on PostgreSQL
and this module writes it directly. `scripts/postgres_init.sql` creates it, and
carries the ``\\copy`` that backfills the rows the CSV era left behind.

The key is the URL, not the image: two links to the same picture are two rows
that share one `image_id`, and a link that failed to download has a row with no
`image_id` at all. `image_id` is the join back to the vectors, to `scenes.csv`
and to `image_matches.candidate_image_id`.

Last-write-wins on the URL, as it was when this was an append log: re-submitting
a link updates its row rather than adding a second one. That is an
`INSERT ... ON CONFLICT ... DO UPDATE` here and it was "the last row for a key
wins on read" there -- the same rule, now enforced by the primary key instead of
by the reader.

The per-column typing below survives from the CSV era and still earns its place:
a `DECIMAL(16,8)` will take a float and a `TIMESTAMP` will not take an ISO 8601
string with a `T` in it, so the coercion has to happen somewhere and here is
where it is tested.
"""
import hashlib
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Set

from app.core.record_db import get_record_db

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
    "dimensions",
    "total_tokens",
    "cost_usd",
    "metadata_json",
]

INT_COLUMNS = ("size_bytes", "dimensions", "total_tokens")
BOOL_COLUMNS = ("vector_indexed",)
FLOAT_COLUMNS = ("cost_usd",)

# Long enough for a signed S3 link; the column below is sized to match.
MAX_URL_LENGTH = 2048
MAX_MESSAGE_LENGTH = 1000

TABLE = "image_urls"

# One row per URL, and `image_id` indexed but not unique: the same picture may
# legitimately arrive from two different links.
#
# The indexes are their own statements, which is how PostgreSQL declares them --
# `RecordDatabase.ensure_table` splits on the semicolons and runs each in turn.
# Index names are schema-global rather than scoped to their table, so each one
# carries the table's name; both `image_urls` and `image_matches` would
# otherwise want an `idx_ingested_at`.
#
# Kept in step with scripts/postgres_init.sql by hand. That file is the
# authority and is meant to be run by an admin before the service starts; this
# copy is the safety net for a fresh install and for the test database, applied
# through RecordDatabase.ensure_table.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  url_sha256      CHAR(64)        NOT NULL,
  source_url      VARCHAR({MAX_URL_LENGTH})   NOT NULL,
  image_id        VARCHAR(128)    NOT NULL DEFAULT '',
  ingested_at     TIMESTAMP       NULL,
  status          VARCHAR(16)     NOT NULL DEFAULT '',
  message         VARCHAR({MAX_MESSAGE_LENGTH + 24})   NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)     NOT NULL DEFAULT '',
  content_sha256  VARCHAR(64)     NOT NULL DEFAULT '',
  size_bytes      BIGINT          NOT NULL DEFAULT 0,
  vector_indexed  SMALLINT        NOT NULL DEFAULT 0,
  dimensions      BIGINT          NOT NULL DEFAULT 0,
  total_tokens    BIGINT          NOT NULL DEFAULT 0,
  cost_usd        DECIMAL(16,8)   NOT NULL DEFAULT 0,
  metadata_json   TEXT            NULL,
  PRIMARY KEY (url_sha256)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image_id ON {TABLE} (image_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_status ON {TABLE} (status);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_ingested_at ON {TABLE} (ingested_at);"""

# Every column, then every column except the key updated in place. The key is
# the URL's hash and cannot change without being a different row.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(URL_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(URL_COLUMNS))}) "
    f"ON CONFLICT ({URL_COLUMNS[0]}) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in URL_COLUMNS[1:])
)

# Oldest first, as the append log read. `ingested_at` alone is second-precision
# and ties constantly inside one batch, so the key breaks the tie -- arbitrary,
# but stable, which is what pagination needs and what a tie-free ORDER BY does
# not otherwise give.
_ORDER_BY = "ORDER BY ingested_at IS NULL, ingested_at ASC, url_sha256 ASC"


def url_key(url: str) -> str:
    """Stable key for one URL.

    A hash rather than the URL itself: a 2,048-character primary key is a
    B-tree entry over the index page limit, and a fixed 64-char key can be
    joined and de-duplicated without worrying about length limits anywhere.
    """
    return hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()


def _flatten(text: str) -> str:
    """Collapse the control characters that have no business in a logged value.

    Inherited from the CSV, where a newline in a URL would split a row in two.
    A parameterised INSERT has no such hole, but the rule is kept because the
    values are read back by people and by `SELECT` in a terminal, and a message
    containing a bare CR still ruins both.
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


def _as_timestamp(value: Any) -> Optional[str]:
    """`YYYY-MM-DD HH:MM:SS`, or None.

    A `TIMESTAMP` column will not take an ISO 8601 string with a `T` and an
    offset, and the driver hands one back as a `datetime`. Both directions land
    on the same string so a row written and read back compares equal.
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


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into the table.

    Typed per column rather than passed through: this is where "the server will
    take it without complaint" is actually enforced.
    """
    row: Dict[str, Any] = {}
    for column in URL_COLUMNS:
        value = record.get(column)
        if column in INT_COLUMNS:
            row[column] = _as_int(value)
        elif column in FLOAT_COLUMNS:
            row[column] = _as_float(value)
        elif column in BOOL_COLUMNS:
            row[column] = 1 if _as_bool(value) else 0
        elif column == "ingested_at":
            row[column] = _as_timestamp(value)
        elif column == "source_url":
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column == "message":
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        else:
            row[column] = _text(value)
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a row off the wire back into typed values for the API to hand out.

    The driver returns `DECIMAL` as `Decimal` and `DATETIME` as `datetime`;
    neither survives `json.dumps`, and the response models expect a float and a
    string. Converted here rather than at the edge so every reader gets the same
    shapes.
    """
    out: Dict[str, Any] = {}
    for column in URL_COLUMNS:
        value = row.get(column)
        if column in INT_COLUMNS:
            out[column] = _as_int(value)
        elif column in FLOAT_COLUMNS:
            out[column] = float(value) if isinstance(value, Decimal) else _as_float(value)
        elif column in BOOL_COLUMNS:
            out[column] = _as_bool(value)
        elif column == "ingested_at":
            out[column] = _as_timestamp(value)
        else:
            # NULL and the empty string are the same absence to every reader
            # above this, and a None where a str is declared is a 500 from the
            # response model.
            out[column] = value or ""
    return out


class UrlRecordStore:
    """The `image_urls` table, keyed by `url_sha256`.

    No lock and no cache. Ingestion runs a batch concurrently and every method
    here is one statement against a pooled connection, so the database does the
    serialising -- which is the reason for moving off the CSV, where two threads
    appending at once could split a row down the middle.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        """The record database, resolved on first use.

        Lazy so that constructing a store -- which the service does eagerly --
        does not open a connection, and so an install with no database only
        fails at the point something actually tries to log.
        """
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Write one URL's outcome. Replaces an earlier row for the same URL."""
        url = _text(record.get("source_url"), MAX_URL_LENGTH)
        if not url:
            raise ValueError("A URL record needs a source_url")
        row = to_row({**record, "source_url": url, "url_sha256": url_key(url)})
        self.db.execute(_INSERT_SQL, [row[column] for column in URL_COLUMNS])
        return row

    def relink(self, url: str, image_id: str) -> bool:
        """Point a refused link at the image it became once a challenge let it in.

        The intake door writes the link `refused` with a blank `image_id`, but the
        vector and the scene were already stored under that id before the door
        answered. A release puts the photograph through without re-ingesting it,
        so without this the link stays blank and every lookup by link --
        the area search, `candidates.gather`, the workflow by link -- cannot find
        a photograph the corpus actually holds.

        Only a blank row is touched, and only when the vector is really there: a
        link that already resolves somewhere is not this method's to move, and
        pointing one at an id with no vector would make it look indexed when it
        is not. True when the row changed.
        """
        url = _text(url, MAX_URL_LENGTH)
        if not url or not image_id:
            return False
        changed = self.db.execute(
            f"UPDATE {TABLE} SET image_id = %s, status = 'success', vector_indexed = 1 "
            f"WHERE url_sha256 = %s AND image_id = '' "
            f"AND EXISTS (SELECT 1 FROM image_vectors WHERE doc_id = %s)",
            (image_id, url_key(url), image_id),
        )
        return bool(changed)

    def delete(self, url: str) -> bool:
        deleted = self.db.execute(
            f"DELETE FROM {TABLE} WHERE url_sha256 = %s", (url_key(url),)
        )
        return bool(deleted)

    def delete_by_image_id(self, image_id: str) -> int:
        """Drop every URL that resolved to one image, so the log cannot outlive it."""
        if not image_id:
            return 0
        return int(
            self.db.execute(f"DELETE FROM {TABLE} WHERE image_id = %s", (image_id,))
        )

    def clear(self) -> int:
        """Empty the table, and report how many rows went.

        DELETE rather than TRUNCATE, because the count is the return value and
        TRUNCATE does not report one. The table is tens of thousands of rows,
        not tens of millions, so the difference does not signify.
        """
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, url: str) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE url_sha256 = %s", (url_key(url),)
        )
        return normalise(row) if row is not None else None

    def for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every URL that resolved to one image -- the join, read the other way."""
        if not image_id:
            return []
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id = %s {_ORDER_BY}", (image_id,)
        )
        return [normalise(row) for row in rows]

    def for_images(self, image_ids: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
        """The same join for many images at once, in one query rather than N."""
        wanted = [image_id for image_id in {*image_ids} if image_id]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders}) {_ORDER_BY}",
            wanted,
        )
        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            found.setdefault(row["image_id"], []).append(normalise(row))
        return found

    def known(self, urls: Iterable[str]) -> Set[str]:
        """Which of these URLs the log has already seen, in one query rather than N.

        Only the URLs come back, not the rows: the caller is deciding whether to
        spend a model call on a link, and "have I had this one before" is a
        set-membership question. Keyed on `url_sha256` like every other lookup
        here, so the same URL submitted with a different signature on the query
        string is a different link -- which is correct, because it is a
        different URL and the log is keyed by URL.
        """
        wanted = {_text(url, MAX_URL_LENGTH) for url in urls if url}
        wanted.discard("")
        if not wanted:
            return set()
        by_key = {url_key(url): url for url in wanted}
        placeholders = ", ".join(["%s"] * len(by_key))
        rows = self.db.select(
            f"SELECT url_sha256 FROM {TABLE} WHERE url_sha256 IN ({placeholders})",
            list(by_key),
        )
        return {by_key[row["url_sha256"]] for row in rows if row.get("url_sha256") in by_key}

    def image_ids_for_urls(self, urls: Iterable[str]) -> Dict[str, str]:
        """The image each of these links was indexed as, keyed by the link.

        `known` the other way round: not "have I seen this link" but "what is it
        in the corpus". That is the lookup the area search runs, because a
        candidate arrives from `dealerhistory` as an S3 link and the vector it
        needs is filed under an `image_id`.

        **It is what keeps the search from re-embedding anything.** A link with
        a row here is already embedded, and its vector can be read straight out
        of `image_vectors`; a link with no row, or one whose ingest failed and
        left `image_id` empty, is simply absent from the answer and is reported
        as not indexed. Neither case downloads an image or calls Gemini.

        One query, keyed on `url_sha256` exactly as `known` is, so both agree
        about what one link is.
        """
        wanted = {_text(url, MAX_URL_LENGTH) for url in urls if url}
        wanted.discard("")
        if not wanted:
            return {}
        by_key = {url_key(url): url for url in wanted}
        placeholders = ", ".join(["%s"] * len(by_key))
        rows = self.db.select(
            f"SELECT url_sha256, image_id FROM {TABLE} "
            f"WHERE url_sha256 IN ({placeholders}) AND image_id <> ''",
            list(by_key),
        )
        found: Dict[str, str] = {}
        for row in rows:
            link = by_key.get(row.get("url_sha256"))
            image_id = (row.get("image_id") or "").strip()
            if link and image_id:
                found[link] = image_id
        return found

    @staticmethod
    def _where(status: Optional[str] = None, image_id: Optional[str] = None):
        """The filter shared by `all` and `count`, so the two cannot disagree.

        Both are pushed into SQL rather than applied to a full read. The CSV
        held every row in memory and filtering it in Python cost nothing; a
        table does not, and "read a million rows to show fifty" is the one
        mistake this migration exists to avoid making.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = %s")
            params.append(str(status).strip().lower())
        if image_id:
            clauses.append("image_id = %s")
            params.append(image_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        image_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where, params = self._where(status, image_id)
        sql = f"SELECT * FROM {TABLE} {where} {_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            # `LIMIT ALL` rather than omitting the clause: an offset with no
            # limit means "all the rest", and spelling it keeps this branch and
            # the one above the same shape.
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def count(self, status: Optional[str] = None, image_id: Optional[str] = None) -> int:
        where, params = self._where(status, image_id)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def totals(self) -> Dict[str, Any]:
        """How many links were submitted, and how many of them landed.

        One aggregate rather than a read-and-sum: this is the number on the
        Ingest screen and it is asked for on every page load.
        """
        row = self.db.select_one(
            f"""SELECT COUNT(*)                             AS urls,
                       COALESCE(SUM(vector_indexed), 0)     AS indexed,
                       COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0) AS failed,
                       COUNT(DISTINCT NULLIF(image_id, '')) AS images,
                       COALESCE(SUM(total_tokens), 0)       AS total_tokens,
                       COALESCE(SUM(cost_usd), 0)           AS total_cost_usd
                FROM {TABLE}"""
        ) or {}
        return {
            "urls": _as_int(row.get("urls")),
            "indexed": _as_int(row.get("indexed")),
            "failed": _as_int(row.get("failed")),
            "images": _as_int(row.get("images")),
            "total_tokens": _as_int(row.get("total_tokens")),
            "total_cost_usd": round(_as_float(row.get("total_cost_usd")), 8),
        }


_url_records: Optional[UrlRecordStore] = None


def get_url_record_store() -> UrlRecordStore:
    global _url_records
    if _url_records is None:
        _url_records = UrlRecordStore()
    return _url_records


def reset_url_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _url_records
    _url_records = None

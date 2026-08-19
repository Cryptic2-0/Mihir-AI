"""The log of every match check, one row per candidate considered.

`/main/match` writes nothing to Pinecone -- it is a read against the corpus --
so without this table a check leaves no trace at all. That is the wrong shape for
the job: "was this selfie already submitted, and what did we compare it against"
is precisely the question an auditor asks, and it is asked *after* the answer was
given.

One row per candidate rather than one per request, because the useful form is a
join:

    SELECT m.query_url, m.image_score, u.source_url
    FROM image_matches m JOIN image_urls u ON u.image_id = m.candidate_image_id
    WHERE m.is_primary = 1 AND m.image_score >= 0.90;

`match_id` groups the rows of one request; `candidate_rank` is the position
within it, 0 first (spelled out rather than `rank`, which is reserved for the
window function). A check that found nothing still writes a single row, rank
0 and no candidate, so "we looked and the corpus held nothing" is recorded rather
than inferred from an absence.

This was a CSV until now, for the same reasons and with the same rules as the URL
log -- see app/core/url_record.py, and `scripts/postgres_init.sql` for the table
and for the backfill that carries the CSV era across.

Unlike the URL log this is append-only in spirit: a check that happened cannot
un-happen, so deleting an image leaves its match history in place. Only a full
database wipe clears it.
"""
import hashlib
import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import RecordDatabaseError, get_record_db
from app.core.url_record import url_key

logger = logging.getLogger(__name__)

# Identity of the row, then of the request, then the query, then the candidate,
# then the scores, then the outcome, then what it cost.
MATCH_COLUMNS = [
    "match_row_id",
    "match_id",
    "checked_at",
    "query_image_id",
    "query_url",
    # The indexable form of `query_url`. A 2,048-character key is over the index
    # page limit, and "have I checked this exact link before" has to be one indexed
    # lookup rather than a scan -- it is asked before every single-image match,
    # to decide whether the call is worth making at all. Derived in `to_row`, so
    # it cannot drift from the URL beside it. Same hash as `image_urls`.
    "query_url_sha256",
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

# How close a candidate has to be before its URL is worth comparing at all.
#
# An image finding itself in the corpus scores exactly 1.0 -- it is the same
# vector against itself -- so "is this hit actually my own link" is only a
# meaningful question at the top of the range. Below this the answer is no
# whatever the URLs say, and asking anyway would let a stray equal URL on a 0.75
# candidate assert an identity the score flatly contradicts. 0.99 rather than 1.0
# because cosine on a re-embedded image is not bit-exact.
#
# Lives here, in the module that defines what the log holds, because both the API
# and every reader of the log need the same answer to "what counts as the image
# finding itself".
SELF_MATCH_MIN_SCORE = 0.99

# Semicolon, not comma: a field name never contains one, and splitting a
# re-read cell on "," would be ambiguous the moment one did.
LIST_SEPARATOR = "; "

TABLE = "image_matches"

# `match_id` indexed but not unique -- that is the point, it groups the rows of
# one check. `candidate_image_id` indexed because joining back to the ingested
# image is the main reason to query this table at all.
#
# The indexes are their own statements, and each carries the table's name
# because an index name is schema-global in PostgreSQL -- see the same note in
# app/core/url_record.py.
#
# Kept in step with scripts/postgres_init.sql by hand; that file is the
# authority and this copy is the safety net, applied through
# RecordDatabase.ensure_table.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  match_row_id                 CHAR(64)       NOT NULL,
  match_id                     CHAR(64)       NOT NULL DEFAULT '',
  checked_at                   TIMESTAMP      NULL,
  query_image_id               VARCHAR(128)   NOT NULL DEFAULT '',
  query_url                    VARCHAR({MAX_URL_LENGTH})  NOT NULL DEFAULT '',
  query_url_sha256             CHAR(64)       NOT NULL DEFAULT '',
  query_scene                  VARCHAR(128)   NOT NULL DEFAULT '',
  query_construction_state     VARCHAR(128)   NOT NULL DEFAULT '',
  candidate_rank               BIGINT         NOT NULL DEFAULT 0,
  is_primary                   SMALLINT       NOT NULL DEFAULT 0,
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
  primary_match_found          SMALLINT       NOT NULL DEFAULT 0,
  verdict                      VARCHAR(16)    NOT NULL DEFAULT '',
  ranked_by                    VARCHAR(16)    NOT NULL DEFAULT '',
  matched_fields               VARCHAR(512)   NOT NULL DEFAULT '',
  differing_fields             VARCHAR(512)   NOT NULL DEFAULT '',
  total_candidates             BIGINT         NOT NULL DEFAULT 0,
  total_tokens                 BIGINT         NOT NULL DEFAULT 0,
  cost_usd                     DECIMAL(16,8)  NOT NULL DEFAULT 0,
  message                      VARCHAR({MAX_MESSAGE_LENGTH + 24})  NOT NULL DEFAULT '',
  metadata_json                TEXT           NULL,
  PRIMARY KEY (match_row_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_match_id ON {TABLE} (match_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_candidate ON {TABLE} (candidate_image_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_query_image ON {TABLE} (query_image_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_query_url ON {TABLE} (query_url_sha256);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_checked_at ON {TABLE} (checked_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_verdict ON {TABLE} (verdict);"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(MATCH_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(MATCH_COLUMNS))}) "
    f"ON CONFLICT ({MATCH_COLUMNS[0]}) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in MATCH_COLUMNS[1:])
)

# Newest check first, then rank within it. Rank ascending inside a descending
# outer sort is deliberate: a check reads top-down, winner first, but the list
# of checks reads most-recent-first. `match_row_id` breaks the tie between two
# checks that landed in the same second.
_ORDER_BY = (
    "ORDER BY checked_at IS NULL, checked_at DESC, match_id ASC, "
    "candidate_rank ASC, match_row_id ASC"
)


def match_id_for(query_image_id: str, checked_at: str, query_url: str = "", nonce: Optional[str] = None) -> str:
    """Id for one check, shared by every row it wrote.

    The nonce is what keeps two checks distinct, and it is not optional in
    practice: `checked_at` is written to second precision (the column holds no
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
    """Collapse the control characters that have no business in a logged value."""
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
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes")


def _as_timestamp(value: Any) -> Optional[str]:
    """`YYYY-MM-DD HH:MM:SS`, or None -- see url_record._as_timestamp."""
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


def split_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not value:
        return []
    return [part.strip() for part in str(value).split(";") if part.strip()]


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into the table.

    Typed per column, which is where "the server will take it without complaint"
    is actually enforced. A null score is written as 0 rather than left NULL: a
    candidate with no scene vector has no scene score, the column is NOT NULL
    with a default of 0, and 0 is the honest reading of "nothing to compare".
    """
    row: Dict[str, Any] = {}
    for column in MATCH_COLUMNS:
        value = record.get(column)
        if column in INT_COLUMNS:
            row[column] = _as_int(value)
        elif column in SCORE_COLUMNS:
            # Rounded to the column's own scale, so a float the server would
            # round on insert is already the value that comes back out.
            row[column] = round(_as_float(value), 6)
        elif column in FLOAT_COLUMNS:
            row[column] = round(_as_float(value), 8)
        elif column in BOOL_COLUMNS:
            row[column] = 1 if _as_bool(value) else 0
        elif column == "checked_at":
            row[column] = _as_timestamp(value)
        elif column in ("query_url", "candidate_url"):
            row[column] = _text(value, MAX_URL_LENGTH)
        elif column == "message":
            row[column] = _text(value, MAX_MESSAGE_LENGTH)
        else:
            row[column] = _text(value)
    # Derived, never taken from the record: the key and the URL beside it have
    # to be the same string hashed, or the lookup silently stops finding rows
    # that are sitting right there. Hashed AFTER truncation, so a 3,000-character
    # URL keys on what was actually stored.
    row["query_url_sha256"] = url_key(row["query_url"]) if row["query_url"] else ""
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a row off the wire back into typed values for the API to hand out."""
    out: Dict[str, Any] = {}
    for column in MATCH_COLUMNS:
        value = row.get(column)
        if column in INT_COLUMNS:
            out[column] = _as_int(value)
        elif column in SCORE_COLUMNS + FLOAT_COLUMNS:
            out[column] = _as_float(value)
        elif column in BOOL_COLUMNS:
            out[column] = _as_bool(value)
        elif column in ("matched_fields", "differing_fields"):
            out[column] = split_list(value)
        elif column == "checked_at":
            out[column] = _as_timestamp(value)
        else:
            out[column] = value or ""
    # Derived, not stored: was this candidate the very link being checked?
    #
    # Computed on the way out rather than written on the way in, and deliberately
    # so -- it makes every row already in the table answer the question, including
    # the ones logged before anyone thought to ask it. The log is an audit record
    # and is not rewritten; this is a reading of it.
    #
    # The score is part of the test because identity is the claim: an image finding
    # itself scores 1.0, and below SELF_MATCH_MIN_SCORE the answer is no whatever
    # the URLs say. Compared on the URL and never on `candidate_image_id`, because
    # ids are content hashes -- a *different* link holding the same photograph
    # shares the id and is a genuine duplicate that must not be swallowed.
    out["same_url"] = bool(
        out.get("candidate_url")
        and out["candidate_url"].strip() == (out.get("query_url") or "").strip()
        and float(out.get("image_score") or 0.0) >= SELF_MATCH_MIN_SCORE
    )
    return out


class MatchRecordStore:
    """The `image_matches` table, keyed by `match_row_id`.

    No lock and no cache: every method is one statement against a pooled
    connection, and several requests writing at once is what the database is
    for. The CSV needed a lock precisely because it did not have one.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        """The record database, resolved on first use -- see UrlRecordStore.db."""
        if self._db is None:
            self._db = get_record_db()
        # Migration BEFORE ensure_table, and the order is not cosmetic. On a table
        # that already exists, `CREATE TABLE IF NOT EXISTS` is a no-op -- so the
        # column is never added -- and the index statements that follow it then
        # fail outright on the missing column, taking the whole store down rather
        # than leaving it merely unmigrated.
        self._ensure_query_url_key(self._db)
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    @staticmethod
    def _ensure_query_url_key(db) -> None:
        """Add `query_url_sha256` to a table that predates it, and backfill it.

        `ensure_table` only creates, so a database written before this column
        existed would keep taking inserts -- the INSERT names its columns -- and
        answer every "have I checked this link before" with nothing. That is the
        worst failure available here: it reads as "never seen it" and quietly
        pays for a reading of an image already on file.

        Runs *before* `ensure_table`, which is what makes it work at all: on an
        existing table the CREATE is a no-op, so nothing else would ever add the
        column. On a database with no table yet this does nothing and returns --
        the CREATE that follows declares the column and its index itself.

        Once per process, and cheap: two `LIMIT 0` selects that either succeed or
        do not. The backfill is one UPDATE over rows that are already there, and
        it runs before the index is created so the index is built on finished
        data.
        """
        if getattr(db, "_match_query_url_key", False):
            return
        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table to migrate. Deliberately not cached: `ensure_table` is
            # about to create it, and a later caller must still find the column
            # present rather than find this having declared victory.
            return
        try:
            db.select(f"SELECT query_url_sha256 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            try:
                db.execute(
                    f"ALTER TABLE {TABLE} "
                    f"ADD COLUMN query_url_sha256 CHAR(64) NOT NULL DEFAULT ''"
                )
                db.execute(
                    f"UPDATE {TABLE} SET "
                    f"query_url_sha256 = encode(sha256(convert_to(query_url, 'UTF8')), 'hex') "
                    f"WHERE query_url <> '' AND query_url_sha256 = ''"
                )
            except RecordDatabaseError as exc:
                # SQLite has no sha256(), so the backfill is done in Python there.
                logger.info("Backfilling %s.query_url_sha256 row by row: %s", TABLE, exc)
                try:
                    rows = db.select(
                        f"SELECT match_row_id, query_url FROM {TABLE} "
                        f"WHERE query_url <> '' AND query_url_sha256 = ''"
                    )
                    for row in rows:
                        db.execute(
                            f"UPDATE {TABLE} SET query_url_sha256 = %s WHERE match_row_id = %s",
                            (url_key(row["query_url"]), row["match_row_id"]),
                        )
                except RecordDatabaseError as inner:
                    logger.warning("Could not backfill %s: %s", TABLE, inner)
            try:
                db.execute(
                    f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_query_url "
                    f"ON {TABLE} (query_url_sha256)"
                )
            except RecordDatabaseError:
                pass  # already there, or the backend named it something else
        db._match_query_url_key = True

    # --- writing ------------------------------------------------------------

    def put_many(self, records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Write every row of one check in one statement.

        A match with 20 alternatives is one request and it should cost one round
        trip, not twenty -- which is the same reason the CSV opened the file once
        per check rather than once per candidate.
        """
        prepared = [to_row(record) for record in records]
        prepared = [row for row in prepared if row.get("match_row_id")]
        if not prepared:
            return []
        self.db.execute_many(
            _INSERT_SQL,
            [[row[column] for column in MATCH_COLUMNS] for row in prepared],
        )
        return prepared

    def put(self, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        written = self.put_many([record])
        return written[0] if written else None

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, match_row_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE match_row_id = %s", (match_row_id,)
        )
        return normalise(row) if row is not None else None

    def for_match(self, match_id: str) -> List[Dict[str, Any]]:
        """Every row of one check, in rank order."""
        if not match_id:
            return []
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE match_id = %s ORDER BY candidate_rank ASC",
            (match_id,),
        )
        return [normalise(row) for row in rows]

    def latest_for_query_url(self, url: str) -> List[Dict[str, Any]]:
        """The most recent check of this exact link, one row per candidate.

        The lookup the single-image match makes *before* it downloads anything:
        a link already checked has an answer on file, and re-deriving it costs a
        fetch, an image embed and a vision call to arrive at the same row.

        Exact, by the same hash the URL log uses -- so the same picture behind a
        re-signed S3 query string is a different link and is checked again. That
        is the honest reading: this table is keyed by URL, and a different URL is
        a different question until the bytes say otherwise.

        Empty when the link has never been checked. Rank order within the check,
        best first, which is the order `for_match` returns and the API expects.
        """
        if not url or not url.strip():
            return []
        newest = self.db.select_one(
            f"SELECT match_id FROM {TABLE} WHERE query_url_sha256 = %s "
            f"ORDER BY checked_at IS NULL, checked_at DESC, match_row_id ASC LIMIT 1",
            (url_key(url.strip()),),
        )
        if not newest or not newest.get("match_id"):
            return []
        return self.for_match(newest["match_id"])

    def for_candidate(self, image_id: str) -> List[Dict[str, Any]]:
        """Every check an ingested image was ever a candidate in."""
        if not image_id:
            return []
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE candidate_image_id = %s {_ORDER_BY}",
            (image_id,),
        )
        return [normalise(row) for row in rows]

    @staticmethod
    def _where(
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ):
        """The filter shared by `all` and `count`, so the two cannot disagree."""
        clauses: List[str] = []
        params: List[Any] = []
        if match_id:
            clauses.append("match_id = %s")
            params.append(match_id)
        if candidate_image_id:
            clauses.append("candidate_image_id = %s")
            params.append(candidate_image_id)
        if verdict:
            clauses.append("verdict = %s")
            params.append(str(verdict).strip().lower())
        if primary_only:
            clauses.append("is_primary = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> List[Dict[str, Any]]:
        where, params = self._where(match_id, candidate_image_id, verdict, primary_only)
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
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> int:
        where, params = self._where(match_id, candidate_image_id, verdict, primary_only)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def totals(self) -> Dict[str, Any]:
        """How many checks ran, and how many of them found their image.

        Usage is stamped on every row of a check, so summing all rows would
        multiply it by the number of candidates. The token and cost figures
        therefore come off one row per `match_id` -- the rank 0 row, which every
        check has -- while the counts come off all of them.
        """
        row = self.db.select_one(
            f"""SELECT COUNT(*)                                           AS rows_total,
                       COUNT(DISTINCT match_id)                           AS checks,
                       COUNT(DISTINCT CASE WHEN is_primary = 1
                                           THEN match_id END)             AS matched,
                       COALESCE(SUM(CASE WHEN candidate_image_id <> ''
                                         THEN 1 ELSE 0 END), 0)          AS candidates_considered,
                       COALESCE(SUM(CASE WHEN candidate_rank = 0
                                         THEN total_tokens ELSE 0 END), 0) AS total_tokens,
                       COALESCE(SUM(CASE WHEN candidate_rank = 0
                                         THEN cost_usd ELSE 0 END), 0)     AS total_cost_usd
                FROM {TABLE}"""
        ) or {}
        checks = _as_int(row.get("checks"))
        matched = _as_int(row.get("matched"))
        return {
            "rows": _as_int(row.get("rows_total")),
            "checks": checks,
            "matched": matched,
            "unmatched": checks - matched,
            "candidates_considered": _as_int(row.get("candidates_considered")),
            "total_tokens": _as_int(row.get("total_tokens")),
            "total_cost_usd": round(_as_float(row.get("total_cost_usd")), 8),
        }


_match_records: Optional[MatchRecordStore] = None


def get_match_record_store() -> MatchRecordStore:
    global _match_records
    if _match_records is None:
        _match_records = MatchRecordStore()
    return _match_records


def reset_match_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _match_records
    _match_records = None

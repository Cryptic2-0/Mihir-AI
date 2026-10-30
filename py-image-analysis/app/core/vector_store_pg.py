"""Every vector this service holds, in `image_vectors` in `uzi_image_analysis`.

This is the vector store. It used to be the *copy* of one: Pinecone held the
corpus the service searched and this table was written beside it so an index
deleted or a free tier lapsed did not take 59,000 images' worth of embeddings
with it. Pinecone is gone -- its index was created at 3072 dimensions against
the 1536 embedded here, and the free tier's monthly read allowance is spent --
so the copy is now the original, which it was already equipped to be: it answers
`search`, `get`, `count` and the rest, and had been serving every read.

**Where it lives.** In `uzi_image_analysis`, through `get_record_db()`, which
means it inherits that module's pooling and its error class -- and its
requirement of a server, which is why `RECORD_DB_HOST` is checked at startup in
`Settings._vector_store_is_configured`. One connection serves every table: an
ingest already holds a borrowed connection to write `image_urls`, and opening a
second pool beside it to write a vector would double the handshakes for no gain.

**The bytes.** `BYTEA`, holding the vector as little-endian float32:
`EMBEDDING_DIMENSION` is 1536, so a row is 6,144 bytes and 59,000 images are
about 350 MiB per namespace. float32 rather than float64 because the API returns
about seven significant figures and storing sixteen doubles the disk to record
noise; explicitly little-endian rather than native so a database file copied
between machines still decodes.

**Searching: through pgvector where the server has it, else a scan.** Where
the `vector` extension is installed (stage, since 2026-10-26), the store adds
an `embedding_v vector(<dimension>)` column beside the bytes, an HNSW index on
it, and fills the column for any row written without it. An unfiltered search
is then one `ORDER BY embedding_v <=> query LIMIT k` -- a few milliseconds and
a few kilobytes, where the scan pulled every vector across the VPN (about 700 MB
an upload at the 113,000 photos since 1 April). The index is approximate (HNSW);
a reused photograph sits far closer to its original than anything else does,
which is the case such an index gets right.

The setup runs once per process (`RecordDatabase.ensure_once`): every /compare
builds a store, and `ALTER TABLE` takes the table's strongest lock even when the
column is already there. Rows written without the column after that -- by the
old task finishing its job through a deploy -- are filled by the next search
once `REFILL_S` has passed.

A search with a metadata filter is answered in the database too, because
filtering after an index `LIMIT` would silently drop matches and reading the whole
namespace to filter it here moves the corpus for a handful of rows. The filter is
translated to SQL over the metadata as jsonb (`build_filter_sql`, held to
`matches_filter` row for row by tests) and only the rows that pass are read back:
up to `VECTOR_FILTER_EXACT_MAX` of them are scored exactly here -- which is what
the fraud stages' own filters (one user, one area) always are. A looser filter
walks the index with the filter applied (pgvector 0.8's iterative scan) and, if
that comes back with fewer than `top_k`, reads the matching rows in batches and
scores them exactly, so a short answer is never given for a filter that has
`top_k` matches. `scripts/measure_vector_recall.py` measures what the index misses.

The scan answers when the extension is missing or the column is another width,
when a filter has no exact SQL form (a boolean or null operand, a list value, an
ordered comparison on a string), and when the SQL filter fails -- one row whose
metadata is not JSON fails the cast for the statement, and the SQL filter is then
not tried again for `FILTER_RETRY_S`. The scan reads the namespace in
batches of `VECTOR_SCAN_BATCH` and takes the dot product of each against the
query in numpy. Every stored vector is unit length (`_l2_normalize` in
app/core/gemini_client.py), so that dot product IS the cosine similarity, and
the answer is exact.
"""
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from app.config import get_settings
from app.core.record_db import get_record_db
from app.core.vector_store import SearchHit, VectorStore, VectorStoreError

logger = logging.getLogger(__name__)

__all__ = [
    "PgVectorStore",
    "TABLE",
    "CREATE_TABLE_SQL",
    "encode_vector",
    "decode_vector",
    "matches_filter",
    "validate_filter",
    "build_filter_sql",
]

TABLE = "image_vectors"

# Little-endian float32. Fixed rather than native so a dump restored on another
# machine decodes to the same numbers.
_DTYPE = "<f4"
_BYTES_PER_VALUE = 4

# Inherited from Pinecone, which these columns were sized against while it was
# the primary. Kept because the ids and namespaces in use are far below them
# and a VARCHAR ceiling that has never been reached is not worth a migration
# to widen.
MAX_ID_LENGTH = 128
MAX_NAMESPACE_LENGTH = 64

# One row per vector, keyed by namespace AND id. There is one live namespace now
# -- the image corpus -- and the key stays composite anyway, because the retired
# `scene` namespace still has rows under the same `image_id`s until
# `scripts/drop_scene_vectors.py` is run. `VECTOR_NAMESPACE` is the empty string
# by default, which is a legal value for the key and is why the column defaults
# to '' rather than being nullable -- NULL would not be equal to NULL in a
# primary key.
#
# `doc_id` is indexed on its own for the cross-namespace question ("everything
# stored about this image"), which the composite key cannot answer with the
# namespace unknown.
#
# Kept in step with scripts/postgres_init.sql by hand; tests/test_record_db.py
# fails when the two drift.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  namespace       VARCHAR({MAX_NAMESPACE_LENGTH})     NOT NULL DEFAULT '',
  doc_id          VARCHAR({MAX_ID_LENGTH})    NOT NULL,
  dimension       BIGINT          NOT NULL DEFAULT 0,
  embedding       BYTEA           NOT NULL,
  metadata_json   TEXT            NULL,
  updated_at      TIMESTAMP       NULL,
  PRIMARY KEY (namespace, doc_id)
);
CREATE INDEX IF NOT EXISTS image_vectors_idx_doc_id ON {TABLE} (doc_id);
CREATE INDEX IF NOT EXISTS image_vectors_idx_updated_at ON {TABLE} (updated_at);
"""

_INSERT_SQL = f"""\
INSERT INTO {TABLE} (namespace, doc_id, dimension, embedding, metadata_json, updated_at)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (namespace, doc_id) DO UPDATE SET
  dimension = EXCLUDED.dimension,
  embedding = EXCLUDED.embedding,
  metadata_json = EXCLUDED.metadata_json,
  updated_at = EXCLUDED.updated_at
"""

# The same, writing the pgvector column too. `{vector}` is the extension's
# schema-qualified type: the test schema's search path does not include `public`.
_INSERT_INDEXED_SQL = f"""\
INSERT INTO {TABLE} (namespace, doc_id, dimension, embedding, embedding_v, metadata_json, updated_at)
VALUES (%s, %s, %s, %s, %s::{{vector}}, %s, %s)
ON CONFLICT (namespace, doc_id) DO UPDATE SET
  dimension = EXCLUDED.dimension,
  embedding = EXCLUDED.embedding,
  embedding_v = EXCLUDED.embedding_v,
  metadata_json = EXCLUDED.metadata_json,
  updated_at = EXCLUDED.updated_at
"""

# The pgvector column and its index. Added by the store rather than written into
# CREATE_TABLE_SQL, so a server without the extension still gets a working table.
INDEX_COLUMN = "embedding_v"
_INDEX_NAME = f"{TABLE}_idx_{INDEX_COLUMN}"
# pgvector's HNSW search returns at most `hnsw.ef_search` rows (40 by default);
# a search asking for more raises it for that one query, up to pgvector's ceiling.
_EF_SEARCH_DEFAULT = 40
_EF_SEARCH_MAX = 1000
# The planner prices a scan by the pages it reads, not by the 1,536-dimension
# distance it works out for every row, so it keeps choosing scan-and-sort long
# after the index is faster: stage at 10,500 rows, 36-80 ms against 1.4-2.1 ms.
# Switched off for the one query, in its own transaction, with ef_search.
_PLAN_SQL = ("SELECT set_config('enable_seqscan', 'off', true), "
             "set_config('enable_bitmapscan', 'off', true), "
             "set_config('enable_sort', 'off', true), set_config('hnsw.ef_search', %s, true)")
# pgvector 0.8 on. HNSW gathers `ef_search` candidates and then drops the rows the
# query cannot return -- a deleted or updated row's entry stays until vacuum -- so
# without this a search returns fewer than it asked for. Relaxed order is sorted
# back in Python.
_ITERATIVE_SQL = ", set_config('hnsw.iterative_scan', 'relaxed_order', true)"
# A filtered walk of the index, which may have to pass over many entries to find
# `k` that satisfy the filter: allowed this many (the default is 20,000).
_MAX_SCAN_SQL = ", set_config('hnsw.max_scan_tuples', %s, true)"
# The filter reads the metadata as jsonb, parsed once per row. A row whose text is
# not JSON fails that cast and so the whole statement; searches then use the scan
# (which skips such a row) and do not try the SQL filter again for this long.
FILTER_RETRY_S = 300.0
_SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
# How long a process searches before it looks again for rows written without the
# column. One query that finds nothing, the rest of the time.
REFILL_S = 300.0


def vector_literal(values: Sequence[float]) -> str:
    """A vector as pgvector's text form, `[0.1,0.2,...]`."""
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


class _Index:
    """pgvector as one process set it up: the extension's schema, whether it can
    scan iteratively (0.8 on), and when the column was last filled for rows
    written without it (never, at first)."""

    def __init__(self, schema: str, iterative: bool = False):
        self.schema = schema
        self.iterative = iterative
        self.filled_at = float("-inf")


def _version(text) -> Tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", str(text or ""))[:2])


# --- the bytes ----------------------------------------------------------------


def encode_vector(values: Sequence[float]) -> bytes:
    """A vector as the bytes that go in the column."""
    import numpy

    return numpy.asarray(values, dtype=_DTYPE).tobytes()


def decode_vector(blob: Any) -> List[float]:
    """The column's bytes back as a list of floats.

    psycopg hands `BYTEA` back as `bytes`, SQLite hands a `BLOB` back as `bytes`
    too, but a `memoryview` arrives from psycopg's binary path and from
    `sqlite3`'s blob API, so both are accepted.
    """
    import numpy

    if blob is None:
        return []
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    return [float(value) for value in numpy.frombuffer(blob, dtype=_DTYPE)]


def _as_matrix(blobs: Iterable[Any], dimension: int):
    """Many rows' bytes as one (n, dimension) float32 array.

    Concatenated and reshaped in one go rather than stacked row by row: the
    whole point of scanning in batches is that the arithmetic happens on a
    matrix, and building that matrix a row at a time gives most of the saving
    back.
    """
    import numpy

    joined = b"".join(
        blob.tobytes() if isinstance(blob, memoryview) else bytes(blob) for blob in blobs
    )
    return numpy.frombuffer(joined, dtype=_DTYPE).reshape(-1, dimension)


# --- metadata filters ---------------------------------------------------------

# The subset of Pinecone's filter language this backend implements. Anything
# outside it is refused rather than ignored -- see `matches_filter`.
_OPERATORS = ("$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin", "$exists")


def _compare(value: Any, operator: str, operand: Any) -> bool:
    if operator == "$exists":
        return (value is not None) == bool(operand)
    if operator == "$in":
        return value in (operand if isinstance(operand, (list, tuple)) else [operand])
    if operator == "$nin":
        return value not in (operand if isinstance(operand, (list, tuple)) else [operand])
    if operator == "$eq":
        return value == operand
    if operator == "$ne":
        return value != operand
    # The ordered comparisons are the only ones that can raise on mismatched
    # types (`None > 1`), and a row whose field is missing or is the wrong type
    # simply does not match rather than failing the whole search.
    try:
        if operator == "$gt":
            return value > operand
        if operator == "$gte":
            return value >= operand
        if operator == "$lt":
            return value < operand
        if operator == "$lte":
            return value <= operand
    except TypeError:
        return False
    return False


def matches_filter(metadata: Optional[Dict[str, Any]], filter_metadata: Optional[Dict[str, Any]]) -> bool:
    """Whether one row's metadata satisfies a filter.

    Implicit AND across keys, and either a bare value (equality) or a single
    operator object per key -- which is every filter this codebase's callers
    build. The shape is Pinecone's, which is what those callers and
    `app/core/geo.py` were written against and what they still produce.

    An operator outside `_OPERATORS`, and `$and`/`$or`, raise. That is
    deliberate and it is the important line in this module: a filter narrows a
    fraud search, so a filter this backend does not understand must not be
    quietly dropped. Returning the unfiltered corpus would answer "no match
    found" against a candidate set the caller never asked for, and the caller
    would have no way to tell.
    """
    if not filter_metadata:
        return True
    fields = metadata or {}
    for key, condition in filter_metadata.items():
        if key.startswith("$"):
            raise VectorStoreError(
                f"The vector store does not implement the '{key}' filter. "
                "Use flat field conditions."
            )
        value = fields.get(key)
        if isinstance(condition, dict):
            for operator, operand in condition.items():
                if operator not in _OPERATORS:
                    raise VectorStoreError(
                        f"The vector store does not implement the '{operator}' "
                        f"filter operator (on field '{key}')."
                    )
                if not _compare(value, operator, operand):
                    return False
        elif value != condition:
            return False
    return True


def validate_filter(filter_metadata: Optional[Dict[str, Any]]) -> None:
    """Raise `VectorStoreError` for any key or operator this backend does not implement.

    `matches_filter` refuses these too, but only when it reaches them: a row that
    fails an earlier condition returns False first, so a filter with an unsupported
    operator in a later key was refused or silently answered "nothing" depending on
    the data. Checked once, up front, before any search runs.
    """
    for key, condition in (filter_metadata or {}).items():
        if key.startswith("$"):
            raise VectorStoreError(
                f"The vector store does not implement the '{key}' filter. "
                "Use flat field conditions."
            )
        if isinstance(condition, dict):
            for operator in condition:
                if operator not in _OPERATORS:
                    raise VectorStoreError(
                        f"The vector store does not implement the '{operator}' "
                        f"filter operator (on field '{key}')."
                    )


# Past 2**53 an integer is no longer a float8 exactly, so SQL's comparison and
# Python's can disagree; past float range, float() itself raises.
_EXACT_INT = 2 ** 53
# More listed values than this go to the scan rather than into one statement.
_LIST_MAX = 1000


def _clean_text(value: str) -> bool:
    """Text jsonb can hold: no NUL and no lone surrogate. jsonb refuses both, and
    a console filter carrying one must not fail the statement (review, 2026-10-30)."""
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _scalar(value: Any) -> bool:
    """A string or a finite number: the values SQL and Python compare identically."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    if isinstance(value, int):
        return abs(value) <= _EXACT_INT
    return isinstance(value, str) and _clean_text(value)


def _number(value: Any) -> bool:
    return _scalar(value) and not isinstance(value, str)


def _exact(value: Any) -> bool:
    """A scalar SQL equality agrees with Python's on.

    Python says `True == 1` and `False == 0`; jsonb keeps a boolean and a number
    apart. So 0 and 1 are not translated for equality, and a filter on them reads
    the rows here instead.
    """
    return _scalar(value) and not (_number(value) and value in (0, 1))


def build_filter_sql(filter_metadata: Optional[Dict[str, Any]],
                     document: str = "j.m") -> Optional[Tuple[str, List[Any]]]:
    """A metadata filter as a SQL condition over a jsonb `document`, or None.

    Returns `(sql, params)` meaning exactly what `matches_filter` means, for the
    filters it can say that about: equality, `$ne`, `$in`, `$nin` and `$exists` on
    strings and finite numbers, and the ordered comparisons on numbers. Anything
    else -- a boolean or null operand, a list or object value, an ordered
    comparison on a string (SQL orders strings by collation, Python by code point),
    equality with 0 or 1 (Python's `True == 1`) -- returns None, and the caller
    reads the rows and filters them here instead.
    A filter is never approximated: it is translated exactly or not at all.

    Field names travel as parameters. A value that is missing, or of another type
    than the operand, does not match, as in `matches_filter`: the ordered
    comparisons read a number only after checking the field is one, in a CASE
    because PostgreSQL does not promise to evaluate `AND` left to right.
    """
    validate_filter(filter_metadata)
    if any(not _clean_text(str(key)) for key in (filter_metadata or {})):
        return None
    clauses: List[str] = []
    params: List[Any] = []
    field = f"({document} -> %s)"

    def equals(key: str, operand: Any) -> bool:
        if not _exact(operand):
            return False
        clauses.append(f"{field} = %s::jsonb")
        params.extend([key, json.dumps(operand)])
        return True

    def listed(key: str, operand: Any) -> Optional[str]:
        items = list(operand) if isinstance(operand, (list, tuple)) else [operand]
        if len(items) > _LIST_MAX or not all(_exact(item) for item in items):
            return None
        if not items:
            return "FALSE"
        params.append(key)
        params.extend(json.dumps(item) for item in items)
        return f"{field} IN ({', '.join(['%s::jsonb'] * len(items))})"

    for key, condition in (filter_metadata or {}).items():
        if not isinstance(condition, dict):
            if not equals(key, condition):
                return None
            continue
        for operator, operand in condition.items():
            if operator == "$eq":
                if not equals(key, operand):
                    return None
            elif operator == "$ne":
                if not _exact(operand):
                    return None
                clauses.append(f"{field} IS DISTINCT FROM %s::jsonb")
                params.extend([key, json.dumps(operand)])
            elif operator in ("$gt", "$gte", "$lt", "$lte"):
                if not _number(operand):
                    return None
                sign = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}[operator]
                # A boolean compares as 0 or 1, as it does in Python.
                clauses.append(
                    f"(CASE jsonb_typeof({document} -> %s) "
                    f"WHEN 'number' THEN ({document} ->> %s)::float8 "
                    f"WHEN 'boolean' THEN (CASE WHEN ({document} ->> %s) = 'true' "
                    f"THEN 1.0 ELSE 0.0 END) END) {sign} %s")
                params.extend([key, key, key, float(operand)])
            elif operator in ("$in", "$nin"):
                clause = listed(key, operand)
                if clause is None:
                    return None
                clauses.append(clause if operator == "$in"
                               else f"NOT COALESCE({clause}, FALSE)")
            elif operator == "$exists":
                present = f"COALESCE(jsonb_typeof({document} -> %s), 'null') <> 'null'"
                clauses.append(present if operand else f"NOT ({present})")
                params.append(key)
            else:  # unreachable after validate_filter
                return None
    return (" AND ".join(clauses) if clauses else "TRUE"), params


# SQLSTATEs that mean a stored row cannot be read as jsonb (or a number in it
# overflows): a fault in the data, which will fail every filtered statement until
# the row is fixed. Anything else -- a lost connection, a timeout -- is a moment.
_DATA_ERRORS = {"22P02", "22P05", "22003", "22023"}


def _is_data_error(exc: BaseException) -> bool:
    seen = 0
    while exc is not None and seen < 5:
        if getattr(exc, "sqlstate", None) in _DATA_ERRORS:
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


# --- the store ----------------------------------------------------------------


class PgVectorStore(VectorStore):
    """`image_vectors`, as a `VectorStore`.

    One instance per namespace: the image store and the retired scene store
    are two objects over one table, told apart by the `namespace` column.
    """

    def __init__(self, namespace: Optional[str] = None, database=None, settings=None,
                 use_pgvector: Optional[bool] = None):
        self.settings = settings or get_settings()
        self.namespace = self.settings.vector_namespace if namespace is None else namespace
        if len(self.namespace) > MAX_NAMESPACE_LENGTH:
            raise VectorStoreError(
                f"Namespace '{self.namespace}' is longer than {MAX_NAMESPACE_LENGTH} characters"
            )
        self.dimension = self.settings.embedding_dimension
        self.batch_size = max(1, int(self.settings.vector_scan_batch))
        self._db = database
        self._ensured = False
        # None: pgvector wherever the server has it. False: always scan.
        self._use_pgvector = use_pgvector
        # The process's pgvector setup on this table, or None to scan.
        self._index: Optional[_Index] = None
        self.refill_s = REFILL_S
        # Monotonic time before which the SQL filter is not tried (it failed).
        self._filter_blocked_until = float("-inf")

    @property
    def db(self):
        """The record database, resolved late and its table created once.

        Late because constructing a store must not open a connection: `_build`
        in app/core/vector_store.py runs at import-time reach, and a process
        that never searches -- a `--help`, a config dump -- should not have
        opened the record database to find that out.
        """
        if self._db is None:
            self._db = get_record_db()
        if not self._ensured:
            self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
            self._ensured = True
            if self._use_pgvector is not False:
                try:
                    self._index = self._db.ensure_once(
                        f"{TABLE}.{INDEX_COLUMN}.{self.dimension}",
                        lambda: self._set_up_index(self._db))
                except Exception as exc:  # noqa: BLE001 -- a scan is slower, never wrong
                    # Not kept: the next store tries again.
                    logger.warning("pgvector could not be set up on %s; searching by scan: %s",
                                   TABLE, exc)
        return self._db

    @property
    def indexed(self) -> bool:
        """Whether unfiltered searches go through the pgvector index."""
        self.db
        return self._index is not None

    def _set_up_index(self, db) -> Optional[_Index]:
        """The pgvector column and its index, each made only if missing. None to
        search by scan: no extension, or a column of another width."""
        found = db.select(
            "SELECT n.nspname AS schema, e.extversion AS version FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector'", ())
        schema, version = (found[0]["schema"], found[0]["version"]) if found else (None, None)
        if not schema:
            return None
        if not _SCHEMA_NAME.match(str(schema)):
            logger.warning("pgvector lives in schema %r, which is not quoted here; "
                           "searching by scan", schema)
            return None
        width_sql = ("SELECT atttypmod FROM pg_attribute WHERE attrelid = %s::regclass "
                     "AND attname = %s AND NOT attisdropped")
        width = db.scalar(width_sql, (TABLE, INDEX_COLUMN), None)
        if width is None:
            db.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {INDEX_COLUMN} "
                       f"{schema}.vector({self.dimension})")
            width = db.scalar(width_sql, (TABLE, INDEX_COLUMN), None)
        if width is None or int(width) != self.dimension:
            logger.warning("The %s column holds %s dimensions and this store %s; "
                           "searching by scan", INDEX_COLUMN, width, self.dimension)
            return None
        if not db.scalar("SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                         "WHERE i.indrelid = %s::regclass AND c.relname = %s",
                         (TABLE, _INDEX_NAME), 0):
            db.execute(f"CREATE INDEX IF NOT EXISTS {_INDEX_NAME} ON {TABLE} "
                       f"USING hnsw ({INDEX_COLUMN} {schema}.vector_cosine_ops)")
        return _Index(str(schema), iterative=_version(version) >= (0, 8))

    def _refill_if_due(self) -> None:
        """Fill the column for rows written without it, at most every `refill_s`.
        A failure is reported and the search goes on: those rows wait for the next."""
        index = self._index
        if time.monotonic() - index.filled_at < self.refill_s:
            return
        index.filled_at = time.monotonic()  # first, so a concurrent search skips it
        try:
            self._backfill(self.db, index.schema)
        except Exception as exc:  # noqa: BLE001 -- see the docstring
            logger.warning("Could not fill %s for rows written without it: %s", INDEX_COLUMN, exc)

    def _backfill(self, db, schema: str) -> None:
        """Fill the column for rows written without it: by code from before
        pgvector, by the old task through a deploy, or by a store that was scanning."""
        select = (f"SELECT namespace, doc_id, embedding FROM {TABLE} "
                  f"WHERE {INDEX_COLUMN} IS NULL AND dimension = %s LIMIT %s")
        update = (f"UPDATE {TABLE} SET {INDEX_COLUMN} = %s::{schema}.vector "
                  "WHERE namespace = %s AND doc_id = %s")
        filled = 0
        while True:
            rows = db.select(select, (self.dimension, self.batch_size))
            if not rows:
                break
            db.execute_many(update, [(vector_literal(decode_vector(row["embedding"])),
                                      row["namespace"], row["doc_id"]) for row in rows])
            filled += len(rows)
            if len(rows) < self.batch_size:
                break
        if filled:
            logger.info("Filled %s for %d vector(s) written without it", INDEX_COLUMN, filled)

    # --- writing -------------------------------------------------------------

    def upsert(self, ids, embeddings, metadatas=None):
        ids = list(ids)
        embeddings = list(embeddings)
        if len(ids) != len(embeddings):
            raise VectorStoreError(
                f"{len(ids)} ids against {len(embeddings)} embeddings; they must pair up"
            )
        metadatas = list(metadatas) if metadatas is not None else [{} for _ in ids]

        db = self.db  # first: it decides whether the index column is written
        schema = self._index.schema if self._index else None
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows: List[Tuple[Any, ...]] = []
        for doc_id, embedding, metadata in zip(ids, embeddings, metadatas):
            values = list(embedding)
            if len(values) != self.dimension:
                raise VectorStoreError(
                    f"Vector for '{doc_id}' has {len(values)} dimensions, but this "
                    f"store is configured for {self.dimension}. A change to "
                    "EMBEDDING_DIMENSION invalidates every stored vector."
                )
            if len(str(doc_id)) > MAX_ID_LENGTH:
                raise VectorStoreError(
                    f"Vector id '{doc_id}' is longer than {MAX_ID_LENGTH} characters"
                )
            indexed = (vector_literal(values),) if schema else ()
            rows.append(
                (
                    self.namespace,
                    str(doc_id),
                    self.dimension,
                    encode_vector(values),
                    *indexed,
                    json.dumps(dict(metadata or {}), ensure_ascii=False, default=str),
                    now,
                )
            )
        sql = _INSERT_INDEXED_SQL.format(vector=f"{schema}.vector") if schema else _INSERT_SQL
        db.execute_many(sql, rows)

    def delete(self, ids):
        ids = [str(doc_id) for doc_id in ids]
        if not ids:
            return
        placeholders = ", ".join(["%s"] * len(ids))
        self.db.execute(
            f"DELETE FROM {TABLE} WHERE namespace = %s AND doc_id IN ({placeholders})",
            [self.namespace, *ids],
        )

    def clear(self):
        """Every vector in this namespace, and only this namespace.

        Scoped to the namespace rather than truncating the table: the image
        store and the scene store share it, and `POST /main/clear` empties both
        by calling this on each -- one of them wiping the other's rows first
        would make the second call a no-op that reported success.
        """
        self.db.execute(f"DELETE FROM {TABLE} WHERE namespace = %s", [self.namespace])

    # --- reading -------------------------------------------------------------

    def get(self, doc_id):
        row = self.db.select_one(
            f"SELECT metadata_json FROM {TABLE} WHERE namespace = %s AND doc_id = %s",
            [self.namespace, str(doc_id)],
        )
        if row is None:
            return None
        return _metadata_of(row) or {}

    def exists(self, doc_id):
        return self.get(doc_id) is not None

    def count(self):
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} WHERE namespace = %s",
                [self.namespace],
                default=0,
            )
        )

    def get_vector(self, doc_id) -> Optional[List[float]]:
        """The stored vector itself. Not part of `VectorStore`.

        Nothing in the service needs one stored vector by id -- the comparison
        path reads them in bulk through `get_vectors` -- so the `VectorStore`
        interface does not carry it. It stays as the one-id form of that call.
        """
        row = self.db.select_one(
            f"SELECT embedding FROM {TABLE} WHERE namespace = %s AND doc_id = %s",
            [self.namespace, str(doc_id)],
        )
        return None if row is None else decode_vector(row.get("embedding"))

    def get_vectors(self, doc_ids: Iterable[Any]) -> Dict[str, List[float]]:
        """Many stored vectors at once, keyed by id. Not part of `VectorStore`.

        The batch form of `get_vector`, and it exists for the area search, which
        needs the vector of every candidate inside a geofence and would
        otherwise make one round trip per candidate to fetch rows it could have
        asked for in a single `IN (...)`.

        **This is the read that means nothing is re-embedded.** The vectors are
        already here -- they were written when the image was ingested -- so a
        search over images the corpus already holds costs one query against
        PostgreSQL and no call to Gemini at all. An id with no row is simply
        absent from the answer; that is an image nobody has indexed, and the
        caller reports it as such rather than paying to embed it.

        Chunked because an `IN (...)` list is not free to plan and a run could
        hand this several hundred ids at once.
        """
        wanted: List[str] = []
        seen = set()
        for doc_id in doc_ids:
            key = str(doc_id).strip()
            if not key or key in seen:
                continue
            seen.add(key)
            wanted.append(key)
        if not wanted:
            return {}

        found: Dict[str, List[float]] = {}
        chunk = max(1, self.batch_size)
        for start in range(0, len(wanted), chunk):
            batch = wanted[start:start + chunk]
            placeholders = ", ".join(["%s"] * len(batch))
            rows = self.db.select(
                f"SELECT doc_id, embedding FROM {TABLE} "
                f"WHERE namespace = %s AND dimension = %s AND doc_id IN ({placeholders})",
                [self.namespace, self.dimension, *batch],
            )
            for row in rows:
                found[str(row["doc_id"])] = decode_vector(row.get("embedding"))
        return found

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        """Nearest neighbours: through the pgvector index when unfiltered and
        available; with a filter, in SQL -- exact up to `vector_filter_exact_max`
        matches, approximate past it (the index walked with the filter applied,
        as unfiltered searches are approximate) -- else by scanning the namespace
        (see the module docstring and `_search_filtered`).

        Returns `(id, score, metadata)` triples with the score as cosine
        similarity clamped to [0, 1] -- the scale the fraud thresholds in
        `Settings` are written against.
        """
        import numpy

        query = numpy.asarray(list(query_embedding), dtype=_DTYPE)
        if query.size != self.dimension:
            raise VectorStoreError(
                f"Query vector has {query.size} dimensions, but this store holds "
                f"{self.dimension}-dimensional vectors."
            )
        norm = float(numpy.linalg.norm(query))
        if norm == 0.0:
            # A zero vector is equidistant from everything; there is no ranking
            # to return and dividing by the norm would produce NaNs.
            return []
        query = query / norm

        top_k = max(0, int(top_k))
        if top_k == 0:
            return []
        validate_filter(filter_metadata)
        if not filter_metadata and self.indexed:
            return self._search_indexed([float(value) for value in query], top_k)
        if filter_metadata:
            hits = self._search_filtered(query, top_k, filter_metadata)
            if hits is not None:
                return hits

        return self._search_scan_only(query, top_k, filter_metadata)

    def _search_scan_only(self, query, top_k: int,
                          filter_metadata: Optional[Dict[str, Any]]) -> List[SearchHit]:
        """The exact answer: every row of the namespace read and scored here. The
        definition the indexed and the SQL-filtered searches are held to."""
        import numpy

        query = numpy.asarray(list(query), dtype=_DTYPE)
        norm = float(numpy.linalg.norm(query))
        query = query / norm if norm else query
        best: List[SearchHit] = []
        for batch in self._scan():
            best = self._rank_rows(batch, query, top_k, filter_metadata, best)
        return sorted(best, key=lambda hit: -hit[1])[:top_k]

    def _rank_rows(self, rows: List[Dict[str, Any]], query, top_k: int,
                   filter_metadata: Optional[Dict[str, Any]],
                   best: List[SearchHit]) -> List[SearchHit]:
        """Score one batch of rows against the query and merge its best into `best`.

        Rows are checked against the filter here too, whether or not SQL already
        applied it: the check is cheap, and it is what makes the scan's answer the
        definition the SQL filter is held to.
        """
        import numpy

        kept = [row for row in rows if matches_filter(_metadata_of(row), filter_metadata)]
        if not kept:
            return best
        matrix = _as_matrix((row["embedding"] for row in kept), self.dimension)
        # Stored vectors are already unit length, but a norm of zero would
        # divide to NaN and a NaN sorts unpredictably, so guard rather than
        # trust. `where=` leaves the zero rows at zero, which scores them
        # last, which is where a vector of no direction belongs.
        norms = numpy.linalg.norm(matrix, axis=1)
        scores = matrix @ query
        scores = numpy.divide(scores, norms, out=numpy.zeros_like(scores), where=norms > 0)

        # Only this batch's own best `top_k` can survive the merge, so the
        # partition keeps the sort off the other 1,990 rows.
        if scores.size > top_k:
            candidates = numpy.argpartition(-scores, top_k - 1)[:top_k]
        else:
            candidates = range(scores.size)
        for position in candidates:
            row = kept[int(position)]
            score = max(0.0, min(1.0, float(scores[int(position)])))
            best.append((row["doc_id"], score, _metadata_of(row)))

        if len(best) > top_k * 4:
            best = sorted(best, key=lambda hit: -hit[1])[:top_k]
        return best

    def _search_filtered(self, query, top_k: int,
                         filter_metadata: Dict[str, Any]) -> Optional[List[SearchHit]]:
        """A filtered search answered in the database, or None to scan instead.

        The filter runs in SQL, so only the rows that pass cross the wire. Their
        ids are counted first -- no embeddings -- and up to
        `vector_filter_exact_max` of them are then read and scored exactly. Past
        that the filter is loose enough that the index is the faster way: it is
        walked with the filter applied (an iterative scan, pgvector 0.8 on). That
        answer is APPROXIMATE, as an unfiltered indexed search is: the index can
        pass over a true neighbour. If the walk returns fewer than `top_k`, or
        fails, the matching rows are read in batches and scored exactly, so a
        short answer is never returned for a filter that has `top_k` matches.

        None, leaving the scan to answer, when the filter has no exact SQL form
        (see `build_filter_sql`) or a statement fails. Only a failure of the data
        -- a row the database cannot read as jsonb -- stops the SQL filter for
        `FILTER_RETRY_S`; a dropped connection or a timeout does not, so one bad
        moment does not send every filtered search to the scan for five minutes.
        """
        compiled = build_filter_sql(filter_metadata)
        if compiled is None or time.monotonic() < self._filter_blocked_until:
            return None
        where, params = compiled
        cap = max(1, int(self.settings.vector_filter_exact_max))
        try:
            ids = self._filtered_ids(where, params, limit=cap + 1)
            if len(ids) <= cap:
                return self._best_of(self._rows_by_id(ids), query, top_k, filter_metadata)
            if self.indexed and self._index.iterative:
                try:
                    hits = self._search_indexed_filtered(
                        [float(value) for value in query], top_k, where, params)
                except Exception as exc:  # noqa: BLE001 -- the exact pass answers instead
                    logger.warning("The filtered index walk failed (%s); scoring the matches "
                                   "exactly instead", exc)
                    hits = []
                # Checked again here, as the exact path checks every row: a clause
                # looser than the filter cannot leak a row into the answer.
                hits = [hit for hit in hits if matches_filter(hit[2], filter_metadata)]
                if len(hits) >= top_k:
                    return hits[:top_k]
            return self.search_filtered_exact(query, top_k, filter_metadata)
        except Exception as exc:  # noqa: BLE001 -- the scan answers instead, slower and never wrong
            if _is_data_error(exc):
                self._filter_blocked_until = time.monotonic() + FILTER_RETRY_S
                logger.warning("The vector filter could not run in SQL (%s); scanning, and not "
                               "trying again for %.0f s", exc, FILTER_RETRY_S)
            else:
                logger.warning("The vector filter could not run in SQL this time (%s); "
                               "scanning", exc)
            return None

    def search_filtered_exact(self, query, top_k: int,
                              filter_metadata: Dict[str, Any]) -> List[SearchHit]:
        """Every row that passes the SQL filter, read in batches and scored exactly.

        The answer the index walk is measured against (`scripts/measure_vector_recall.py`)
        and what a walk that came back short is finished with. `query` is a unit
        vector as `search` prepares it. Raises where `_search_filtered` would fall
        back: a filter with no SQL form, or a statement that fails.
        """
        compiled = build_filter_sql(filter_metadata)
        if compiled is None:
            raise VectorStoreError("This filter has no exact SQL form; use search()")
        where, params = compiled
        best: List[SearchHit] = []
        cursor = ""
        while True:
            batch = self._filtered_rows(where, params, cursor=cursor, limit=self.batch_size)
            best = self._rank_rows(batch, query, top_k, filter_metadata, best)
            if len(batch) < self.batch_size:
                return sorted(best, key=lambda hit: -hit[1])[:top_k]
            cursor = batch[-1]["doc_id"]

    def _best_of(self, rows: List[Dict[str, Any]], query, top_k: int,
                 filter_metadata: Optional[Dict[str, Any]]) -> List[SearchHit]:
        best = self._rank_rows(rows, query, top_k, filter_metadata, [])
        return sorted(best, key=lambda hit: -hit[1])[:top_k]

    def _filtered_ids(self, where: str, params: List[Any], *, limit: int) -> List[str]:
        """Up to `limit` ids that satisfy the compiled filter: what tells a narrow
        filter from a loose one, without reading a single embedding."""
        rows = self.db.select(
            f"SELECT t.doc_id FROM {TABLE} t, "
            "LATERAL (SELECT NULLIF(t.metadata_json, '')::jsonb AS m OFFSET 0) j "
            f"WHERE t.namespace = %s AND t.dimension = %s AND {where} LIMIT %s",
            [self.namespace, self.dimension, *params, limit],
        )
        return [row["doc_id"] for row in rows]

    def _rows_by_id(self, ids: List[str]) -> List[Dict[str, Any]]:
        if not ids:
            return []
        return self.db.select(
            f"SELECT doc_id, embedding, metadata_json FROM {TABLE} "
            "WHERE namespace = %s AND dimension = %s AND doc_id = ANY(%s)",
            [self.namespace, self.dimension, list(ids)],
        )

    def _filtered_rows(self, where: str, params: List[Any], *, cursor: str,
                       limit: int) -> List[Dict[str, Any]]:
        """Up to `limit` rows after `cursor` (by `doc_id`) that satisfy the compiled filter."""
        return self.db.select(
            f"SELECT t.doc_id, t.embedding, t.metadata_json FROM {TABLE} t, "
            "LATERAL (SELECT NULLIF(t.metadata_json, '')::jsonb AS m OFFSET 0) j "
            f"WHERE t.namespace = %s AND t.dimension = %s AND t.doc_id > %s AND {where} "
            "ORDER BY t.doc_id LIMIT %s",
            [self.namespace, self.dimension, cursor, *params, limit],
        )

    def _search_indexed_filtered(self, query: List[float], top_k: int, where: str,
                                 params: List[Any]) -> List[SearchHit]:
        """The index walked with the filter applied, pgvector 0.8's iterative scan.

        `OFFSET 0` keeps the metadata parse a per-row step beside the index scan, so
        the planner still orders by the index and the filter is checked on each entry
        the scan hands up; the iterative scan keeps handing them up until `top_k`
        have passed or `hnsw.max_scan_tuples` entries have been visited.
        """
        self._refill_if_due()
        schema = self._index.schema
        distance = f"t.{INDEX_COLUMN} OPERATOR({schema}.<=>) %s::{schema}.vector"
        literal = vector_literal(query)
        plan = _PLAN_SQL + _ITERATIVE_SQL + _MAX_SCAN_SQL
        with self.db.transaction() as cursor:
            cursor.execute(plan, (str(min(_EF_SEARCH_MAX, max(_EF_SEARCH_DEFAULT, top_k))),
                                  str(int(self.settings.vector_filter_max_scan_tuples))))
            cursor.execute(
                f"SELECT t.doc_id, t.metadata_json, {distance} AS distance FROM {TABLE} t, "
                "LATERAL (SELECT NULLIF(t.metadata_json, '')::jsonb AS m OFFSET 0) j "
                f"WHERE t.namespace = %s AND t.dimension = %s AND t.{INDEX_COLUMN} IS NOT NULL "
                f"AND {where} ORDER BY {distance} LIMIT %s",
                (literal, self.namespace, self.dimension, *params, literal, top_k),
            )
            rows = cursor.fetchall()
        hits = [(row["doc_id"], max(0.0, min(1.0, 1.0 - float(row["distance"]))),
                 _metadata_of(row)) for row in rows]
        return sorted(hits, key=lambda hit: -hit[1])

    def nearest_among(self, query_embedding, doc_ids: Iterable[Any], top_k: int = 3) -> List[SearchHit]:
        """The `top_k` of these ids closest to the query. Not part of `VectorStore`.

        For the verdict's `same_user` bucket: one field employee's photos, scored
        against an upload. Not through the corpus-wide index -- asked to order the
        whole corpus and keep the ones in a set, an approximate index can come
        back short -- but over the set alone: in the database through the pgvector
        column, so a few thousand vectors are never moved, and from the stored
        vectors for any row the column has not been filled for yet.
        """
        import numpy

        wanted = list(dict.fromkeys(str(one).strip() for one in doc_ids if str(one).strip()))
        top_k = max(0, int(top_k))
        query = numpy.asarray(list(query_embedding), dtype=_DTYPE)
        norm = float(numpy.linalg.norm(query)) if query.size else 0.0
        if not wanted or top_k == 0 or query.size != self.dimension or norm == 0.0:
            return []
        query = query / norm

        hits: List[SearchHit] = []
        unscored = wanted
        if self.indexed:
            self._refill_if_due()
            schema = self._index.schema
            distance = f"{INDEX_COLUMN} OPERATOR({schema}.<=>) %s::{schema}.vector"
            # OFFSET 0 keeps the inner query from being folded into the outer
            # one, so the ORDER BY cannot be planned onto the HNSW index.
            rows = self.db.select(
                f"SELECT doc_id, metadata_json, distance FROM ("
                f"SELECT doc_id, metadata_json, {distance} AS distance FROM {TABLE} "
                f"WHERE namespace = %s AND dimension = %s AND {INDEX_COLUMN} IS NOT NULL "
                f"AND doc_id = ANY(%s) OFFSET 0) AS one_set ORDER BY distance LIMIT %s",
                (vector_literal([float(value) for value in query]), self.namespace,
                 self.dimension, wanted, top_k),
            )
            hits = [(row["doc_id"], max(0.0, min(1.0, 1.0 - float(row["distance"]))),
                     _metadata_of(row)) for row in rows]
            filled = {str(row["doc_id"]) for row in self.db.select(
                f"SELECT doc_id FROM {TABLE} WHERE namespace = %s AND dimension = %s "
                f"AND {INDEX_COLUMN} IS NOT NULL AND doc_id = ANY(%s)",
                (self.namespace, self.dimension, wanted))}
            unscored = [one for one in wanted if one not in filled]
        for doc_id, vector in self.get_vectors(unscored).items():
            row = numpy.asarray(vector, dtype=_DTYPE)
            size = float(numpy.linalg.norm(row))
            if row.size == self.dimension and size > 0.0:
                hits.append((doc_id, max(0.0, min(1.0, float(row @ query) / size)), {}))
        return sorted(hits, key=lambda hit: -hit[1])[:top_k]

    def _search_indexed(self, query: List[float], top_k: int) -> List[SearchHit]:
        """One indexed query. The operator is schema-qualified, as the type is."""
        self._refill_if_due()
        schema = self._index.schema
        distance = f"{INDEX_COLUMN} OPERATOR({schema}.<=>) %s::{schema}.vector"
        literal = vector_literal(query)
        plan = _PLAN_SQL + (_ITERATIVE_SQL if self._index.iterative else "")
        with self.db.transaction() as cursor:
            cursor.execute(plan, (str(min(_EF_SEARCH_MAX, max(_EF_SEARCH_DEFAULT, top_k))),))
            cursor.execute(
                f"SELECT doc_id, metadata_json, {distance} AS distance FROM {TABLE} "
                f"WHERE namespace = %s AND dimension = %s AND {INDEX_COLUMN} IS NOT NULL "
                f"ORDER BY {distance} LIMIT %s",
                (literal, self.namespace, self.dimension, literal, top_k),
            )
            rows = cursor.fetchall()
        hits = [(row["doc_id"], max(0.0, min(1.0, 1.0 - float(row["distance"]))),
                 _metadata_of(row)) for row in rows]
        return sorted(hits, key=lambda hit: -hit[1])

    def _scan(self) -> Iterator[List[Dict[str, Any]]]:
        """The namespace in batches, oldest key first.

        Keyset pagination on `doc_id` rather than `OFFSET`: the offset form
        re-reads and discards every earlier row on each page, which turns one
        scan into a quadratic one, and it silently skips rows if a concurrent
        ingest inserts a key below the current page. Both matter here -- a
        59,000-row namespace is 30 pages, and an ingest run is exactly the
        moment a search is most likely to be running beside it.

        Only vectors of the configured width are read. A row of a different
        `dimension` is a leftover from before an `EMBEDDING_DIMENSION` change
        and cannot be compared with the query at all; including it would fail
        the reshape for the whole batch.
        """
        sql = (
            f"SELECT doc_id, embedding, metadata_json FROM {TABLE} "
            "WHERE namespace = %s AND dimension = %s AND doc_id > %s "
            "ORDER BY doc_id LIMIT %s"
        )
        cursor = ""
        while True:
            rows = self.db.select(sql, [self.namespace, self.dimension, cursor, self.batch_size])
            if not rows:
                return
            yield rows
            cursor = rows[-1]["doc_id"]
            if len(rows) < self.batch_size:
                return


def _metadata_of(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One row's `metadata_json`, decoded, or None.

    A row written before metadata existed, or one whose JSON is unreadable, is
    a vector with no metadata rather than a search that fails: the vector is
    still the thing being ranked.
    """
    raw = row.get("metadata_json")
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("Unreadable metadata_json on vector '%s'", row.get("doc_id"))
        return None
    return decoded if isinstance(decoded, dict) else None

"""The local copy of every vector, in `image_vectors` in `uzi_image_analysis`.

Pinecone holds the vectors this service searches. It is also the only place they
exist: an index deleted, a free tier expired or a project that somebody else
owns takes 59,000 images' worth of embeddings with it, and the only way back is
to pay Gemini for all of them a second time. That is the gap this table closes
-- the same vectors, on a server we run, written in the same call that writes
Pinecone. See `DualVectorStore` in app/core/vector_store.py for the pairing.

**It is a `VectorStore` in its own right, not a dump.** It answers `search`,
`get`, `count` and the rest, so `VECTOR_BACKEND=postgres` runs the whole service
with no Pinecone at all -- which is what makes the copy worth having, and what
proves it is still a copy of something readable rather than a column of bytes
nobody has decoded since the day it was written.

**Where it lives.** In `uzi_image_analysis`, through `get_record_db()`, which
means it inherits that module's pooling and its error class -- and its
requirement of a server, so `VECTOR_BACKEND=postgres` needs `RECORD_DB_HOST`
set. One connection serves every table: an ingest already holds a borrowed
connection to write `image_urls`, and opening a second pool beside it to write a
vector would double the handshakes for no gain.

**The bytes.** `BYTEA`, holding the vector as little-endian float32:
`EMBEDDING_DIMENSION` is 1536, so a row is 6,144 bytes and 59,000 images are
about 350 MiB per namespace. float32 rather than float64 because the API returns
about seven significant figures and storing sixteen doubles the disk to record
noise; explicitly little-endian rather than native so a database file copied
between machines still decodes.

**Searching is a scan, and that is the trade.** There is no `pgvector` here --
the extension is not present on the target server, and PostgreSQL has no
built-in distance operator -- so a search reads the namespace in batches and
takes the dot product of each against the query in numpy. Every stored vector is
unit length (`_l2_normalize` in app/core/gemini_client.py), so that dot product
IS the cosine similarity, and the answer is exact rather than approximate: this
scan cannot miss a neighbour the way an ANN index can. What it costs is time
proportional to the corpus -- roughly a second per 100,000 vectors of 1,536
dimensions, against Pinecone's few milliseconds.

That is the right way round for what this is. Pinecone stays the read path
(`VECTOR_READ_BACKEND`), the scan is what makes the mirror verifiable and what
answers when Pinecone is gone. Install `pgvector` and this becomes an indexed
search with an `ALTER TABLE`; until then, exactness is the compensation for the
scan, and the scan is bounded by `VECTOR_SCAN_BATCH` so a 1M-row namespace is
never held in memory at once.
"""
import json
import logging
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
]

TABLE = "image_vectors"

# Little-endian float32. Fixed rather than native so a dump restored on another
# machine decodes to the same numbers.
_DTYPE = "<f4"
_BYTES_PER_VALUE = 4

# Pinecone's own ceilings, applied here so a vector that this table accepts is
# one Pinecone would also have accepted -- a mirror that can hold rows the
# primary cannot is not a mirror.
MAX_ID_LENGTH = 128
MAX_NAMESPACE_LENGTH = 64

# One row per vector, keyed by namespace AND id. There is one live namespace now
# -- the image corpus -- and the key stays composite anyway, because the retired
# `scene` namespace still has rows under the same `image_id`s until
# `scripts/drop_scene_vectors.py` is run, and Pinecone's own model is namespaced.
# `pinecone_namespace` is the empty string by default, which is a legal value for
# the key and is why the column defaults to '' rather than being nullable -- NULL
# would not be equal to NULL in the primary key.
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
    """Whether one row's metadata satisfies a Pinecone-style filter.

    Implicit AND across keys, and either a bare value (equality) or a single
    operator object per key -- which is every filter this codebase's callers
    build, and the great majority of what Pinecone's language allows.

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
                f"The PostgreSQL vector backend does not implement the '{key}' filter. "
                "Use flat field conditions, or search with VECTOR_READ_BACKEND=pinecone."
            )
        value = fields.get(key)
        if isinstance(condition, dict):
            for operator, operand in condition.items():
                if operator not in _OPERATORS:
                    raise VectorStoreError(
                        f"The PostgreSQL vector backend does not implement the "
                        f"'{operator}' filter operator (on field '{key}')."
                    )
                if not _compare(value, operator, operand):
                    return False
        elif value != condition:
            return False
    return True


# --- the store ----------------------------------------------------------------


class PgVectorStore(VectorStore):
    """`image_vectors`, answering the same interface Pinecone does.

    One instance per namespace, matching `PineconeVectorStore` -- the image
    store and the scene store are two objects over one table, told apart by the
    `namespace` column exactly as they are told apart by Pinecone's namespaces.
    """

    def __init__(self, namespace: Optional[str] = None, database=None, settings=None):
        self.settings = settings or get_settings()
        self.namespace = self.settings.pinecone_namespace if namespace is None else namespace
        if len(self.namespace) > MAX_NAMESPACE_LENGTH:
            raise VectorStoreError(
                f"Namespace '{self.namespace}' is longer than {MAX_NAMESPACE_LENGTH} characters"
            )
        self.dimension = self.settings.embedding_dimension
        self.batch_size = max(1, int(self.settings.vector_scan_batch))
        self._db = database
        self._ensured = False

    @property
    def db(self):
        """The record database, resolved late and its table created once.

        Late because constructing a store must not open a connection: the
        factories in app/core/vector_store.py build both stores at import-time
        reach, and a service configured for Pinecone alone should never touch
        PostgreSQL.
        """
        if self._db is None:
            self._db = get_record_db()
        if not self._ensured:
            self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
            self._ensured = True
        return self._db

    # --- writing -------------------------------------------------------------

    def upsert(self, ids, embeddings, metadatas=None):
        ids = list(ids)
        embeddings = list(embeddings)
        if len(ids) != len(embeddings):
            raise VectorStoreError(
                f"{len(ids)} ids against {len(embeddings)} embeddings; they must pair up"
            )
        metadatas = list(metadatas) if metadatas is not None else [{} for _ in ids]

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
            rows.append(
                (
                    self.namespace,
                    str(doc_id),
                    self.dimension,
                    encode_vector(values),
                    json.dumps(dict(metadata or {}), ensure_ascii=False, default=str),
                    now,
                )
            )
        self.db.execute_many(_INSERT_SQL, rows)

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

        Pinecone's `fetch` can return values too, but nothing in the service
        needs them, so the interface does not carry it. This backend is asked
        for them by one caller that the Pinecone one could never serve:
        `scripts/mirror_vectors.py`, which compares the two copies value by
        value to show the mirror really is a copy.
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
        """Exact nearest neighbours, by scanning the namespace.

        Returns the same `(id, score, metadata)` triples as the Pinecone
        backend, with the score on the same scale: cosine similarity clamped to
        [0, 1], so the fraud thresholds in `Settings` read identically whichever
        backend answered.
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

        best: List[SearchHit] = []
        for batch in self._scan():
            kept = [row for row in batch if matches_filter(_metadata_of(row), filter_metadata)]
            if not kept:
                continue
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

        return sorted(best, key=lambda hit: -hit[1])[:top_k]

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

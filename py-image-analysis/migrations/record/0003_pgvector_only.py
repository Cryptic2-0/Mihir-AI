"""`image_vectors` holds each vector once, in the pgvector column.

Until now a row carried its vector twice: `embedding`, the bytes the table began
with as a copy of a Pinecone index, and `embedding_v`, the pgvector column added
beside it where the extension was installed. The store now reads and writes
`embedding_v` alone (app/core/vector_store_pg.py), so this step makes that
possible on every database:

1. **pgvector is required.** Without the extension the step fails and start-up is
   refused, with what to run. It never runs `CREATE EXTENSION` itself: that is a
   superuser's to do, once, in the schema they choose.
2. the `embedding_v` column and its HNSW index, where the baseline could not
   make them because the extension was installed afterwards;
3. `embedding_v` filled from the bytes for any row written without it;
4. `embedding` made optional, so a row can be written without the bytes.

The `embedding` column itself stays, with the bytes of every row written before
this step. Dropping it is a later step, once this one has run clean.
"""
import re
import struct

TABLE = "image_vectors"
INDEX = "image_vectors_idx_embedding_v"
# The shipped `embedding_dimension`, as in the baseline.
WIDTH = 1536
BATCH = 500


def _fill(cursor, home: str, width: int) -> None:
    """`embedding_v` from the bytes (little-endian float32), for rows without it."""
    after = ("", "")
    while True:
        cursor.execute(
            f"SELECT namespace, doc_id, embedding FROM {TABLE} "
            "WHERE embedding_v IS NULL AND embedding IS NOT NULL AND dimension = %s "
            "AND (namespace, doc_id) > (%s, %s) ORDER BY namespace, doc_id LIMIT %s",
            (width, after[0], after[1], BATCH))
        rows = cursor.fetchall()
        if not rows:
            return
        after = (rows[-1]["namespace"], rows[-1]["doc_id"])
        filled = []
        for row in rows:
            blob = bytes(row["embedding"])
            if len(blob) != 4 * width:
                continue   # not a vector of this width, whatever `dimension` says
            values = struct.unpack(f"<{width}f", blob)
            filled.append(("[" + ",".join(repr(value) for value in values) + "]",
                           row["namespace"], row["doc_id"]))
        if filled:
            cursor.executemany(
                f"UPDATE {TABLE} SET embedding_v = %s::{home}.vector "
                "WHERE namespace = %s AND doc_id = %s", filled)


def up(cursor):
    cursor.execute("SELECT n.nspname AS home FROM pg_extension e "
                   "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector'")
    found = cursor.fetchone()
    home = found["home"] if found else None
    if not home:
        raise RuntimeError(
            "the pgvector extension is not installed in this database, and every vector is "
            "kept in a pgvector column. A superuser must run `CREATE EXTENSION vector;` in "
            "this database, then start the service again")
    if not re.match(r"^[a-z_][a-z0-9_]*$", home):
        raise RuntimeError(f"pgvector lives in schema {home!r}, a name this service does not quote")

    cursor.execute("SELECT atttypmod AS width FROM pg_attribute "
                   f"WHERE attrelid = to_regclass('{TABLE}') AND attname = 'embedding_v' "
                   "AND NOT attisdropped")
    column = cursor.fetchone()
    if column is None:
        cursor.execute(f"ALTER TABLE {TABLE} ADD COLUMN embedding_v {home}.vector({WIDTH})")
        width = WIDTH
    else:
        width = int(column["width"])

    _fill(cursor, home, width)

    cursor.execute(f"SELECT to_regclass('{INDEX}') AS found")
    if width == WIDTH and cursor.fetchone()["found"] is None:
        cursor.execute(f"CREATE INDEX {INDEX} ON {TABLE} "
                       f"USING hnsw (embedding_v {home}.vector_cosine_ops)")

    cursor.execute("SELECT attnotnull AS required FROM pg_attribute "
                   f"WHERE attrelid = to_regclass('{TABLE}') AND attname = 'embedding' "
                   "AND NOT attisdropped")
    bytes_column = cursor.fetchone()
    if bytes_column is not None and bytes_column["required"]:
        cursor.execute(f"ALTER TABLE {TABLE} ALTER COLUMN embedding DROP NOT NULL")

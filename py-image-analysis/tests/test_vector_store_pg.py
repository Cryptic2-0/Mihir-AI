"""The vector store: the filter language, the scan, and the pgvector column.

The table tests run against a real PostgreSQL with pgvector and skip without
one, because the parts worth testing here are the parts a fake would not have:
that a vector written to the pgvector column comes back as the same numbers,
that the keyset scan sees every row exactly once, and that two namespaces in one
table stay apart. The pure tests above them need no database and always run.

There was a third section here, over `DualVectorStore` and the `VECTOR_BACKEND`
that chose between this table and Pinecone. Both are gone with Pinecone, and so
are their tests -- what is left is one store and the check that it has a
database to live in.
"""
import json

import pytest

from app.core.vector_store import VectorStoreError
from app.core.vector_store_pg import (
    TABLE as VECTOR_TABLE,
    PgVectorStore,
    decode_sent,
    matches_filter,
)


# --- a vector read back ---------------------------------------------------------


def _sent(values):
    """A vector as pgvector's `vector_send` writes it."""
    import struct

    return struct.pack(f">HH{len(values)}f", len(values), 0, *values)


def test_a_sent_vector_decodes_to_its_values():
    values = [0.1, -0.25, 0.0, 1.0, -1.0]
    assert decode_sent(_sent(values)) == pytest.approx(values, abs=1e-7)


def test_a_memoryview_decodes_like_bytes():
    """psycopg's binary path hands one back rather than `bytes`."""
    assert decode_sent(memoryview(_sent([0.5, 0.25]))) == pytest.approx([0.5, 0.25])


def test_no_bytes_at_all_is_an_empty_vector_not_a_crash():
    assert decode_sent(None) == []


# --- metadata filters ---------------------------------------------------------


def test_a_bare_value_is_an_equality_test():
    assert matches_filter({"user": "ravi"}, {"user": "ravi"})
    assert not matches_filter({"user": "ravi"}, {"user": "asha"})


def test_every_key_has_to_match():
    metadata = {"user": "ravi", "dealer": "d1"}
    assert matches_filter(metadata, {"user": "ravi", "dealer": "d1"})
    assert not matches_filter(metadata, {"user": "ravi", "dealer": "d2"})


def test_a_missing_field_does_not_match():
    assert not matches_filter({"user": "ravi"}, {"dealer": "d1"})


@pytest.mark.parametrize(
    "condition, expected",
    [
        ({"$eq": 5}, True),
        ({"$ne": 5}, False),
        ({"$gt": 4}, True),
        ({"$gt": 5}, False),
        ({"$gte": 5}, True),
        ({"$lt": 6}, True),
        ({"$lte": 4}, False),
        ({"$in": [4, 5]}, True),
        ({"$nin": [4, 5]}, False),
        ({"$exists": True}, True),
    ],
)
def test_the_supported_operators(condition, expected):
    assert matches_filter({"score": 5}, {"score": condition}) is expected


def test_an_ordered_comparison_against_a_missing_field_does_not_raise():
    """`None > 4` is a TypeError; the row simply does not match."""
    assert not matches_filter({}, {"score": {"$gt": 4}})


def test_an_unsupported_operator_is_refused_rather_than_ignored():
    """The important one: a filter this backend cannot apply must not be dropped.

    Silently returning the unfiltered corpus would answer a narrowed fraud
    search against candidates the caller never asked about, and the caller would
    have no way of knowing.
    """
    with pytest.raises(VectorStoreError, match=r"\$regex"):
        matches_filter({"user": "ravi"}, {"user": {"$regex": "ra.*"}})


def test_a_boolean_combinator_is_refused_too():
    with pytest.raises(VectorStoreError, match=r"\$and"):
        matches_filter({"user": "ravi"}, {"$and": [{"user": "ravi"}]})


def test_no_filter_matches_everything():
    assert matches_filter(None, None)
    assert matches_filter(None, {})


# --- against a real table -----------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def index_column_four_wide(record_db):
    """The pgvector column, four wide, for this module; back to the shipped width after.

    The baseline migration makes `embedding_v vector(1536)`, the shipped
    `embedding_dimension`, and the store only reads the schema now. These tests
    store four-dimensional vectors (and one eight-wide store that is refused), so
    the suite's own test schema is given a four-wide column and its HNSW index for
    the length of the module -- the shape a deployment of width 4 would have.
    """
    if record_db is None:
        yield
        return
    found = record_db.select("SELECT n.nspname AS schema FROM pg_extension e JOIN pg_namespace n "
                             "ON n.oid = e.extnamespace WHERE e.extname = 'vector'")
    if not found:
        yield   # no pgvector here: the table tests skip themselves
        return
    home = found[0]["schema"]

    def make(width):
        record_db.execute(f"DROP INDEX IF EXISTS {VECTOR_TABLE}_idx_embedding_v")
        record_db.execute(f"ALTER TABLE {VECTOR_TABLE} DROP COLUMN IF EXISTS embedding_v")
        record_db.execute(f"ALTER TABLE {VECTOR_TABLE} ADD COLUMN embedding_v {home}.vector({width})")
        record_db.execute(f"CREATE INDEX {VECTOR_TABLE}_idx_embedding_v ON {VECTOR_TABLE} "
                          f"USING hnsw (embedding_v {home}.vector_cosine_ops)")
        record_db.forget_schema()

    make(4)
    yield
    record_db.execute(f"DELETE FROM {VECTOR_TABLE}")
    make(1536)


@pytest.fixture(params=["scan", "pgvector"])
def store(request, record_tables):
    """A `PgVectorStore` over the real `image_vectors` table. Skips with no server.

    Every search test runs twice: once by the exact scan, once through the
    pgvector index, so the two answer the same questions the same way. Both keep
    the vector in the pgvector column, so both skip where the server has none.

    This used to run over a throwaway SQLite file, which is why it ran anywhere.
    That backend is gone, so it needs the container -- and the statements it
    exercises (the `ON CONFLICT` upsert, the keyset scan, a vector round-tripping
    to the same floats) are exactly the ones a translation layer could never
    have proved anyway.

    Built from a `model_copy` of the settings, so nothing global moves: no
    `get_settings.cache_clear()`, no patched environment, no
    `reset_record_db()`. An earlier version of this fixture did all three and
    broke two tests in tests/test_db_check.py that had merely run after it --
    the settings cache it cleared was rebuilt by somebody else's fixture while
    `EMBEDDING_DIMENSION=4` was still in the environment.
    """
    from app.config import get_settings

    settings = get_settings().model_copy(update={"embedding_dimension": 4})
    indexed = request.param == "pgvector"
    store = PgVectorStore(namespace="", database=record_tables, settings=settings,
                          use_pgvector=indexed)
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")
    store.db
    if store._index is None:
        pytest.skip("this server has no pgvector")
    assert store.indexed is indexed
    yield store
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")


def _indexed_store(record_tables, dimension=4):
    from app.config import get_settings

    settings = get_settings().model_copy(update={"embedding_dimension": dimension})
    return PgVectorStore(namespace="", database=record_tables, settings=settings,
                         use_pgvector=True)


@pytest.fixture
def indexed(record_tables):
    """A store searching through pgvector; skipped where the server has none."""
    store = _indexed_store(record_tables)
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")
    if not store.indexed:
        pytest.skip("this server has no pgvector")
    yield store
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")


def test_a_vector_is_written_once_in_the_pgvector_column(indexed, record_tables):
    """It was written twice, as bytes and as a vector: 6 KB each way a photograph.
    Since migration 0007 the bytes column is gone altogether."""
    indexed.upsert(["a"], [unit(1, 0, 0, 0)])
    assert record_tables.scalar(
        f"SELECT embedding_v IS NOT NULL FROM {VECTOR_TABLE} WHERE doc_id = 'a'") is True
    columns = {row["column_name"] for row in record_tables.select(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s", (VECTOR_TABLE,))}
    assert "embedding" not in columns and "embedding_v" in columns


def _watch(record_tables, monkeypatch):
    """Every statement the store sends, in order."""
    from contextlib import contextmanager

    statements = []

    class Noting:
        def __init__(self, cursor):
            self._cursor = cursor

        def execute(self, sql, *args, **kwargs):
            statements.append(sql)
            return self._cursor.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._cursor, name)

    for name in ("select", "scalar"):
        real = getattr(record_tables, name)
        monkeypatch.setattr(record_tables, name,
                            lambda sql, *args, _real=real, **kwargs:
                            statements.append(sql) or _real(sql, *args, **kwargs))
    real_transaction = record_tables.transaction

    @contextmanager
    def noting():
        with real_transaction() as cursor:
            yield Noting(cursor)

    monkeypatch.setattr(record_tables, "transaction", noting)
    return statements


def test_no_search_reads_a_stored_vector(store, record_tables, monkeypatch):
    """Every score is worked out in the database. Scoring them here moved 6 KB a
    row: 12 MB for the 2,000 a filtered search may match."""
    _spread(store)
    statements = _watch(record_tables, monkeypatch)

    store.search(unit(1, 0, 0, 0), top_k=3)
    store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"tags": ["x"]})   # the scan
    store.search_filtered_exact(unit(1, 0, 0, 0), 3, {"user": "ravi"})
    store.nearest_among(unit(1, 0, 0, 0), ["p00", "p03"], top_k=1)

    searches = [sql for sql in statements if VECTOR_TABLE in sql]
    assert len(searches) >= 5
    for sql in searches:
        chosen = sql.split("FROM")[0]
        assert "vector_send" not in sql and "embedding_v" not in chosen.replace(
            "embedding_v OPERATOR", ""), sql


def test_a_stored_vector_of_no_length_scores_last_not_as_an_error(indexed):
    """Its distance from anything is not a number; it has no direction to compare."""
    exact = PgVectorStore(namespace="", database=indexed.db, settings=indexed.settings,
                          use_pgvector=False)
    exact.upsert(["nothing", "same"], [[0.0, 0.0, 0.0, 0.0], unit(1, 0, 0, 0)])
    assert [(doc_id, score) for doc_id, score, _meta in exact.search(unit(1, 0, 0, 0), top_k=2)] == [
        ("same", pytest.approx(1.0, abs=1e-6)), ("nothing", 0.0)]


def test_a_second_store_sets_nothing_up_again(indexed, record_tables, monkeypatch):
    """Every /compare builds a store, and `ALTER TABLE` takes the table's strongest
    lock even when the column is already there: the setup is once per process."""
    statements = []
    for name in ("execute", "execute_many", "select", "scalar"):
        real = getattr(record_tables, name)
        monkeypatch.setattr(record_tables, name,
                            lambda sql, *args, _real=real, **kwargs:
                            statements.append(sql) or _real(sql, *args, **kwargs))

    again = _indexed_store(record_tables)
    assert again.indexed
    assert statements == []


def test_an_indexed_search_returns_more_than_the_index_default_when_asked(indexed):
    """pgvector's HNSW search stops at `hnsw.ef_search` (40) rows unless told."""
    indexed.upsert([f"v{n:03d}" for n in range(60)],
                   [unit(1, n / 100 + 0.001, 0, 0) for n in range(60)])
    assert len(indexed.search(unit(1, 0, 0, 0), top_k=50)) == 50


def test_an_indexed_search_returns_as_many_as_asked_past_rows_it_cannot_return(indexed, record_tables):
    """The index keeps a deleted or updated row's entry until vacuum. HNSW gathers
    `ef_search` candidates, dead ones included, so without an iterative scan the
    nearest thirty being gone left ten of the twenty asked for."""
    indexed.upsert([f"v{n:02d}" for n in range(60)], [unit(1, n / 100 + 0.001, 0, 0) for n in range(60)])
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE} WHERE doc_id < 'v30'")

    hits = indexed.search(unit(1, 0, 0, 0), top_k=20)

    assert [doc_id for doc_id, _score, _meta in hits] == [f"v{n:02d}" for n in range(30, 50)]


class _Explaining:
    """A cursor that also asks for the plan of each search, in the same transaction."""

    def __init__(self, cursor, plans):
        self._cursor, self._plans = cursor, plans

    def execute(self, sql, params=None):
        if sql.lstrip().startswith(("SELECT doc_id", "SELECT t.doc_id")):
            self._cursor.execute("EXPLAIN " + sql, params)
            self._plans.append(" ".join(str(next(iter(row.values()))) for row in self._cursor.fetchall()))
        return self._cursor.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


def test_an_indexed_search_goes_through_the_index_where_the_planner_would_scan(
        indexed, record_tables, monkeypatch):
    """The planner prices a scan by pages, not by the distance it works out for
    every row. Stage, 10,500 rows: it chose scan-and-sort, 36-80 ms, over the
    index at 1.4-2.1 ms. Fifty rows is where it would scan too."""
    from contextlib import contextmanager

    indexed.upsert([f"v{n:02d}" for n in range(50)], [unit(1, n / 50, 0, 0) for n in range(50)])
    plans, real = [], record_tables.transaction

    @contextmanager
    def explaining():
        with real() as cursor:
            yield _Explaining(cursor, plans)

    monkeypatch.setattr(record_tables, "transaction", explaining)
    hits = indexed.search(unit(1, 0, 0, 0), top_k=5)

    assert hits[0][0] == "v00"
    assert plans and f"{VECTOR_TABLE}_idx_embedding_v" in plans[-1], plans


def test_a_store_of_another_width_than_the_column_is_refused_with_the_reason(indexed, record_tables):
    """The column is fixed at one width and there is no second form to fall back
    on, so a store of another width says so instead of answering from nothing."""
    wide = _indexed_store(record_tables, dimension=8)
    assert wide.indexed is False
    with pytest.raises(VectorStoreError, match="holds 4 dimensions and EMBEDDING_DIMENSION is 8"):
        wide.upsert(["w"], [unit(1, 0, 0, 0, 0, 0, 0, 0)])
    with pytest.raises(VectorStoreError, match="holds 4 dimensions"):
        wide.search(unit(1, 0, 0, 0, 0, 0, 0, 0))
    with pytest.raises(VectorStoreError, match="holds 4 dimensions"):
        wide.get_vectors(["w"])
    assert wide.count() == 0, "nothing about the metadata needs the column"


def test_a_database_without_pgvector_is_refused_with_what_to_run(record_tables, monkeypatch):
    store = _indexed_store(record_tables)
    monkeypatch.setattr(record_tables, "ensure_once", lambda key, setup: setup())
    real = record_tables.select
    monkeypatch.setattr(record_tables, "select",
                        lambda sql, *args, **kw: [] if "pg_extension" in sql else real(sql, *args, **kw))
    with pytest.raises(VectorStoreError, match="CREATE EXTENSION vector"):
        store.upsert(["a"], [unit(1, 0, 0, 0)])
    with pytest.raises(VectorStoreError, match="CREATE EXTENSION vector"):
        store.search(unit(1, 0, 0, 0))


def unit(*values):
    """A vector scaled to unit length, which is what the embedder stores."""
    norm = sum(value * value for value in values) ** 0.5
    return [value / norm for value in values]


def test_an_upserted_vector_comes_back(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)], [{"user": "ravi"}])
    assert store.exists("a")
    assert store.get("a") == {"user": "ravi"}
    assert store.get_vector("a") == pytest.approx(unit(1, 0, 0, 0), abs=1e-6)


def test_an_id_that_was_never_stored_is_none(store):
    assert store.get("nope") is None
    assert store.exists("nope") is False


def test_upserting_the_same_id_replaces_it(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)], [{"take": 1}])
    store.upsert(["a"], [unit(0, 1, 0, 0)], [{"take": 2}])
    assert store.count() == 1
    assert store.get("a") == {"take": 2}
    assert store.get_vector("a") == pytest.approx(unit(0, 1, 0, 0), abs=1e-6)


def test_search_ranks_by_cosine_similarity(store):
    store.upsert(
        ["same", "orthogonal", "close"],
        [unit(1, 0, 0, 0), unit(0, 1, 0, 0), unit(0.9, 0.1, 0, 0)],
    )
    hits = store.search(unit(1, 0, 0, 0), top_k=3)
    assert [doc_id for doc_id, _score, _metadata in hits] == ["same", "close", "orthogonal"]
    assert hits[0][1] == pytest.approx(1.0, abs=1e-6)


def test_search_scores_are_clamped_to_zero_and_one(store):
    """An opposed vector is -1 cosine, and the contract is [0, 1] -- the fraud
    thresholds in `Settings` are read against one scale, not two."""
    store.upsert(["opposed"], [unit(-1, 0, 0, 0)])
    assert store.search(unit(1, 0, 0, 0), top_k=1)[0][1] == 0.0


def test_search_returns_the_metadata(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)], [{"user": "ravi", "count": 3}])
    assert store.search(unit(1, 0, 0, 0), top_k=1)[0][2] == {"user": "ravi", "count": 3}


def test_search_honours_top_k(store):
    store.upsert([f"v{n}" for n in range(5)], [unit(1, n / 10 + 0.01, 0, 0) for n in range(5)])
    assert len(store.search(unit(1, 0, 0, 0), top_k=2)) == 2


def test_search_applies_the_metadata_filter(store):
    store.upsert(
        ["ravi", "asha"],
        [unit(1, 0, 0, 0), unit(1, 0, 0, 0)],
        [{"user": "ravi"}, {"user": "asha"}],
    )
    hits = store.search(unit(1, 0, 0, 0), top_k=5, filter_metadata={"user": "asha"})
    assert [doc_id for doc_id, _score, _metadata in hits] == ["asha"]


def test_search_of_an_empty_namespace_is_empty_not_an_error(store):
    assert store.search(unit(1, 0, 0, 0), top_k=5) == []


def test_a_zero_query_ranks_nothing(store):
    """Equidistant from everything, and dividing by its norm would be NaN."""
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    assert store.search([0.0, 0.0, 0.0, 0.0], top_k=5) == []


def test_the_scan_crosses_batch_boundaries(store):
    """Regression guard on the keyset pagination: an off-by-one in the cursor
    drops or repeats a row, and neither shows up in a corpus of three."""
    store.batch_size = 2
    ids = [f"v{n:03d}" for n in range(11)]
    store.upsert(ids, [unit(1, n / 100 + 0.001, 0, 0) for n in range(11)])
    hits = store.search(unit(1, 0, 0, 0), top_k=11)
    assert len(hits) == 11
    assert sorted(doc_id for doc_id, _score, _metadata in hits) == ids


def test_get_vectors_returns_many_at_once(store):
    """The batch read the area search runs. One query, not one per candidate."""
    store.upsert(["a", "b", "c"], [unit(1, 0, 0, 0), unit(0, 1, 0, 0), unit(0, 0, 1, 0)])
    found = store.get_vectors(["a", "c"])
    assert set(found) == {"a", "c"}
    assert found["a"] == pytest.approx(unit(1, 0, 0, 0), abs=1e-6)


def test_get_vectors_omits_an_id_it_does_not_hold(store):
    """An absent id is an image nobody indexed. It comes back missing so the
    caller can report it as unindexed -- never substituted with an embedding."""
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    assert store.get_vectors(["a", "never-stored"]) .keys() == {"a"}


def test_get_vectors_of_nothing_is_empty(store):
    assert store.get_vectors([]) == {}


def test_get_vectors_deduplicates_and_ignores_blanks(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    assert set(store.get_vectors(["a", "a", "", "  "])) == {"a"}


def test_get_vectors_crosses_its_own_chunk_boundary(store):
    """The `IN (...)` list is chunked at `batch_size`; an off-by-one there drops
    ids silently and the search just ranks fewer candidates than it found."""
    store.batch_size = 2
    ids = [f"v{n:03d}" for n in range(7)]
    store.upsert(ids, [unit(1, n / 100 + 0.001, 0, 0) for n in range(7)])
    assert set(store.get_vectors(ids)) == set(ids)


def test_get_vectors_stays_inside_its_namespace(store, tmp_path):
    """The image namespace and the scene namespace share one table."""
    from app.core.vector_store_pg import PgVectorStore

    other = PgVectorStore(namespace="scenes", database=store.db, settings=store.settings)
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    other.upsert(["b"], [unit(0, 1, 0, 0)])
    assert set(store.get_vectors(["a", "b"])) == {"a"}
    assert set(other.get_vectors(["a", "b"])) == {"b"}


def test_a_vector_of_the_wrong_width_is_refused(store):
    with pytest.raises(VectorStoreError, match="dimensions"):
        store.upsert(["a"], [[1.0, 0.0]])


def test_a_query_of_the_wrong_width_is_refused(store):
    with pytest.raises(VectorStoreError, match="dimensions"):
        store.search([1.0, 0.0])


def test_ids_and_embeddings_have_to_pair_up(store):
    with pytest.raises(VectorStoreError, match="pair up"):
        store.upsert(["a", "b"], [unit(1, 0, 0, 0)])


def test_delete_removes_only_what_was_named(store):
    store.upsert(["a", "b"], [unit(1, 0, 0, 0), unit(0, 1, 0, 0)])
    store.delete(["a"])
    assert store.count() == 1
    assert store.exists("b")


def test_clear_empties_the_namespace(store):
    store.upsert(["a", "b"], [unit(1, 0, 0, 0), unit(0, 1, 0, 0)])
    store.clear()
    assert store.count() == 0


def test_the_two_namespaces_are_separate_rows_for_one_id(store):
    """The image and the scene vector for one image share an id and are not the
    same vector. Sharing the table must not make them the same row."""
    scenes = PgVectorStore(namespace="scene", database=store.db, settings=store.settings)
    store.upsert(["img1"], [unit(1, 0, 0, 0)], [{"kind": "image"}])
    scenes.upsert(["img1"], [unit(0, 1, 0, 0)], [{"kind": "scene"}])

    assert store.get("img1") == {"kind": "image"}
    assert scenes.get("img1") == {"kind": "scene"}
    assert store.count() == 1 and scenes.count() == 1


def test_clearing_one_namespace_leaves_the_other(store):
    """`POST /main/clear` calls clear() on each; the first must not wipe the second."""
    scenes = PgVectorStore(namespace="scene", database=store.db, settings=store.settings)
    store.upsert(["img1"], [unit(1, 0, 0, 0)])
    scenes.upsert(["img1"], [unit(0, 1, 0, 0)])
    store.clear()
    assert store.count() == 0
    assert scenes.count() == 1


def test_a_vector_of_another_dimension_is_skipped_by_the_scan(store):
    """A leftover from before EMBEDDING_DIMENSION changed cannot be compared: it
    has no vector in a column of this width."""
    store.upsert(["good"], [unit(1, 0, 0, 0)])
    store.db.execute(
        "INSERT INTO image_vectors (namespace, doc_id, dimension, metadata_json, updated_at) "
        "VALUES (%s, %s, %s, %s, %s)",
        ["", "stale", 8, json.dumps({}), "2026-01-01 00:00:00"],
    )
    hits = store.search(unit(1, 0, 0, 0), top_k=5)
    assert [doc_id for doc_id, _score, _metadata in hits] == ["good"]


def test_unreadable_metadata_is_a_vector_with_none_not_a_failed_search(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    store.db.execute("UPDATE image_vectors SET metadata_json = %s WHERE doc_id = %s", ["{not json", "a"])
    assert store.search(unit(1, 0, 0, 0), top_k=1)[0][2] is None


# --- the store needs a database -----------------------------------------------


def settings_with(**overrides):
    from app.config import Settings

    values = {"gemini_api_key": "k", "record_db_host": "db.example.com"}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_the_store_needs_a_record_database():
    """`image_vectors` is a table in `uzi_image_analysis`, so it needs the host.

    There is no SQLite file behind this and no remote index beside it any more.
    Without the check, an install with no `RECORD_DB_HOST` starts cleanly and
    then cannot store a single vector -- which it would discover only after
    paying Gemini to produce one.
    """
    with pytest.raises(ValueError, match="RECORD_DB_HOST is empty"):
        settings_with(record_db_host=None)


def test_the_namespace_defaults_to_the_image_corpus():
    """One live namespace, under the empty string. The column stays in the key
    because the retired `scene` rows are still under the same ids."""
    assert settings_with().vector_namespace == ""


# --- the closest among one set: the verdict's same_user bucket ------------------------


def test_nearest_among_scores_only_the_set_it_is_given(store):
    """One employee's photos, not the corpus: closer vectors outside the set are not
    in the answer, and the set's own best come back in order."""
    store.upsert(["a", "b", "c", "d"],
                 [unit(1, 0, 0, 0), unit(0.9, 0.1, 0, 0), unit(0, 1, 0, 0), unit(0.99, 0.01, 0, 0)],
                 [{"source_url": f"s3://{one}.jpg"} for one in "abcd"])

    assert [hit[0] for hit in store.nearest_among(unit(1, 0, 0, 0), ["b", "c"], top_k=1)] == ["b"]
    hits = store.nearest_among(unit(1, 0, 0, 0), ["b", "c", "d"], top_k=2)
    assert [hit[0] for hit in hits] == ["d", "b"]
    assert all(0.0 <= hit[1] <= 1.0 for hit in hits)


def test_nearest_among_an_empty_set_or_none_wanted_is_nothing(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    assert store.nearest_among(unit(1, 0, 0, 0), [], top_k=3) == []
    assert store.nearest_among(unit(1, 0, 0, 0), ["a"], top_k=0) == []
    assert store.nearest_among(unit(1, 0, 0, 0), ["missing"], top_k=3) == []


# --- filters answered in SQL ----------------------------------------------------

from app.core import vector_store_pg
from app.core.vector_store_pg import _metadata_of, build_filter_sql, validate_filter

# Every shape of value a filter can meet: numbers as numbers and as strings, a
# boolean (Python's True == 1), a JSON null, a list, a missing field, a wrong type.
_METADATA = {
    "a": {"u": "ravi", "lat": 21.5, "n": 5},
    "b": {"u": "asha", "lat": 22.0, "n": "5"},
    "c": {"u": "ravi"},
    "d": {"lat": "north"},
    "e": {"u": True, "lat": True},
    "f": {"u": 1, "lat": 1, "n": 5.0},
    "g": {},
    "h": {"tags": ["x"], "u": "ravi", "lat": 21.5},
    "i": {"u": "RAVI", "lat": -3},
    "j": {"u": None, "lat": None},
    "k": {"u": 0, "lat": 0.0},
}
_FILTERS = [
    {"u": "ravi"},
    {"u": {"$ne": "ravi"}},
    {"u": {"$eq": "asha"}},
    {"lat": {"$gte": 21.5, "$lt": 22}},
    {"lat": {"$gt": 0}},
    {"lat": {"$lte": 1}},
    {"lat": {"$gte": 0.5}},
    {"n": 5},
    {"n": {"$eq": 5.0}},
    {"n": {"$in": [5, "5"]}},
    {"u": {"$in": ["ravi", "asha"]}},
    {"u": {"$nin": ["ravi", "asha"]}},
    {"u": {"$in": []}},
    {"u": {"$nin": []}},
    {"u": {"$exists": True}},
    {"u": {"$exists": False}},
    {"tags": {"$exists": True}},
    {"u": "ravi", "lat": 21.5},
    {"u": "ravi", "lat": {"$gte": 21, "$lte": 22}},
    {"missing": {"$ne": "x"}},
    {"missing": {"$nin": ["x"]}},
]


@pytest.mark.parametrize("filter_metadata", _FILTERS, ids=[json.dumps(f) for f in _FILTERS])
def test_the_sql_filter_selects_exactly_what_matches_filter_selects(
        record_tables, filter_metadata):
    """The SQL form is held to `matches_filter`, row for row, on every kind of value."""
    store = PgVectorStore(namespace="", database=record_tables, use_pgvector=False,
                          settings=_dimension(4))
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")
    store.upsert(list(_METADATA), [unit(1, 0, 0, 0)] * len(_METADATA), list(_METADATA.values()))

    compiled = build_filter_sql(filter_metadata)
    assert compiled is not None, "these filters all have an exact SQL form"
    where, params = compiled
    in_sql = {row["doc_id"] for row in record_tables.select(
        f"SELECT t.doc_id FROM {VECTOR_TABLE} t, "
        "LATERAL (SELECT NULLIF(t.metadata_json, '')::jsonb AS m OFFSET 0) j "
        f"WHERE t.namespace = '' AND {where}", params)}
    in_python = {row["doc_id"] for row in record_tables.select(
        f"SELECT doc_id, metadata_json FROM {VECTOR_TABLE}")
        if matches_filter(_metadata_of(row), filter_metadata)}

    assert in_sql == in_python, (sorted(in_sql ^ in_python), where)
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")


def _dimension(width):
    from app.config import get_settings

    return get_settings().model_copy(update={"embedding_dimension": width})


@pytest.mark.parametrize("filter_metadata", [
    {"flag": True},                       # a boolean operand
    {"x": None},                          # a null operand
    {"u": {"$gt": "m"}},                  # strings order by collation in SQL
    {"u": {"$in": ["a", None]}},          # a null among the listed
    {"tags": ["x"]},                      # a list as a value
    {"n": 1},                             # Python's True == 1
    {"n": {"$ne": 0}},
    {"n": {"$in": [2, 1]}},
    {"lat": {"$gt": float("nan")}},
    # A console user can type these; the database refuses them in jsonb, and that
    # refusal must not stop the SQL filter for everybody (review, 2026-10-30).
    {"u": "a\x00b"},
    {"u\x00": "v"},
    {"u": "\ud800"},
    {"u": {"$in": ["a", "b\x00"]}},
    # Past 2**53 a float8 comparison and Python's disagree; past float range,
    # float() itself raises.
    {"n": {"$gt": 2 ** 60}},
    {"n": {"$gt": 10 ** 400}},
    {"n": 2 ** 60},
    # More than the statement should carry as separate parameters.
    {"u": {"$in": [str(n) for n in range(1001)]}},
])
def test_a_filter_with_no_exact_sql_form_is_left_to_the_scan(filter_metadata):
    assert build_filter_sql(filter_metadata) is None


def test_an_empty_filter_selects_everything():
    assert build_filter_sql({}) == ("TRUE", [])


def test_field_names_travel_as_parameters_never_in_the_sql():
    where, params = build_filter_sql({"x'; DROP TABLE image_vectors; --": "v"})
    assert "DROP" not in where and "x'; DROP TABLE image_vectors; --" in params


def test_an_unsupported_filter_is_refused_before_any_row_is_read(store):
    """`matches_filter` only raised on reaching the operator, so a row failing an
    earlier key answered 'nothing' instead of refusing the filter."""
    store.upsert(["a"], [unit(1, 0, 0, 0)], [{"user": "asha"}])
    with pytest.raises(VectorStoreError, match=r"\$or"):
        store.search(unit(1, 0, 0, 0), filter_metadata={"user": "ravi", "$or": []})
    with pytest.raises(VectorStoreError, match=r"\$regex"):
        validate_filter({"user": "ravi", "dealer": {"$regex": "d.*"}})


def _spread(store, count=12):
    """`count` photos at known distances; every third is ravi's."""
    store.upsert([f"p{n:02d}" for n in range(count)],
                 [unit(1, n / 20, 0, 0) for n in range(count)],
                 [{"user": "ravi" if n % 3 == 0 else "asha", "lat": 20.0 + n} for n in range(count)])


def _ids(hits):
    return [doc_id for doc_id, _score, _meta in hits]


def test_a_filtered_search_ranks_only_the_rows_that_pass(store):
    _spread(store)
    hits = store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    assert _ids(hits) == ["p00", "p03", "p06"]
    assert all(meta["user"] == "ravi" for _id, _score, meta in hits)


def test_a_filtered_search_agrees_with_the_scan_it_replaces(store, record_tables):
    """The SQL filter and the exact scan are the same question asked two ways."""
    _spread(store)
    scan = PgVectorStore(namespace="", database=record_tables, settings=store.settings,
                         use_pgvector=False)
    for flt in ({"user": "ravi"}, {"lat": {"$gte": 23, "$lt": 29}},
                {"user": {"$ne": "ravi"}, "lat": {"$lte": 28}}, {"user": "nobody"}):
        expected = scan._search_scan_only(unit(1, 0.1, 0, 0), 5, flt)
        assert store.search(unit(1, 0.1, 0, 0), top_k=5, filter_metadata=flt) == expected


def test_a_filter_matching_more_than_the_exact_cap_is_still_exact(store):
    """Past `vector_filter_exact_max` the rows are streamed in batches, not dropped."""
    _spread(store, count=30)
    store.settings = store.settings.model_copy(update={"vector_filter_exact_max": 3})
    store.batch_size = 4
    hits = store.search(unit(1, 0, 0, 0), top_k=5, filter_metadata={"user": "asha"})
    assert _ids(hits) == ["p01", "p02", "p04", "p05", "p07"]


def test_a_failed_sql_filter_falls_back_to_the_scan_and_is_not_retried_at_once(
        store, record_tables, caplog):
    """A row whose text is not JSON fails the cast for the whole statement; the scan
    skips that row, so the answer is the same and only the speed is lost."""
    import logging

    _spread(store)
    record_tables.execute(
        f"UPDATE {VECTOR_TABLE} SET metadata_json = %s WHERE doc_id = 'p01'", ("{not json",))

    with caplog.at_level(logging.WARNING, logger="app.core.vector_store_pg"):
        hits = store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    assert _ids(hits) == ["p00", "p03", "p06"]
    assert any("could not run in SQL" in r.getMessage() for r in caplog.records)

    statements = []
    real = record_tables.select
    record_tables.select = lambda sql, *args, **kw: statements.append(sql) or real(sql, *args, **kw)
    try:
        again = store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    finally:
        record_tables.select = real
    assert _ids(again) == ["p00", "p03", "p06"]
    assert not any("LATERAL" in sql for sql in statements), "it did not try the SQL filter again"


def test_a_filter_with_no_sql_form_is_answered_by_the_scan(store):
    _spread(store)
    store.upsert(["flagged"], [unit(1, 0, 0, 0)], [{"user": "ravi", "tags": ["x"]}])
    hits = store.search(unit(1, 0, 0, 0), top_k=2, filter_metadata={"tags": ["x"]})
    assert _ids(hits) == ["flagged"]


@pytest.fixture
def walking(indexed, monkeypatch):
    """An indexed store that takes the filtered index walk, on a pgvector too old for
    the iterative scan: the walk's SQL runs as it would on 0.8, minus the two settings
    this server does not have (their stand-ins are harmless custom ones)."""
    indexed.settings = indexed.settings.model_copy(update={"vector_filter_exact_max": 2})
    indexed._index.iterative = True
    monkeypatch.setattr(vector_store_pg, "_ITERATIVE_SQL", "")
    monkeypatch.setattr(vector_store_pg, "_MAX_SCAN_SQL", ", set_config('uzi.max_scan', %s, true)")
    return indexed


def test_a_loose_filter_walks_the_index_with_the_filter_applied(walking, record_tables):
    from contextlib import contextmanager

    _spread(walking, count=30)
    plans, real = [], record_tables.transaction

    @contextmanager
    def explaining():
        with real() as cursor:
            yield _Explaining(cursor, plans)

    record_tables.transaction = explaining
    try:
        hits = walking.search(unit(1, 0, 0, 0), top_k=4, filter_metadata={"user": "asha"})
    finally:
        record_tables.transaction = real

    assert _ids(hits) == ["p01", "p02", "p04", "p05"]
    assert plans and f"{VECTOR_TABLE}_idx_embedding_v" in plans[-1], plans


def test_an_index_walk_that_comes_back_short_is_finished_by_the_exact_path(walking):
    """Without an iterative scan the index hands back its `ef_search` nearest and the
    filter then drops most of them; a short answer must never be returned for a
    filter that has `top_k` matches. Here the 40 nearest are all non-matching."""
    walking.upsert([f"near{n:02d}" for n in range(60)],
                   [unit(1, n / 1000, 0, 0) for n in range(60)], [{"user": "asha"}] * 60)
    walking.upsert([f"far{n}" for n in range(6)],
                   [unit(1, 5 + n, 0, 0) for n in range(6)], [{"user": "ravi"}] * 6)

    hits = walking.search(unit(1, 0, 0, 0), top_k=4, filter_metadata={"user": "ravi"})

    assert _ids(hits) == ["far0", "far1", "far2", "far3"]


def test_a_failure_that_is_not_the_data_does_not_stop_the_sql_filter(store, record_tables, monkeypatch):
    """Only a row the database cannot read as jsonb blocks the SQL filter for
    FILTER_RETRY_S. A dropped connection or a timeout answers this search by the
    scan and leaves the next one to try SQL again (review, 2026-10-30)."""
    from app.core.record_db import RecordDatabaseError

    _spread(store)
    real = store._filtered_ids
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RecordDatabaseError("Could not connect to the record database: timeout")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "_filtered_ids", flaky)
    assert _ids(store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})) == [
        "p00", "p03", "p06"]
    assert store._filter_blocked_until == float("-inf")
    store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    assert len(calls) >= 2, "the SQL filter was tried again"


def test_a_failed_index_walk_is_finished_exactly_without_blocking(walking, monkeypatch):
    _spread(walking, count=30)

    def broken(*args, **kwargs):
        raise RuntimeError("the walk failed")

    monkeypatch.setattr(walking, "_search_indexed_filtered", broken)
    hits = walking.search(unit(1, 0, 0, 0), top_k=4, filter_metadata={"user": "asha"})
    assert _ids(hits) == ["p01", "p02", "p04", "p05"]
    assert walking._filter_blocked_until == float("-inf")


def test_an_index_walks_hits_are_checked_against_the_filter(walking, monkeypatch):
    """The exact path checks every row against `matches_filter` again; the walk's
    hits are checked too, so a SQL clause looser than the filter cannot leak rows.
    The walk is stood in for: on thirty near-identical test vectors a real HNSW
    walk returns anything from one row to all of them."""
    _spread(walking, count=30)
    leaked = [("p01", 0.99, {"user": "asha"}), ("p00", 0.98, {"user": "ravi"}),
              ("p03", 0.97, {"user": "ravi"}), ("p06", 0.96, {"user": "ravi"})]
    monkeypatch.setattr(walking, "_search_indexed_filtered", lambda *args, **kwargs: list(leaked))
    hits = walking.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    assert _ids(hits) == ["p00", "p03", "p06"]


def test_counting_the_matches_does_not_read_the_embeddings(store, record_tables):
    """Telling a narrow filter from a loose one needs only the ids: reading
    `cap + 1` full embeddings to throw them away was 12 MB a search."""
    _spread(store)
    statements = []
    real = record_tables.select
    record_tables.select = lambda sql, *args, **kw: statements.append(sql) or real(sql, *args, **kw)
    try:
        store.search(unit(1, 0, 0, 0), top_k=3, filter_metadata={"user": "ravi"})
    finally:
        record_tables.select = real
    probes = [sql for sql in statements if "LATERAL" in sql]
    assert probes and "embedding" not in probes[0].split("FROM")[0], probes



def test_an_indexed_search_looks_at_200_candidates_however_few_it_returns(
        indexed, record_tables, monkeypatch):
    """At pgvector's 40 the fraud check missed a screen photo of a stored photograph:
    0.863 alike, truly second-nearest of 122,996, absent from the top 60 (stage,
    2026-11-27, img-f3c3db0b). At 200 it came back second, still ~0.2 s."""
    from contextlib import contextmanager

    indexed.upsert(["v0"], [unit(1, 0, 0, 0)])
    asked, real = [], record_tables.transaction

    class _Recording:
        def __init__(self, cursor):
            self._cursor = cursor

        def execute(self, sql, params=None):
            if "hnsw.ef_search" in sql:
                asked.append(params[0])
            return self._cursor.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._cursor, name)

    @contextmanager
    def recording():
        with real() as cursor:
            yield _Recording(cursor)

    monkeypatch.setattr(record_tables, "transaction", recording)
    indexed.search(unit(1, 0, 0, 0), top_k=11)

    assert asked == ["200"]

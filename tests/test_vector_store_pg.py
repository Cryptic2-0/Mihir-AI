"""The local vector mirror: the bytes, the scan, and the pairing with Pinecone.

The table tests run against a real PostgreSQL and skip without one, because the
parts worth testing here are the parts a fake would not have: that a float32
round trip through a `BYTEA` column returns the same numbers, that the keyset
scan sees every row exactly once, and that two namespaces in one table stay
apart. The pure-encoding tests above them need no database and always run.

`DualVectorStore` is tested against fakes instead. What it does is decide which
of two stores gets a call and what a failure of each one means, and a real
Pinecone would only make that slower to check.
"""
import json

import pytest

from app.core.vector_store import DualVectorStore, MirrorWriteError, VectorStoreError
from app.core.vector_store_pg import (
    TABLE as VECTOR_TABLE,
    PgVectorStore,
    decode_vector,
    encode_vector,
    matches_filter,
)


# --- the bytes ----------------------------------------------------------------


def test_a_vector_survives_the_round_trip():
    values = [0.1, -0.25, 0.0, 1.0, -1.0]
    assert decode_vector(encode_vector(values)) == pytest.approx(values, abs=1e-7)


def test_the_encoding_is_four_bytes_a_value():
    """1,536 dimensions is 6,144 bytes a row, which is what the sizing assumes."""
    assert len(encode_vector([0.0] * 1536)) == 6144


def test_the_encoding_is_little_endian_whatever_the_machine_is():
    """A database file copied between machines has to decode to the same numbers."""
    assert encode_vector([1.0]) == b"\x00\x00\x80\x3f"


def test_a_memoryview_decodes_like_bytes():
    """psycopg's binary path hands one back rather than `bytes`."""
    blob = encode_vector([0.5, 0.25])
    assert decode_vector(memoryview(blob)) == pytest.approx([0.5, 0.25])


def test_no_bytes_at_all_is_an_empty_vector_not_a_crash():
    assert decode_vector(None) == []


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


@pytest.fixture
def store(record_tables):
    """A `PgVectorStore` over the real `image_vectors` table. Skips with no server.

    This used to run over a throwaway SQLite file, which is why it ran anywhere.
    That backend is gone, so it needs the container -- and the statements it
    exercises (the `ON CONFLICT` upsert, the keyset scan, `BYTEA` round-tripping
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
    store = PgVectorStore(namespace="", database=record_tables, settings=settings)
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {VECTOR_TABLE}")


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


def test_search_scores_are_clamped_to_the_pinecone_contract(store):
    """An opposed vector is -1 cosine; Pinecone reports 0, so this must too --
    the fraud thresholds are read against one scale, not two."""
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
    """A leftover from before EMBEDDING_DIMENSION changed cannot be compared,
    and including it would fail the reshape for its whole batch."""
    store.upsert(["good"], [unit(1, 0, 0, 0)])
    store.db.execute(
        "INSERT INTO image_vectors (namespace, doc_id, dimension, embedding, metadata_json, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        ["", "stale", 8, encode_vector([0.35] * 8), json.dumps({}), "2026-01-01 00:00:00"],
    )
    hits = store.search(unit(1, 0, 0, 0), top_k=5)
    assert [doc_id for doc_id, _score, _metadata in hits] == ["good"]


def test_unreadable_metadata_is_a_vector_with_none_not_a_failed_search(store):
    store.upsert(["a"], [unit(1, 0, 0, 0)])
    store.db.execute("UPDATE image_vectors SET metadata_json = %s WHERE doc_id = %s", ["{not json", "a"])
    assert store.search(unit(1, 0, 0, 0), top_k=1)[0][2] is None


# --- the pairing --------------------------------------------------------------


class FakeStore:
    """Records what it was asked to do, and can be told to refuse."""

    def __init__(self, fails=False, count=0):
        self.fails = fails
        self.calls = []
        self._count = count

    def _record(self, name, *args):
        self.calls.append((name, args))
        if self.fails:
            raise RuntimeError(f"{name} refused")

    def upsert(self, ids, embeddings, metadatas=None):
        self._record("upsert", tuple(ids))

    def delete(self, ids):
        self._record("delete", tuple(ids))

    def clear(self):
        self._record("clear")

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        self._record("search")
        return [("from-me", 1.0, None)]

    def get(self, doc_id):
        self._record("get", doc_id)
        return {"who": "me"}

    def exists(self, doc_id):
        self._record("exists", doc_id)
        return True

    def count(self):
        return self._count


def dual(strict=False, mirror_fails=False):
    read, mirror = FakeStore(count=7), FakeStore(fails=mirror_fails, count=3)
    return DualVectorStore(read, mirror, strict=strict), read, mirror


def test_a_write_goes_to_both():
    store, read, mirror = dual()
    store.upsert(["a"], [[1.0]], [{"k": 1}])
    assert [name for name, _args in read.calls] == ["upsert"]
    assert [name for name, _args in mirror.calls] == ["upsert"]


def test_a_delete_goes_to_both():
    store, read, mirror = dual()
    store.delete(["a"])
    assert read.calls[0][0] == "delete" and mirror.calls[0][0] == "delete"


def test_a_clear_goes_to_both():
    store, read, mirror = dual()
    store.clear()
    assert read.calls[0][0] == "clear" and mirror.calls[0][0] == "clear"


@pytest.mark.parametrize("method, args", [("search", ([1.0],)), ("get", ("a",)), ("exists", ("a",))])
def test_a_read_goes_only_to_the_read_backend(method, args):
    store, read, mirror = dual()
    getattr(store, method)(*args)
    assert len(read.calls) == 1
    assert mirror.calls == []


def test_count_answers_for_the_read_backend_and_mirror_count_for_the_other():
    store, _read, _mirror = dual()
    assert store.count() == 7
    assert store.mirror_count() == 3


def test_a_failing_mirror_is_a_warning_not_a_failed_ingest(caplog):
    """The image is embedded and indexed; only the backup is behind. Throwing
    away a paid-for embedding because the mirror was unreachable is worse."""
    store, _read, _mirror = dual(mirror_fails=True)
    with caplog.at_level("WARNING"):
        store.upsert(["a"], [[1.0]], None)
    assert "mirror_vectors" in caplog.text


def test_a_failing_mirror_raises_when_strict():
    store, _read, _mirror = dual(strict=True, mirror_fails=True)
    with pytest.raises(MirrorWriteError, match="mirror"):
        store.upsert(["a"], [[1.0]], None)


def test_a_failing_read_backend_always_raises_and_skips_the_mirror():
    """Not "the mirror has it, carry on": the corpus does not, so the caller has
    to know the vector is not searchable."""
    read, mirror = FakeStore(fails=True), FakeStore()
    store = DualVectorStore(read, mirror)
    with pytest.raises(RuntimeError, match="refused"):
        store.upsert(["a"], [[1.0]], None)
    assert mirror.calls == []


# --- choosing a backend -------------------------------------------------------


def settings_with(**overrides):
    from app.config import Settings

    # `record_db_host` is a default here because `postgres` and `both` keep
    # their vectors in `image_vectors`, a table in the record database, and are
    # refused without one -- see test_a_local_backend_needs_a_record_database.
    # The tests in this section are about which STORE was chosen, so the host
    # being present is scaffolding rather than the subject.
    values = {
        "gemini_api_key": "k",
        "pinecone_api_key": "p",
        "record_db_host": "db.example.com",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_the_default_is_pinecone_alone():
    """An install that has not asked for a mirror does not silently get one."""
    assert settings_with().vector_backend == "pinecone"


def test_a_misspelled_backend_is_refused_at_startup():
    """`postgresql` would otherwise fall through to Pinecone alone -- an install
    running with no mirror while its .env says it has one."""
    with pytest.raises(ValueError, match="must be one of"):
        settings_with(vector_backend="postgresql")


def test_reading_a_backend_that_is_never_written_is_refused():
    """It would search an empty table and answer "no match" to everything, which
    in a fraud check is the failure that looks most like a pass."""
    with pytest.raises(ValueError, match="never writes it"):
        settings_with(vector_backend="pinecone", vector_read_backend="postgres")


def test_pinecone_without_a_key_is_refused_at_startup_not_at_first_embed():
    with pytest.raises(ValueError, match="PINECONE_API_KEY is empty"):
        settings_with(vector_backend="both", pinecone_api_key="")


def test_postgres_alone_needs_no_pinecone_key():
    settings = settings_with(
        vector_backend="postgres", vector_read_backend="postgres", pinecone_api_key=None
    )
    assert settings.vector_backend == "postgres"


def test_a_local_backend_needs_a_record_database():
    """`image_vectors` is a table in `uzi_image_analysis`, so it needs the host.

    There is no SQLite file behind this any more. Without the check, an install
    with `VECTOR_BACKEND=postgres` and no `RECORD_DB_HOST` starts cleanly and
    then cannot store a single vector -- so it is refused at startup, where the
    Pinecone key is refused, and for the same reason.
    """
    for backend, read in (("postgres", "postgres"), ("both", "pinecone")):
        with pytest.raises(ValueError, match="RECORD_DB_HOST is empty"):
            settings_with(
                vector_backend=backend, vector_read_backend=read, record_db_host=None
            )

    # Pinecone alone is untouched: it stores nothing locally, so an install with
    # no record database at all is still valid -- it just keeps no logs.
    assert settings_with(record_db_host=None).vector_backend == "pinecone"

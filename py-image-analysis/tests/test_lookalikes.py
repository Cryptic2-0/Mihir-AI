"""Look-alikes: pairs of stored photographs 90% or more alike, found through pgvector."""
import math

import pytest

from app.core import lookalikes
from app.core.vector_store_pg import PgVectorStore

DIM = 1536
TABLES = ("image_lookalikes", "image_lookalike_runs", "image_vectors", "visit_points", "image_urls")


def vec(*head):
    """A unit vector in the shipped width, its first values `head`, the rest zero."""
    values = list(head) + [0.0] * (DIM - len(head))
    norm = math.sqrt(sum(one * one for one in values))
    return [one / norm for one in values]


def alike(cosine):
    """A unit vector whose cosine with vec(1) is `cosine`."""
    return vec(cosine, math.sqrt(1 - cosine * cosine))


@pytest.fixture
def db(record_tables):
    for table in TABLES:
        record_tables.execute(f"DELETE FROM {table}")
    store = PgVectorStore(namespace="", database=record_tables)
    if not store.indexed:
        pytest.skip("this server has no pgvector")
    yield record_tables
    for table in TABLES:
        record_tables.execute(f"DELETE FROM {table}")


def put(db, image_id, vector, *, dh_id=None, dealer="", user="", date="2026-10-01"):
    """One stored photograph: its vector, its link and, given a visit, the visit."""
    url = f"https://x/{image_id}.png"
    PgVectorStore(namespace="", database=db).upsert([image_id], [vector], [{"source_url": url}])
    db.execute("INSERT INTO image_urls (url_sha256, source_url, image_id) VALUES (%s, %s, %s)",
               (image_id.ljust(64, "0")[:64], url, image_id))
    if dh_id is not None:
        db.execute("INSERT INTO visit_points (dh_id, source_url, visit_date, latitude, longitude, "
                   "dealer_id, post_user) VALUES (%s, %s, %s, 22.5, 88.3, %s, %s)",
                   (dh_id, url, date, dealer, user))


def stored(db):
    return {(row["image_a"], row["image_b"]): round(row["similarity"], 3)
            for row in db.select("SELECT image_a, image_b, similarity FROM image_lookalikes")}


def test_a_pair_at_or_above_the_bar_is_stored_once_and_one_below_is_not(db):
    put(db, "img-b", vec(1))
    put(db, "img-a", alike(0.95))
    put(db, "img-c", vec(0.8, 0, 0.6))          # 80% like img-b, 76% like img-a

    result = lookalikes.fill(db, batch=2)

    assert stored(db) == {("img-a", "img-b"): 0.95}
    assert result.photos == 3


def test_each_side_carries_its_earliest_filing(db):
    put(db, "img-a", vec(1), dh_id=10, dealer="233", user="4666", date="2026-09-01")
    put(db, "img-b", alike(0.97), dh_id=20, dealer="234", user="4666", date="2026-09-08")
    db.execute("INSERT INTO visit_points (dh_id, source_url, visit_date, latitude, longitude, "
               "dealer_id, post_user) VALUES (30, 'https://x/img-b.png', '2026-10-01', 0, 0, '235', '9')")

    lookalikes.fill(db)

    row = db.select("SELECT * FROM image_lookalikes")[0]
    assert (row["a_dh_id"], row["a_dealer_id"], row["a_post_user"]) == (10, "233", "4666")
    assert (row["b_dh_id"], row["b_dealer_id"], row["b_visit_date"]) == (20, "234", "2026-09-08")
    assert row["b_url"] == "https://x/img-b.png"


def test_the_list_counts_different_and_same_ihb_pairs_and_narrows_by_scope(db):
    put(db, "img-a", vec(1), dh_id=1, dealer="233", user="1")
    put(db, "img-b", alike(0.99), dh_id=2, dealer="234", user="1")   # another IHB
    put(db, "img-c", vec(0, 1), dh_id=3, dealer="300", user="2")
    put(db, "img-d", vec(0, 1, 0.1), dh_id=4, dealer="300", user="2")  # the same IHB
    lookalikes.fill(db)

    page = lookalikes.list_pairs(db, scope="different_ihb")
    assert page["counts"] == {"pairs": 2, "photos": 4, "different_ihb": 1, "same_ihb": 1}
    assert page["total"] == 1
    assert (page["pairs"][0]["a"]["image_id"], page["pairs"][0]["b"]["image_id"]) == ("img-a", "img-b")
    assert page["pairs"][0]["same_employee"] is True

    assert lookalikes.list_pairs(db, ihb="300")["total"] == 1


def test_a_photographs_lookalikes_are_named_from_its_own_side(db):
    put(db, "img-a", vec(1))
    put(db, "img-b", alike(0.95))
    put(db, "img-c", alike(0.92))
    lookalikes.fill(db)

    others = lookalikes.lookalikes_of(db, "img-c")

    # img-b and img-c lean the same way off img-a, so they are closer to each other.
    assert [one["image_id"] for one in others] == ["img-b", "img-a"]
    assert [round(one["similarity"], 2) for one in others] == [1.0, 0.92]
    assert all(one["this"]["image_id"] == "img-c" for one in others)


def test_a_new_run_reads_only_what_was_embedded_since_the_last(db):
    put(db, "img-a", vec(1))
    put(db, "img-b", alike(0.95))
    first = lookalikes.fill(db)
    run = lookalikes.last_run(db)
    assert run["finished_at"] is not None and run["scanned_to"] is not None

    db.execute("UPDATE image_vectors SET updated_at = updated_at + interval '1 hour' WHERE doc_id = 'img-a'")
    again = lookalikes.fill(db, since=run["scanned_to"])

    assert first.photos == 2 and again.photos == 1
    assert stored(db) == {("img-a", "img-b"): 0.95}


def test_a_bad_scope_is_refused():
    with pytest.raises(ValueError):
        lookalikes.list_pairs(None, scope="nonsense")


def test_a_pair_is_keyed_smaller_id_first():
    assert lookalikes.pair_key("img-b", "img-a") == ("img-a", "img-b")

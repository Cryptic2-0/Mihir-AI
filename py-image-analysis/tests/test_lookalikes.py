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

    result = lookalikes.fill(db, batch=2, min_similarity=0.90)

    assert stored(db) == {("img-a", "img-b"): 0.95}
    assert result.photos == 3


def test_each_side_carries_its_earliest_filing(db):
    put(db, "img-a", vec(1), dh_id=10, dealer="233", user="4666", date="2026-09-01")
    put(db, "img-b", alike(0.97), dh_id=20, dealer="234", user="4666", date="2026-09-08")
    db.execute("INSERT INTO visit_points (dh_id, source_url, visit_date, latitude, longitude, "
               "dealer_id, post_user) VALUES (30, 'https://x/img-b.png', '2026-10-01', 0, 0, '235', '9')")

    lookalikes.fill(db, min_similarity=0.90)

    row = db.select("SELECT * FROM image_lookalikes")[0]
    assert (row["a_dh_id"], row["a_dealer_id"], row["a_post_user"]) == (10, "233", "4666")
    assert (row["b_dh_id"], row["b_dealer_id"], row["b_visit_date"]) == (20, "234", "2026-09-08")
    assert row["b_url"] == "https://x/img-b.png"


def test_the_list_is_one_row_per_picture_most_duplicates_first(db):
    put(db, "img-a", vec(1), dh_id=1, dealer="233", user="1")
    put(db, "img-b", alike(0.99), dh_id=2, dealer="234", user="1")   # another IHB
    put(db, "img-e", vec(0.97, -0.2431), dh_id=5, dealer="235", user="1")  # 97% like a, 93% like b
    put(db, "img-c", vec(0, 1), dh_id=3, dealer="300", user="2")
    put(db, "img-d", vec(0, 1, 0.1), dh_id=4, dealer="300", user="2")  # the same IHB
    lookalikes.fill(db, min_similarity=0.95)

    page = lookalikes.list_pictures(db, min_similarity=0.95)

    assert [row["image"]["image_id"] for row in page["pictures"]] == ["img-a", "img-c"]
    first = page["pictures"][0]
    assert first["count"] == 2
    assert [one["image_id"] for one in first["duplicates"]] == ["img-b", "img-e"]
    assert first["ihbs"] == 3 and first["employees"] == 1
    assert page["counts"] == {"pictures": 2, "photos": 5, "different_ihbs": 1, "same_ihb": 1,
                              "same_employee": 2, "different_employees": 0}
    assert page["total"] == 2

    def shown(**filters):
        return [row["image"]["image_id"]
                for row in lookalikes.list_pictures(db, min_similarity=0.95, **filters)["pictures"]]

    assert shown(ihbs="different") == ["img-a"]
    assert shown(ihbs="same") == ["img-c"]
    assert shown(employees="same") == ["img-a", "img-c"]
    assert shown(employees="different") == []
    assert shown(ihbs="different", employees="same") == ["img-a"]   # one employee, several IHBs
    assert lookalikes.list_pictures(db, min_similarity=0.95, ihb="300")["total"] == 1
    assert lookalikes.list_pictures(db, min_similarity=0.95, employee="2")["total"] == 1


def test_a_photographs_lookalikes_are_named_from_its_own_side(db):
    put(db, "img-a", vec(1))
    put(db, "img-b", alike(0.95))
    put(db, "img-c", alike(0.92))
    lookalikes.fill(db, min_similarity=0.90)

    others = lookalikes.lookalikes_of(db, "img-c", min_similarity=0.90)

    # img-b and img-c lean the same way off img-a, so they are closer to each other.
    assert [one["image_id"] for one in others] == ["img-b", "img-a"]
    assert [round(one["similarity"], 2) for one in others] == [1.0, 0.92]
    assert all(one["this"]["image_id"] == "img-c" for one in others)


def test_a_new_run_reads_only_what_was_embedded_since_the_last(db):
    put(db, "img-a", vec(1))
    put(db, "img-b", alike(0.95))
    first = lookalikes.fill(db, min_similarity=0.90)
    run = lookalikes.last_run(db)
    assert run["finished_at"] is not None and run["scanned_to"] is not None

    db.execute("UPDATE image_vectors SET updated_at = updated_at + interval '1 hour' WHERE doc_id = 'img-a'")
    again = lookalikes.fill(db, since=run["scanned_to"], min_similarity=0.90)

    assert first.photos == 2 and again.photos == 1
    assert stored(db) == {("img-a", "img-b"): 0.95}


def test_a_picture_listed_as_a_duplicate_never_gets_a_row_of_its_own():
    # a has three duplicates; b is one of them and has a fourth picture, e, of its own.
    pairs = [("a", "b", 0.99), ("a", "c", 0.97), ("a", "d", 0.96), ("b", "e", 0.98)]

    rows = lookalikes.rank(pairs)

    assert [row["image_id"] for row in rows] == ["a", "e"]
    assert [one for one, _ in rows[0]["duplicates"]] == ["b", "c", "d"]
    # e is not a duplicate of a, so it still gets its row; b is shown under it but not listed again.
    assert rows[1]["duplicates"] == [("b", 0.98)]


def test_a_filter_it_does_not_know_is_refused():
    with pytest.raises(ValueError):
        lookalikes.list_pictures(None, ihbs="nonsense")


def test_ties_go_to_the_picture_with_the_closest_duplicate():
    rows = lookalikes.rank([("a", "b", 0.95), ("c", "d", 0.99)])
    assert [row["image_id"] for row in rows] == ["c", "a"]


def test_a_pair_is_keyed_smaller_id_first():
    assert lookalikes.pair_key("img-b", "img-a") == ("img-a", "img-b")


def test_a_stopped_run_resumes_after_the_last_photograph_it_read(db):
    put(db, "img-a", vec(1))
    put(db, "img-b", alike(0.97))
    put(db, "img-c", vec(0, 1))

    first = lookalikes.fill(db, min_similarity=0.95, batch=1, limit=1)
    resumed = lookalikes.fill(db, min_similarity=0.95, after=first.last_id)

    assert first.last_id == "img-a"
    assert resumed.photos == 2 and resumed.last_id == "img-c"
    assert stored(db) == {("img-a", "img-b"): 0.97}

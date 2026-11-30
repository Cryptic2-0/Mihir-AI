"""The Verdict list's faster SQL answers exactly what the old SQL answered.

Every rewrite in `app/core/comparison_record.py` that changed HOW a filter finds
its rows (2026-11-30) is pinned here by running the OLD statement, copied below as
it stood, beside the new one on the same seeded rows and asserting the same ids.
A rewrite that is quicker and wrong is worse than a slow one: the worklist is the
reviewers' whole job.
"""
import random
import re

import pytest

from app.core import comparison_record as cr
from app.core.migrations import RECORD_MIGRATIONS
from app.core.url_record import url_key

T = cr.TABLE

# --- the OLD statements, exactly as they stood before 2026-11-30 -------------------


def old_review_sql(decision: str, one_per_photo: bool = True) -> str:
    keep = (
        "(r.subject = '' OR (("
        "  (r.source_url <> '' AND r.source_url = c.left_url)"
        "  OR r.comparison_id = c.comparison_id)"
        "  AND (r.dealer_id = '' OR c.left_dealer_id = '' OR r.dealer_id = c.left_dealer_id)"
        "  AND (r.visit_date = '' OR c.left_visit_date IS NULL"
        "       OR LEFT(r.visit_date, 10) = c.left_visit_date::text)))"
    )
    if one_per_photo:
        keep += (
            " AND (r.comparison_id = c.comparison_id"
            "   OR (COALESCE(TRIM(r.comparison_id), '') = '' AND NOT EXISTS ("
            f"      SELECT 1 FROM {T} o WHERE o.left_url_sha256 = c.left_url_sha256"
            "      AND (COALESCE(o.similarity, -2) > COALESCE(c.similarity, -2)"
            "           OR (COALESCE(o.similarity, -2) = COALESCE(c.similarity, -2)"
            "               AND o.comparison_id < c.comparison_id)))))"
        )
    return (
        f"{T}.comparison_id IN ("
        f"SELECT c.comparison_id FROM image_reviews r JOIN {T} c ON c.left_image_id = r.image_id "
        f"WHERE r.image_id <> '' AND {decision} AND {keep} "
        "UNION "
        "SELECT c.comparison_id FROM image_reviews r "
        "JOIN image_urls u ON u.image_id = r.image_id AND u.image_id <> '' "
        f"JOIN {T} c ON c.left_url_sha256 = u.url_sha256 "
        f"WHERE {decision} AND {keep})"
    )


OLD_AWAITING = old_review_sql("r.decision IS NULL")
OLD_DECIDED = old_review_sql("r.decision IS NOT NULL")
OLD_RULED = old_review_sql("r.decision IS NOT NULL", one_per_photo=False)

OLD_NAMED_PAIR = (
    f"{T}.comparison_id IN ("
    "SELECT DISTINCT ON (c.left_url_sha256) c.comparison_id "
    f"FROM {T} c LEFT JOIN submission_verdicts s ON s.comparison_id = c.comparison_id "
    "  AND (s.image_id = NULLIF(c.left_image_id, '') OR (COALESCE(c.left_image_id, '') = '' "
    "       AND s.image_id IN (SELECT u.image_id FROM image_urls u "
    "                          WHERE u.url_sha256 = c.left_url_sha256 AND u.image_id <> ''))) "
    "ORDER BY c.left_url_sha256, (s.comparison_id IS NULL), COALESCE(c.similarity, -2) DESC, "
    "c.comparison_id)"
)


def old_pipeline_sql(state: str) -> tuple:
    return (
        "EXISTS (SELECT 1 FROM image_pipeline p WHERE p.state = %s AND ("
        f"p.image_id = NULLIF({T}.left_image_id, '') OR ("
        f"COALESCE({T}.left_image_id, '') = '' AND (p.source_url = {T}.left_url OR "
        f"p.image_id IN (SELECT u.image_id FROM image_urls u WHERE u.url_sha256 = {T}.left_url_sha256)))))"
        f" AND {OLD_NAMED_PAIR}",
        [state],
    )


def old_needs_person_sql() -> str:
    flag = cr._flag_predicate()[0]
    return f"((({flag}) OR {OLD_AWAITING}) AND NOT {OLD_RULED})"


# --- a seeded world awkward in every way the filters care about --------------------

SEEDS = (11, 23, 47)
STATES = ("in_review", "cleared", "closed", "corpus")


def _ids(db, where: str, params=()) -> set:
    return {row["comparison_id"].strip()
            for row in db.select(f"SELECT comparison_id FROM {T} WHERE {where}", list(params))}


def _empty(db):
    for table in (T, "image_reviews", "image_urls", "image_pipeline", "submission_verdicts",
                  "image_verdicts"):
        db.execute(f"DELETE FROM {table}")


def seed_world(db, seed: int) -> None:
    """About 70 pairs over 14 photographs, with reviews, links, pipeline rows and
    verdicts, drawn so every branch of the old statements is exercised."""
    rng = random.Random(seed)
    store = cr.ComparisonRecordStore(db)
    _empty(db)
    every_pair: list = []
    for i in range(14):
        url = f"https://t.invalid/{seed}/p{i}.png"
        sha = url_key(url)
        image_id = f"img-{seed}-{i}"
        # Most photographs have a link row; some carry no image id there.
        if rng.random() < 0.85:
            db.execute("INSERT INTO image_urls (url_sha256, source_url, image_id) VALUES (%s, %s, %s)",
                       (sha, url, image_id if rng.random() < 0.85 else ""))
        pairs = []
        for j in range(rng.randint(1, 7)):
            right = f"https://t.invalid/{seed}/r{i}-{j}.png"
            record = {
                "left_url": url, "right_url": right,
                "left_image_id": image_id if rng.random() < 0.6 else "",
                "similarity": rng.choice([0.91, 0.8, 0.8, 0.55, None]),
                "verdict": rng.choice(["same_photo", "different", "close"]),
                "pair": rng.choice(["same_photo", "", "", "different_photo"]),
                "dealer_match": rng.choice(["too_different", "", "", "consistent"]),
                "left_dealer_id": rng.choice(["D1", "D2", ""]),
                "left_visit_date": rng.choice(["2026-10-01", "2026-10-02", None]),
                "left_post_user": rng.choice(["E1", "E2"]),
                "compared_at": f"2026-11-{rng.randint(1, 28):02d} {rng.randint(0, 23):02d}:00:00",
            }
            record["dealer_id"] = record["left_dealer_id"]
            pairs.append(store.put(record)["comparison_id"])
        every_pair.extend(pairs)
        # Reviews: none, one or two per photograph, open or ruled, naming a pair,
        # another photograph's pair, or none, and scoped by subject or not.
        for k in range(rng.choice([0, 1, 1, 2])):
            # Including a pair of ANOTHER photograph: the review must not reach it.
            named = rng.choice(["", "", rng.choice(pairs), "f" * 64,
                                rng.choice(every_pair or pairs)])
            db.execute(
                "INSERT INTO image_reviews (image_id, subject, source_url, dealer_id, visit_date, "
                "comparison_id, decision) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (image_id, rng.choice(["", f"visit:{k}"]) if k == 0 else f"visit:{k}",
                 rng.choice([url, "", "https://t.invalid/other.png"]),
                 rng.choice(["", "D1", "D2"]), rng.choice(["", "2026-10-01", "2026-10-02 09:00:00"]),
                 named, rng.choice([None, None, 0, 1])),
            )
        if rng.random() < 0.8:
            db.execute(
                "INSERT INTO image_pipeline (image_id, state, source_url) VALUES (%s, %s, %s)",
                (image_id, rng.choice(STATES), rng.choice([url, url, ""])),
            )
        if rng.random() < 0.6:
            db.execute(
                "INSERT INTO submission_verdicts (image_id, subject, state, comparison_id) "
                "VALUES (%s, %s, %s, %s)",
                (image_id, "", "done", rng.choice([rng.choice(pairs), "", "e" * 64])),
            )
    # A pipeline row with no image id, matched only by its link.
    db.execute("INSERT INTO image_pipeline (image_id, state, source_url) VALUES ('', 'in_review', %s)",
               (f"https://t.invalid/{seed}/p0.png",))
    # Verdict logs, several per photograph, so "the NEWEST verdict's rules" is the
    # one that counts; one with no image id, and empty or blank rule lists.
    vrng = random.Random(seed * 7)
    for i in range(14):
        for k in range(vrng.randint(0, 3)):
            rules = vrng.choice([
                "", "[]", '[{"id": "copy_of_other_account"}]',
                '[{"id": "copy_of_other_account"}, {"id": "photographed_off_a_screen"}]',
                '[{"id": "photographed_off_a_screen"}]',
            ])
            db.execute(
                "INSERT INTO image_verdicts (verdict_id, image_id, judged_at, rules) VALUES (%s, %s, %s, %s)",
                (f"{seed:02d}{i:02d}{k:02d}".ljust(64, "0"), f"img-{seed}-{i}" if vrng.random() < 0.95 else "",
                 vrng.choice([f"2026-11-{vrng.randint(1, 28):02d} 10:00:00", None]), rules),
            )


@pytest.fixture
def world(record_tables):
    yield record_tables
    _empty(record_tables)

# --- Task 1: the flag predicate and the indexes that serve it ----------------------


def test_the_flag_predicate_has_no_parameters_and_only_safe_literals():
    sql, params = cr._flag_predicate()
    assert params == []
    for rule in cr.FLAG_RULES:
        for value in rule["values"]:
            assert re.fullmatch(r"[a-z_]+", value), value
            assert f"'{value}'" in sql
    one, one_params = cr._flag_predicate("too_similar")
    assert one_params == [] and "'same_photo'" in one and "too_different" not in one


def test_the_flagged_index_predicate_is_the_code_predicate():
    """A partial index is used only when the query states its predicate, so the
    migration and the code must say the same words."""
    step = (RECORD_MIGRATIONS / "0008_comparisons_list_indexes.sql").read_text(encoding="utf-8")
    assert cr._flag_predicate()[0] in step
    assert "image_comparisons_idx_list_order" in step
    assert "(compared_at IS NULL), compared_at DESC, comparison_id" in step
    assert cr._ORDER_BY == "ORDER BY compared_at IS NULL, compared_at DESC, comparison_id ASC"


# --- Task 2: the review sets --------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_review_sets_match_the_old_sql_on_seeded_rows(world, seed):
    seed_world(world, seed)
    for old, new in ((OLD_AWAITING, cr._AWAITING_SQL), (OLD_DECIDED, cr._DECIDED_SQL),
                     (OLD_RULED, cr._RULED_SQL)):
        expected = _ids(world, old)
        assert _ids(world, new) == expected
    # The seed is not vacuous: each set holds something.
    assert _ids(world, OLD_AWAITING) and _ids(world, OLD_RULED)


# --- Task 3: "Needs a look" ------------------------------------------------------------

EXTRA_FILTERS = (
    {},
    {"dealer_ids": ["D1"]},
    {"dealer_id": "D2"},
    {"post_user": "E1"},
    {"flag": "too_similar"},
    {"dealer_ids": ["D1", "D2"], "post_user": "E2", "flag": "too_different"},
)


def _old_where(store, needs_person: bool, extra: dict) -> tuple:
    where, params = store._where(**extra)
    clause = old_needs_person_sql() if needs_person else f"NOT {old_needs_person_sql()}"
    return (f"{clause} AND {where[len('WHERE '):]}" if where else clause), params


@pytest.mark.parametrize("seed", SEEDS)
def test_needs_person_matches_the_old_sql_with_and_without_other_filters(world, seed):
    seed_world(world, seed)
    store = cr.ComparisonRecordStore(world)
    seen_any = False
    for extra in EXTRA_FILTERS:
        for wanted in (True, False):
            old, old_params = _old_where(store, wanted, extra)
            expected = _ids(world, old, old_params)
            new, new_params = store._where(needs_person=wanted, **extra)
            assert _ids(world, new[len("WHERE "):], new_params) == expected, (extra, wanted)
            assert store.count(needs_person=wanted, **extra) == len(expected)
            seen_any = seen_any or bool(expected and wanted)
    assert seen_any


# --- Task 4: the pipeline-state tabs -------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_pipeline_state_matches_the_old_sql_on_seeded_rows(world, seed):
    seed_world(world, seed)
    store = cr.ComparisonRecordStore(world)
    seen_any = False
    for state in STATES + ("nowhere",):
        old, old_params = old_pipeline_sql(state)
        expected = _ids(world, old, old_params)
        new, new_params = store._where(pipeline_state=state)
        assert _ids(world, new[len("WHERE "):], new_params) == expected, state
        seen_any = seen_any or bool(expected)
    assert seen_any


# --- Task 4b: one fraud type (a verdict rule that fired) ------------------------------


def old_rule_sql() -> str:
    return (
        "COALESCE(NULLIF((SELECT v.rules FROM image_verdicts v WHERE v.image_id = COALESCE("
        f"NULLIF({T}.left_image_id, ''), (SELECT u.image_id FROM image_urls u "
        f"WHERE u.url_sha256 = {T}.left_url_sha256 AND u.image_id <> '' LIMIT 1)) "
        "ORDER BY v.judged_at DESC NULLS LAST, v.verdict_id LIMIT 1), ''), '[]')::jsonb @> %s::jsonb"
    )


@pytest.mark.parametrize("seed", SEEDS)
def test_rule_filter_matches_the_old_sql_on_seeded_rows(world, seed):
    import json

    seed_world(world, seed)
    store = cr.ComparisonRecordStore(world)
    seen_any = False
    for rule in ("copy_of_other_account", "photographed_off_a_screen", "no_such_rule"):
        expected = _ids(world, old_rule_sql(), [json.dumps([{"id": rule}])])
        new, new_params = store._where(rule=rule)
        assert _ids(world, new[len("WHERE "):], new_params) == expected, rule
        seen_any = seen_any or bool(expected)
    assert seen_any


# --- Task 5: the counters in one statement -----------------------------------------------


class _Counting:
    """The test database, counting the statements read through it."""

    def __init__(self, db):
        self._db, self.reads = db, 0

    def select(self, *args, **kwargs):
        self.reads += 1
        return self._db.select(*args, **kwargs)

    def select_one(self, *args, **kwargs):
        self.reads += 1
        return self._db.select_one(*args, **kwargs)

    def scalar(self, *args, **kwargs):
        self.reads += 1
        return self._db.scalar(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._db, name)


@pytest.mark.parametrize("seed", SEEDS)
def test_tallies_equal_the_separate_counts_in_one_statement(world, seed):
    seed_world(world, seed)
    store = cr.ComparisonRecordStore(world)
    for number, ids, post_user in ((None, None, None), ("D1", None, None), (None, ["D2"], "E1"),
                                   (None, [], None), (None, None, "E2")):
        expected = {
            "flag_mix": store.flag_mix(number, ids),
            "flagged_total": store.count(None, number, ids, None, True, post_user=post_user),
            "awaiting_total": store.count(None, number, ids, None, None, None, True, post_user=post_user),
            "needs_person_total": store.count(None, number, ids, None, None, None, None, True,
                                              post_user=post_user),
            "decided_total": store.count(None, number, ids, decided=True, post_user=post_user),
            "checked_total": store.count(None, number, ids, None, None, post_user=post_user),
        }
        counting = _Counting(world)
        got = cr.ComparisonRecordStore(counting).tallies(number, ids, post_user)
        assert got == expected, (number, ids, post_user)
        assert counting.reads == 1
        if number is None and ids is None and post_user is None:
            assert got["flagged_total"] and got["awaiting_total"] and got["checked_total"], got

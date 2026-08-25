"""The radix sort, against the ordering it claims to produce.

A sort is the one component where "it looks right on the screen" is not
evidence: a ranking that is subtly wrong shows a plausible list in the wrong
order, and nothing about it reads as broken. So every test here compares the
radix output against `sorted()` on the same key -- the reference implementation
Python already ships -- over inputs chosen to break the specific things an LSD
radix sort gets wrong: an unstable pass, a key wider than the pass count, a
negative or out-of-range key indexing a bucket from the wrong end.
"""
import random

import pytest

from app.core import radix


# --- quantise -----------------------------------------------------------------


def test_quantise_maps_the_unit_interval_onto_the_scale():
    assert radix.quantise(0.0) == 0
    assert radix.quantise(1.0) == radix.SCALE
    assert radix.quantise(0.9412039) == 941204


def test_quantise_clamps_rather_than_producing_a_negative_bucket():
    """A float32 cosine can land a hair outside [0, 1]; a negative key would
    index `buckets[-1]` and silently rank the worst match as the best."""
    assert radix.quantise(-0.0001) == 0
    assert radix.quantise(1.0001) == radix.SCALE


def test_quantise_sends_nan_to_the_bottom():
    assert radix.quantise(float("nan")) == 0


# --- radix_sort ---------------------------------------------------------------


def test_sorts_the_same_way_sorted_does():
    numbers = [random.randrange(0, 1_000_000) for _ in range(500)]
    ordered = radix.radix_sort(numbers, lambda n: n, max_key=1_000_000)
    assert ordered == sorted(numbers)


def test_descending_reverses_the_whole_order():
    numbers = [random.randrange(0, 5000) for _ in range(200)]
    ordered = radix.radix_sort(numbers, lambda n: n, max_key=5000, descending=True)
    assert ordered == sorted(numbers, reverse=True)


@pytest.mark.parametrize("size", [0, 1, 2, 3])
def test_short_inputs(size):
    numbers = list(range(size, 0, -1))
    assert radix.radix_sort(numbers, lambda n: n, max_key=size) == sorted(numbers)


def test_every_pass_is_stable():
    """LSD is only correct if each pass preserves the last one's order.

    Records sharing a key must come out in the order they went in; if they do
    not, the low digits an earlier pass sorted have been undone and the result
    is wrong for any key wider than one byte.
    """
    items = [(n % 4, index) for index, n in enumerate(range(400))]
    ordered = radix.radix_sort(items, lambda item: item[0], max_key=4)
    assert ordered == sorted(items, key=lambda item: item[0])
    # Within each key, the original index is still ascending.
    for key in range(4):
        run = [index for group, index in ordered if group == key]
        assert run == sorted(run)


def test_a_key_wider_than_one_byte_still_sorts():
    """The pass count comes from `max_key`. A key needing three passes that got
    one would come back sorted by its low byte alone -- which is sorted-looking
    and wrong."""
    numbers = [n * 1013 for n in range(300)]
    random.shuffle(numbers)
    assert radix.radix_sort(numbers, lambda n: n, max_key=max(numbers)) == sorted(numbers)


def test_all_keys_equal_keeps_the_input_order():
    items = list(range(50))
    assert radix.radix_sort(items, lambda _: 7, max_key=7) == items


def test_passes_for_counts_base_256_digits():
    assert radix.passes_for(0) == 1
    assert radix.passes_for(255) == 1
    assert radix.passes_for(256) == 2
    assert radix.passes_for(65_535) == 2
    assert radix.passes_for(65_536) == 3


# --- the packed key -----------------------------------------------------------


class Row:
    """A candidate, reduced to the two fields the ranking reads."""

    def __init__(self, score, distance):
        self.score = score
        self.distance = distance

    def __repr__(self):  # pragma: no cover - test output only
        return f"Row({self.score}, {self.distance})"


def _score(row):
    return row.score


def _distance(row):
    return row.distance


def test_rank_orders_by_score_descending():
    rows = [Row(0.10, 5), Row(0.99, 5), Row(0.55, 5)]
    assert [row.score for row in radix.rank(rows, _score, _distance)] == [0.99, 0.55, 0.10]


def test_a_tied_score_is_broken_by_the_nearer_one():
    """Two selfies inside one geofence scoring alike is the expected input, not
    an edge case, and without a stated tie-break their order would fall out of
    whatever order MySQL returned the rows in."""
    rows = [Row(0.9, 400), Row(0.9, 12), Row(0.9, 90)]
    assert [row.distance for row in radix.rank(rows, _score, _distance)] == [12, 90, 400]


def test_an_unknown_distance_loses_the_tie_break():
    """A distance nobody recorded is not a short one."""
    rows = [Row(0.9, None), Row(0.9, 800)]
    assert [row.distance for row in radix.rank(rows, _score, _distance)] == [800, None]


def test_score_outranks_distance():
    """The score is the high half of the packed key: a worse match ten metres
    away must not beat a better one a kilometre out."""
    rows = [Row(0.50, 1), Row(0.95, 900)]
    assert [row.score for row in radix.rank(rows, _score, _distance)] == [0.95, 0.50]


def test_a_distance_beyond_the_tiebreak_ceiling_still_sorts():
    rows = [Row(0.8, radix.TIEBREAK_MAX * 5), Row(0.8, 10)]
    ordered = radix.rank(rows, _score, _distance)
    assert ordered[0].distance == 10


# --- benchmark ----------------------------------------------------------------


def _scored(rows, top_k):
    """`benchmark` over the default ordering, which is what the area search's
    `score` sort hands it."""
    key, ceiling = radix.packed_key(_score, _distance)
    return radix.benchmark(rows, key, ceiling, top_k)


def test_benchmark_returns_the_top_k_and_agrees_with_the_reference():
    rows = [Row(random.random(), random.randrange(0, 2000)) for _ in range(300)]
    head, report = _scored(rows, 10)

    assert len(head) == 10
    assert report["agrees_with_heapq"] is True
    assert report["items"] == 300
    assert report["top_k"] == 10
    assert report["algorithm"] == "radix"
    assert report["radix_ms"] >= 0
    assert report["heapq_ms"] >= 0

    key, _ = radix.packed_key(_score, _distance)
    assert [key(row) for row in head] == sorted((key(row) for row in rows), reverse=True)[:10]


def test_benchmark_asked_for_more_than_it_has():
    rows = [Row(0.5, 10), Row(0.6, 20)]
    head, report = _scored(rows, 50)
    assert [row.score for row in head] == [0.6, 0.5]
    assert report["agrees_with_heapq"] is True


def test_benchmark_over_an_empty_list():
    head, report = _scored([], 5)
    assert head == []
    assert report["items"] == 0
    assert report["agrees_with_heapq"] is True


def test_benchmark_counts_the_passes_of_the_key_it_was_given():
    """A wider key is more passes. The number on the screen is of the ordering
    actually run, not of the default one."""
    rows = [Row(0.5, 10), Row(0.6, 20)]
    narrow_key, narrow_ceiling = radix.pack(
        _score, _distance, primary_max=200, secondary_max=200
    )
    _, narrow = radix.benchmark(rows, narrow_key, narrow_ceiling, 2)
    _, wide = _scored(rows, 2)
    assert narrow["passes"] < wide["passes"]


# --- the digit halves ---------------------------------------------------------
#
# Every ordering the area search offers is two of these packed together, so what
# they have to guarantee is a direction (higher is better) and a floor for the
# value nobody recorded.


def test_nearness_is_higher_for_the_closer_row():
    assert radix.nearness(10) > radix.nearness(900)


def test_an_unknown_distance_sits_at_the_bottom():
    assert radix.nearness(None) == 0
    assert radix.nearness(float("nan")) == 0


def test_nearness_clamps_beyond_its_span():
    """A row further out than the span shares the floor with the unknown ones
    rather than wrapping into a big number."""
    assert radix.nearness(radix.TIEBREAK_MAX * 5) == 0


def test_recency_is_higher_for_the_newer_row():
    older = 1_700_000_000
    assert radix.recency(older + 86_400) > radix.recency(older)


def test_an_undated_row_sits_at_the_bottom():
    assert radix.recency(None) == 0
    assert radix.recency(float("nan")) == 0


def test_oldness_is_higher_for_the_older_row():
    older = 1_700_000_000
    assert radix.oldness(older) > radix.oldness(older + 86_400)


def test_oldness_reverses_recency_for_dated_rows():
    a, b = 1_700_000_000, 1_600_000_000
    assert (radix.recency(a) > radix.recency(b)) is (radix.oldness(a) < radix.oldness(b))


def test_an_undated_row_sits_at_the_bottom_of_both_directions():
    """The trap in inverting a key: `TIME_MAX - 0` is the largest number there
    is, so a blind inversion would put every undated row at the head of the
    oldest-first list."""
    assert radix.oldness(None) == 0
    assert radix.oldness(float("nan")) == 0
    assert radix.oldness(None) < radix.oldness(1_700_000_000)


def test_recency_is_minutes_not_seconds():
    """Seconds would buy a whole extra base-256 pass to order noise: a visit is
    dated to the minute at best."""
    assert radix.recency(1_700_000_000) == 1_700_000_000 // 60
    assert radix.recency(1_700_000_000) == radix.recency(1_700_000_030)


# --- pack ---------------------------------------------------------------------


def test_pack_lets_the_primary_decide():
    key, _ = radix.pack(
        lambda row: radix.nearness(row.distance),
        lambda row: radix.quantise(row.score),
        primary_max=radix.TIEBREAK_MAX,
        secondary_max=radix.SCALE,
    )
    near_and_bad = Row(0.10, 5)
    far_and_good = Row(0.99, 900)
    assert key(near_and_bad) > key(far_and_good)


def test_pack_breaks_a_tied_primary_with_the_secondary():
    key, _ = radix.pack(
        lambda row: radix.nearness(row.distance),
        lambda row: radix.quantise(row.score),
        primary_max=radix.TIEBREAK_MAX,
        secondary_max=radix.SCALE,
    )
    assert key(Row(0.9, 50)) > key(Row(0.4, 50))


def test_pack_clamps_a_secondary_out_of_range():
    """An over-range secondary would carry into the primary's digits and reorder
    the very thing that was supposed to decide."""
    key, ceiling = radix.pack(
        lambda row: row.score, lambda row: row.distance, primary_max=10, secondary_max=100
    )
    assert key(Row(5, 10_000)) == key(Row(5, 100))
    assert key(Row(5, 10_000)) < key(Row(6, 0))
    assert ceiling == 10 * 101 + 100

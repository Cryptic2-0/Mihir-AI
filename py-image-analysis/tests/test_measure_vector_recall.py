"""The recall script's free parts: the one-pass exact answer, and how it is compared."""
import importlib.util
from pathlib import Path

import numpy
import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "measure_vector_recall.py"
_spec = importlib.util.spec_from_file_location("measure_vector_recall", _PATH)
recall = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recall)


def unit(*values):
    array = numpy.asarray(values, dtype=numpy.float32)
    return array / numpy.linalg.norm(array)


def _corpus(vectors):
    ids = [f"p{n}" for n in range(len(vectors))]
    return ids, numpy.stack([unit(*v) for v in vectors])


def _batches(ids, matrix, size):
    for start in range(0, len(ids), size):
        yield ids[start:start + size], matrix[start:start + size]


def test_the_exact_pass_finds_each_querys_nearest_across_batch_boundaries():
    ids, matrix = _corpus([(1, n / 10, 0) for n in range(10)] + [(0, 1, 0), (0, 0, 1)])
    queries = numpy.stack([unit(1, 0, 0), unit(0, 0, 1)])

    found, scores = recall.exact_neighbours(_batches(ids, matrix, 3), queries, ["q0", "q1"], k=3)

    assert found[0] == ["p0", "p1", "p2"]
    assert found[1][0] == "p11" and scores[1][0] == pytest.approx(1.0)
    assert list(scores[0]) == sorted(scores[0], reverse=True)


def test_a_photograph_is_never_its_own_neighbour():
    ids, matrix = _corpus([(1, 0, 0), (1, 0.01, 0), (0, 1, 0)])
    found, _ = recall.exact_neighbours(_batches(ids, matrix, 2), matrix[:1], ["p0"], k=2)
    assert found[0] == ["p1", "p2"]


def test_a_corpus_smaller_than_k_returns_what_there_is():
    ids, matrix = _corpus([(1, 0, 0), (0, 1, 0)])
    found, scores = recall.exact_neighbours(_batches(ids, matrix, 5), matrix[:1], ["p0"], k=5)
    assert found[0] == ["p1"]


def _scores(*rows):
    out = numpy.full((len(rows), max(len(r) for r in rows)), -numpy.inf, dtype=numpy.float32)
    for j, row in enumerate(rows):
        out[j, :len(row)] = row
    return out


def test_a_perfect_index_has_full_recall():
    report = recall.compare([["a", "b"]], _scores([0.99, 0.80]), [[("a", 0.99), ("b", 0.80)]],
                            k=2, thresholds=[0.95, 0.90])
    assert report["recall_at_k"] == 1.0 and report["top1"] == 1.0
    assert report["duplicate_recall"]["0.95"]["recall"] == 1.0
    assert report["worst_misses"] == []


def test_a_missed_duplicate_is_counted_and_listed():
    report = recall.compare(
        [["a", "b"], ["c"]], _scores([0.99, 0.97], [0.96]),
        [[("a", 0.99)], [("c", 0.96)]], k=2, thresholds=[0.95])
    dup = report["duplicate_recall"]["0.95"]
    assert (dup["pairs"], dup["found"], dup["queries_missed"]) == (3, 2, 1)
    assert dup["recall"] == pytest.approx(0.6667, abs=1e-3)
    assert report["worst_misses"] == [{"exact_id": "b", "exact_score": 0.97}]
    assert report["recall_at_k"] == pytest.approx(0.75)


def test_a_photograph_scoring_the_same_counts_as_the_one_it_ties_with():
    """Two equal photographs have no order: returning the other one is not a miss."""
    report = recall.compare([["a"]], _scores([1.0]), [[("twin", 1.0)]], k=1, thresholds=[0.95])
    assert report["recall_at_k"] == 1.0 and report["top1"] == 1.0


def test_top_one_fails_when_the_index_best_hit_is_further_than_the_exact_best():
    report = recall.compare([["a"]], _scores([0.99]), [[("z", 0.90)]], k=1, thresholds=[0.95])
    assert report["top1"] == 0.0


def test_labels_skip_the_header_and_blank_rows(tmp_path):
    path = tmp_path / "pairs.csv"
    path.write_text("query_id,expected_id\nimg-1,img-2\n\nimg-3, img-4 \nonly-one\n")
    assert recall.load_labels(path) == [("img-1", "img-2"), ("img-3", "img-4")]


def test_the_fraud_filters_are_built_from_the_photographs_own_user_and_place():
    from app.config import get_settings

    filters = recall.fraud_filters(get_settings(), {"post_user": "4482", "latitude": 21.5,
                                                    "longitude": 84.7})
    assert set(filters) == {"same_user_anywhere", "same_user_same_area", "other_user_same_area"}
    assert filters["same_user_same_area"]["post_user"] == {"$eq": "4482"}
    assert filters["other_user_same_area"]["post_user"] == {"$ne": "4482"}
    assert "latitude" in filters["same_user_same_area"]
    assert recall.fraud_filters(get_settings(), {"latitude": 21.5, "longitude": 84.7}) == {}
    assert set(recall.fraud_filters(get_settings(), {"post_user": "7"})) == {"same_user_anywhere"}


def _report(**by_threshold):
    return {"unfiltered": {"duplicate_recall": by_threshold}}


def test_the_gate_fails_below_the_bar_and_passes_above_it():
    assert recall.gate(_report(**{"0.95": {"pairs": 50, "recall": 0.9}}), 0.99)[0] == 1
    assert recall.gate(_report(**{"0.95": {"pairs": 50, "recall": 1.0}}), 0.99)[0] == 0


def test_a_sample_with_no_duplicates_is_no_evidence_not_a_pass():
    """Recall over zero pairs is not 1.0 (review, 2026-10-30)."""
    code, message = recall.gate(_report(**{"0.95": {"pairs": 0, "recall": None}}), 0.99)
    assert code == 2 and "no evidence" in message


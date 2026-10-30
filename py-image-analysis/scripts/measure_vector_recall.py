"""How many of the neighbours an exact search finds does the pgvector index miss?

The index (HNSW) is approximate, and the fraud checks lean on it: a reused photograph
that the index fails to return is a fraud passed as clean, silently. This measures
that, against the exact answer, on photographs already in the corpus.

    python -m scripts.measure_vector_recall                       # 200 photos, top 10
    python -m scripts.measure_vector_recall --sample 500 --top-k 20
    python -m scripts.measure_vector_recall --filtered            # the fraud stages' own filters
    python -m scripts.measure_vector_recall --labels pairs.csv    # human-labelled pairs
    python -m scripts.measure_vector_recall --json recall.json --min-duplicate-recall 0.99

**What it does.** Samples photographs from the corpus (reproducibly: `--seed`), and
for each one asks for its nearest neighbours twice -- through `PgVectorStore.search`
(the index, the way the service asks) and by an exact scan of the whole namespace
(done once, for all the samples together, so a 113,000-photo corpus is read once and
not once per photograph). The photograph itself is left out of both.

**What it reports.**

* `recall@k`      of the exact top `k`, the share the index also returned. A hit that
                  ties the exact k-th score counts: equal photographs have no order.
* `top-1`         how often the index's best hit is as close as the exact best.
* `duplicate recall`  the one that matters. For every exact neighbour at or above a
                  similarity threshold (0.95 = the same photograph, 0.90 = the same
                  place), whether the index returned it. This is the fraud finding.
* the misses      the worst ones, with ids and scores, to look at by eye.
* latency         of the index search.

`--filtered` repeats it for the three filters `FraudDetectionService` builds
(same user in the same area, another user in the same area, same user anywhere),
each from the sampled photograph's own `post_user` and coordinates, comparing the
service's filtered search with `PgVectorStore.search_filtered_exact`.

`--labels` takes a CSV of `query_id,expected_id` pairs somebody has judged to be the
same photograph (header optional), and reports how many the index finds in its top
`k`, and how many an exact scan finds -- the second is the ceiling: a labelled pair
the exact scan misses is a threshold or embedding fact, not an index miss.

It writes no results, but it is not strictly read-only: building the store adds the
index column and index if they are missing, and a search fills that column for rows
written without it -- the same housekeeping the service itself does. The exact pass
transfers the namespace once (about 700 MB at 113,000 photographs), so run it where the
database is close, and run `--filtered` at a quiet hour: each filtered search parses
every row's metadata.

The exit status is 1 when the duplicate recall at the first threshold is below
`--min-duplicate-recall` (default 0.99), so it can gate a deploy or a pgvector upgrade,
and 2 when the sample held no duplicate pair at that threshold: no evidence either way.
"""
import argparse
import csv
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.geo import bbox_filter  # noqa: E402
from app.core.vector_store_pg import TABLE, PgVectorStore, _metadata_of  # noqa: E402

logger = logging.getLogger("measure_vector_recall")

# Scores within this of each other are the same score: float32 cosines of equal photographs.
TIE = 1e-6


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--namespace", default=None,
                        help="Vector namespace (default: the configured image corpus).")
    parser.add_argument("--sample", type=int, default=200,
                        help="Photographs to use as queries (default 200).")
    parser.add_argument("--top-k", type=int, default=10,
                        help="Neighbours to compare per photograph (default 10).")
    parser.add_argument("--thresholds", default="0.95,0.90",
                        help="Similarity thresholds for duplicate recall, highest first "
                             "(default 0.95,0.90).")
    parser.add_argument("--seed", default="1", help="Sample seed: the same seed, the same photographs.")
    parser.add_argument("--filtered", action="store_true",
                        help="Also measure the fraud stages' filtered searches.")
    parser.add_argument("--labels", type=Path, default=None,
                        help="CSV of query_id,expected_id pairs judged to be the same photograph.")
    parser.add_argument("--json", type=Path, default=None, help="Write the report here as JSON.")
    parser.add_argument("--min-duplicate-recall", type=float, default=0.99,
                        help="Exit 1 when duplicate recall at the first threshold is below this.")
    return parser.parse_args(argv)


# --- the exact answer ---------------------------------------------------------


def exact_neighbours(batches: Iterable[Tuple[Sequence[str], Any]], queries, query_ids: Sequence[str],
                     k: int) -> Tuple[List[List[str]], Any]:
    """The `k` nearest corpus rows to each query, in one pass over the corpus.

    `batches` yields `(ids, matrix)` -- a corpus slice and its (n, dimension) vectors.
    `queries` is a (q, dimension) array of unit vectors; `query_ids` names them, and
    a corpus row with a query's own id is never its own neighbour. Returns the ids of
    each query's neighbours, best first, and their (q, k) scores. Scores are cosines.
    """
    count = len(query_ids)
    top_scores = numpy.full((count, k), -numpy.inf, dtype=numpy.float32)
    top_rows = numpy.full((count, k), -1, dtype=numpy.int64)
    names: List[str] = []
    position = {doc_id: j for j, doc_id in enumerate(query_ids)}
    for ids, matrix in batches:
        if not len(ids):
            continue
        matrix = numpy.asarray(matrix, dtype=numpy.float32)
        norms = numpy.linalg.norm(matrix, axis=1)
        scores = matrix @ queries.T                               # (batch, queries)
        scores = numpy.divide(scores, norms[:, None], out=numpy.zeros_like(scores),
                              where=norms[:, None] > 0)
        for row, doc_id in enumerate(ids):
            if doc_id in position:
                scores[row, position[doc_id]] = -numpy.inf          # not its own neighbour
        first = len(names)
        names.extend(ids)
        merged_scores = numpy.concatenate([top_scores, scores.T], axis=1)
        merged_rows = numpy.concatenate(
            [top_rows, numpy.broadcast_to(numpy.arange(first, first + len(ids)), (count, len(ids)))],
            axis=1)
        keep = numpy.argpartition(-merged_scores, k - 1, axis=1)[:, :k] \
            if merged_scores.shape[1] > k else numpy.tile(numpy.arange(k), (count, 1))
        top_scores = numpy.take_along_axis(merged_scores, keep, axis=1)
        top_rows = numpy.take_along_axis(merged_rows, keep, axis=1)
    order = numpy.argsort(-top_scores, axis=1)
    top_scores = numpy.take_along_axis(top_scores, order, axis=1)
    top_rows = numpy.take_along_axis(top_rows, order, axis=1)
    found = [[names[r] for r, s in zip(rows, scs) if r >= 0 and s > -numpy.inf]
             for rows, scs in zip(top_rows, top_scores)]
    return found, top_scores


# --- the comparison -----------------------------------------------------------


def _found(doc_id: str, score: float, returned: Dict[str, float]) -> bool:
    """Whether the index returned this neighbour -- or a photograph scoring the same,
    since equal photographs have no order between them."""
    return doc_id in returned or any(abs(other - score) <= TIE for other in returned.values())


def compare(exact_ids: Sequence[Sequence[str]], exact_scores, hits: Sequence[Sequence[Tuple[str, float]]],
            k: int, thresholds: Sequence[float]) -> Dict[str, Any]:
    """Recall@k, top-1 and duplicate recall of `hits` (id, score) against the exact answer."""
    recalls: List[float] = []
    top_one = 0
    asked = 0
    dup = {t: {"pairs": 0, "found": 0, "queries": 0, "queries_missed": 0} for t in thresholds}
    misses: List[Dict[str, Any]] = []
    for j, ids in enumerate(exact_ids):
        if not ids:
            continue
        asked += 1
        ids = list(ids)[:k]
        scores = [float(score) for score in exact_scores[j][:len(ids)]]
        returned = {doc_id: score for doc_id, score in hits[j][:k]}
        recalls.append(sum(_found(d, s, returned) for d, s in zip(ids, scores)) / len(ids))
        if max(returned.values(), default=-1.0) >= scores[0] - TIE:
            top_one += 1
        for t in thresholds:
            wanted = [(d, s) for d, s in zip(ids, scores) if s >= t]
            if not wanted:
                continue
            missed = [(d, s) for d, s in wanted if not _found(d, s, returned)]
            dup[t]["queries"] += 1
            dup[t]["pairs"] += len(wanted)
            dup[t]["found"] += len(wanted) - len(missed)
            if missed:
                dup[t]["queries_missed"] += 1
                if t == thresholds[0]:
                    misses.extend({"exact_id": d, "exact_score": round(s, 4)} for d, s in missed)
    report: Dict[str, Any] = {
        "queries": asked,
        "recall_at_k": round(sum(recalls) / len(recalls), 4) if recalls else None,
        "top1": round(top_one / asked, 4) if asked else None,
        "duplicate_recall": {},
        "worst_misses": sorted(misses, key=lambda m: -m["exact_score"])[:10],
    }
    for t, row in dup.items():
        report["duplicate_recall"][f"{t:g}"] = {
            **row, "recall": round(row["found"] / row["pairs"], 4) if row["pairs"] else None}
    return report


def load_labels(path: Path) -> List[Tuple[str, str]]:
    """`query_id,expected_id` rows; a header row (`query_id,...`) is skipped."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = [(row[0].strip(), row[1].strip()) for row in csv.reader(handle)
                if len(row) >= 2 and row[0].strip() and row[1].strip()]
    return [row for row in rows if row[0].lower() != "query_id"]


# --- reading the corpus -------------------------------------------------------


def sample_ids(store: PgVectorStore, count: int, seed: str) -> List[str]:
    """`count` stored photographs, the same ones for the same seed."""
    rows = store.db.select(
        f"SELECT doc_id FROM {TABLE} WHERE namespace = %s AND dimension = %s "
        "ORDER BY md5(doc_id || %s) LIMIT %s",
        [store.namespace, store.dimension, str(seed), int(count)])
    return [row["doc_id"] for row in rows]


def corpus_batches(store: PgVectorStore):
    """The namespace in batches as `(ids, matrix)`."""
    from app.core.vector_store_pg import _as_matrix

    for rows in store._scan():
        yield [r["doc_id"] for r in rows], _as_matrix((r["embedding"] for r in rows), store.dimension)


def unit(vector: Sequence[float]):
    array = numpy.asarray(vector, dtype=numpy.float32)
    norm = float(numpy.linalg.norm(array))
    return array / norm if norm else array


def indexed_hits(store: PgVectorStore, vectors, ids: Sequence[str], k: int,
                 filters: Optional[Sequence[Optional[Dict[str, Any]]]] = None):
    """What `store.search` returns for each query, without the query itself, and how long each took."""
    hits: List[List[Tuple[str, float]]] = []
    timings: List[float] = []
    for j, vector in enumerate(vectors):
        started = time.perf_counter()
        found = store.search([float(v) for v in vector], top_k=k + 1,
                             filter_metadata=(filters[j] if filters else None))
        timings.append((time.perf_counter() - started) * 1000.0)
        hits.append([(d, s) for d, s, _meta in found if d != ids[j]][:k])
    return hits, timings


def latency(timings: Sequence[float]) -> Dict[str, float]:
    ordered = sorted(timings)
    if not ordered:
        return {}
    return {"mean_ms": round(sum(ordered) / len(ordered), 1),
            "p95_ms": round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 1),
            "max_ms": round(ordered[-1], 1)}


# --- the three measurements ---------------------------------------------------


def measure_unfiltered(store, ids, vectors, k, thresholds) -> Dict[str, Any]:
    started = time.perf_counter()
    exact_ids, exact_scores = exact_neighbours(corpus_batches(store), vectors, ids, k)
    exact_s = time.perf_counter() - started
    hits, timings = indexed_hits(store, vectors, ids, k)
    report = compare(exact_ids, exact_scores, hits, k, thresholds)
    report["index_latency"] = latency(timings)
    report["exact_pass_seconds"] = round(exact_s, 1)
    return report


def fraud_filters(settings, metadata: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The filters `FraudDetectionService` builds, from one photograph's own metadata."""
    user, lat, lon = metadata.get("post_user"), metadata.get("latitude"), metadata.get("longitude")
    out: Dict[str, Dict[str, Any]] = {}
    if user in (None, ""):
        return out
    out["same_user_anywhere"] = {"post_user": {"$eq": user}}
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        out["same_user_same_area"] = {
            "post_user": {"$eq": user},
            **bbox_filter(float(lat), float(lon), settings.fraud_same_area_radius_m)}
        out["other_user_same_area"] = {
            "post_user": {"$ne": user},
            **bbox_filter(float(lat), float(lon), settings.fraud_cross_user_radius_m)}
    return out


def measure_filtered(store, ids, vectors, metadatas, k, thresholds) -> Dict[str, Any]:
    stages: Dict[str, Dict[str, list]] = {}
    for j, doc_id in enumerate(ids):
        for stage, flt in fraud_filters(store.settings, metadatas[j]).items():
            entry = stages.setdefault(stage, {"j": [], "filters": []})
            entry["j"].append(j)
            entry["filters"].append(flt)
    out: Dict[str, Any] = {}
    for stage, entry in stages.items():
        picks = entry["j"]
        stage_vectors = vectors[picks]
        stage_ids = [ids[j] for j in picks]
        exact_ids: List[List[str]] = []
        exact_scores = numpy.full((len(picks), k), -numpy.inf, dtype=numpy.float32)
        for row, (vector, flt, own) in enumerate(zip(stage_vectors, entry["filters"], stage_ids)):
            found = [(d, s) for d, s, _m in store.search_filtered_exact(vector, k + 1, flt)
                     if d != own][:k]
            exact_ids.append([d for d, _ in found])
            for col, (_, s) in enumerate(found):
                exact_scores[row, col] = s
        hits, timings = indexed_hits(store, stage_vectors, stage_ids, k, entry["filters"])
        report = compare(exact_ids, exact_scores, hits, k, thresholds)
        report["index_latency"] = latency(timings)
        out[stage] = report
    return out


def measure_labels(store, pairs, k) -> Dict[str, Any]:
    wanted = sorted({q for q, _ in pairs})
    vectors = store.get_vectors(wanted)
    queries = [q for q in wanted if q in vectors]
    matrix = numpy.stack([unit(vectors[q]) for q in queries]) if queries else numpy.zeros((0, store.dimension))
    exact_ids, _ = exact_neighbours(corpus_batches(store), matrix, queries, k)
    exact_by = dict(zip(queries, exact_ids))
    hits, _ = indexed_hits(store, matrix, queries, k)
    index_by = {q: {d for d, _ in h} for q, h in zip(queries, hits)}
    usable = [(q, e) for q, e in pairs if q in vectors]
    return {
        "pairs": len(pairs), "usable": len(usable),
        "not_in_corpus": len(pairs) - len(usable),
        "found_by_index": sum(1 for q, e in usable if e in index_by[q]),
        "found_by_exact": sum(1 for q, e in usable if e in exact_by[q]),
        "missed_by_index_only": [{"query_id": q, "expected_id": e} for q, e in usable
                                 if e in exact_by[q] and e not in index_by[q]][:20],
    }


def run(args: argparse.Namespace, store: Optional[PgVectorStore] = None) -> Dict[str, Any]:
    settings = get_settings()
    store = store or PgVectorStore(namespace=args.namespace, settings=settings)
    if not store.indexed:
        raise SystemExit("This server has no usable pgvector index on image_vectors, so there is "
                         "no approximate search to measure: searches already scan exactly.")
    thresholds = [float(t) for t in str(args.thresholds).split(",") if t.strip()]
    ids = sample_ids(store, args.sample, args.seed)
    if not ids:
        raise SystemExit("The corpus is empty: nothing to sample.")
    vectors_by_id = store.get_vectors(ids)
    ids = [i for i in ids if i in vectors_by_id]
    vectors = numpy.stack([unit(vectors_by_id[i]) for i in ids])
    report: Dict[str, Any] = {
        "namespace": store.namespace, "dimension": store.dimension, "sample": len(ids),
        "top_k": args.top_k, "seed": str(args.seed), "pgvector_iterative": store._index.iterative,
        "corpus_rows": store.count(),
        "unfiltered": measure_unfiltered(store, ids, vectors, args.top_k, thresholds),
    }
    if args.filtered:
        rows = store.db.select(
            f"SELECT doc_id, metadata_json FROM {TABLE} WHERE namespace = %s AND doc_id = ANY(%s)",
            [store.namespace, ids])
        meta = {r["doc_id"]: (_metadata_of(r) or {}) for r in rows}
        report["filtered"] = measure_filtered(store, ids, vectors, [meta.get(i, {}) for i in ids],
                                              args.top_k, thresholds)
    if args.labels:
        report["labels"] = measure_labels(store, load_labels(args.labels), args.top_k)
    return report


def render(report: Dict[str, Any]) -> str:
    lines = [f"Namespace {report['namespace']!r}: {report['corpus_rows']} photographs, "
             f"{report['sample']} sampled (seed {report['seed']}), top {report['top_k']}, "
             f"iterative scan {'on' if report['pgvector_iterative'] else 'off'}", ""]

    def block(title: str, row: Dict[str, Any]) -> None:
        lines.append(title)
        lines.append(f"  queries {row['queries']}   recall@k {row['recall_at_k']}   top-1 {row['top1']}")
        for t, d in row["duplicate_recall"].items():
            lines.append(f"  duplicates >= {t}: found {d['found']} of {d['pairs']} "
                         f"(recall {d['recall']}), {d['queries_missed']} of {d['queries']} queries missed one")
        if row.get("index_latency"):
            lines.append("  index latency " + "  ".join(f"{k} {v}" for k, v in row["index_latency"].items()))
        for miss in row["worst_misses"][:5]:
            lines.append(f"  missed {miss['exact_id']} (exact score {miss['exact_score']})")
        lines.append("")

    block("Unfiltered", report["unfiltered"])
    for stage, row in report.get("filtered", {}).items():
        block(f"Filtered: {stage}", row)
    if "labels" in report:
        lab = report["labels"]
        lines.append(f"Labelled pairs: {lab['usable']} of {lab['pairs']} in the corpus; the index found "
                     f"{lab['found_by_index']}, an exact scan {lab['found_by_exact']}")
        for miss in lab["missed_by_index_only"][:5]:
            lines.append(f"  index missed {miss['expected_id']} for {miss['query_id']}")
    return "\n".join(lines)


def gate(report: Dict[str, Any], min_recall: float) -> Tuple[int, str]:
    """`(exit status, sentence)` for the duplicate recall at the first threshold:
    1 below the bar, 2 when no duplicate pair was sampled -- recall over nothing is
    no evidence, not a pass -- else 0."""
    first = next(iter(report["unfiltered"]["duplicate_recall"].items()), None)
    if first is None or not first[1].get("pairs") or first[1].get("recall") is None:
        where = first[0] if first else "any threshold"
        return 2, f"NO EVIDENCE: no duplicate pair at {where} in this sample, so no evidence either way"
    threshold, row = first
    if row["recall"] < min_recall:
        return 1, f"FAIL: duplicate recall {row['recall']} at {threshold} is below {min_recall}"
    return 0, f"OK: duplicate recall {row['recall']} at {threshold}"


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level="WARNING")
    report = run(args)
    print(render(report))
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    code, sentence = gate(report, args.min_duplicate_recall)
    print()
    print(sentence)
    return code


if __name__ == "__main__":
    sys.exit(main())

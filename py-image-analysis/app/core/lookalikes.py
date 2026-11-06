"""Look-alikes: every pair of stored photographs 90% or more alike.

The vectors are already here: every photograph since 1 April is embedded in
`image_vectors`, and the fraud check only ever asks "what is close to THIS
upload". This module asks it of every photograph at once and keeps the answer
in `image_lookalikes` (migrations/record/0002), one row per pair, so the CRMIT
Fraud panel can list the pairs and, for any photograph, show what else looks
like it and what was found about each.

**How the pairs are found.** In the database, not here. For a batch of
photographs, a `LATERAL` query walks the pgvector HNSW index from each one's
own stored vector and returns its nearest `neighbours`; the ones at or above
`min_similarity` are kept. Nothing crosses the network but the pairs -- reading
the vectors out would be about 750 MB for the corpus. The index is approximate,
and it caps each photograph at `neighbours`: a photograph with more look-alikes
than that (a site photographed every week) keeps its closest. A pair is found
from either side, so the cap on one side is usually made up by the other.

**Pairs are unordered.** Stored once, `image_a < image_b`. A later fill that
finds the same pair again refreshes its similarity and filings.

**Filings.** Each side carries the earliest visit that filed it (visit index
`visit_points`, joined through `image_urls`), copied in when the pair is
written, so the panel filters "different IHB" without a join per row. A
photograph with no visit on the index (a decoy, a test upload) keeps its link
and blank visit fields.

**Incremental.** Each run records the newest `updated_at` it read. `fill(...,
since=...)` reads only photographs embedded or re-embedded after it; their
pairs with older photographs are found from the new side.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

TABLE = "image_lookalikes"
RUNS = "image_lookalike_runs"
VECTORS = "image_vectors"
RUN_NAME = "corpus"

MIN_SIMILARITY = 0.90
NEIGHBOURS = 50
BATCH = 500
# pgvector's HNSW returns at most `hnsw.ef_search` rows per walk; asked for
# `neighbours`, the walk keeps twice that many candidates for recall.
_EF_FLOOR = 40
_EF_CEILING = 1000

SCOPES = ("all", "different_ihb", "same_ihb")

_SIDE_COLUMNS = ("dh_id", "dealer_id", "post_user", "visit_date", "url")
_COLUMNS = (
    "image_a", "image_b", "similarity",
    *[f"a_{one}" for one in _SIDE_COLUMNS],
    *[f"b_{one}" for one in _SIDE_COLUMNS],
)


@dataclass
class FillResult:
    photos: int = 0
    pairs: int = 0
    batches: int = 0
    scanned_to: Optional[datetime] = None
    seconds: float = 0.0
    errors: List[str] = field(default_factory=list)


def pair_key(one: str, other: str) -> Tuple[str, str]:
    """The stored order of a pair: the smaller id first."""
    return (one, other) if one < other else (other, one)


def _vector_schema(db) -> Optional[str]:
    """The schema pgvector is installed in, or None where it is not."""
    rows = db.select("SELECT n.nspname AS schema FROM pg_extension e "
                     "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector'")
    return str(rows[0]["schema"]) if rows else None


def _near_sql(schema: str) -> str:
    """Each listed photograph's `k` nearest stored photographs, by its own vector."""
    distance = f"v.embedding_v OPERATOR({schema}.<=>) s.embedding_v"
    return (
        "SELECT s.doc_id AS src, n.doc_id AS other, n.distance "
        f"FROM {VECTORS} s CROSS JOIN LATERAL ("
        f"  SELECT v.doc_id, {distance} AS distance FROM {VECTORS} v "
        "   WHERE v.namespace = %(ns)s AND v.dimension = %(dim)s AND v.embedding_v IS NOT NULL "
        f"  ORDER BY {distance} LIMIT %(k)s) n "
        "WHERE s.namespace = %(ns)s AND s.dimension = %(dim)s AND s.doc_id = ANY(%(ids)s) "
        "AND n.doc_id <> s.doc_id AND n.distance <= %(max_distance)s"
    )


# The planner prices the walk by pages, not by the 1,536-dimension distances, so
# left to itself it sorts the table per photograph. Off for this transaction only.
_PLAN_SQL = ("SELECT set_config('enable_seqscan', 'off', true), "
             "set_config('enable_bitmapscan', 'off', true), "
             "set_config('hnsw.ef_search', %s, true)")
_ITERATIVE_SQL = "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"


def _filings(db, image_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """Each photograph's earliest filing on the visit index, else just its link."""
    if not image_ids:
        return {}
    ids = sorted(set(image_ids))
    found: Dict[str, Dict[str, Any]] = {}
    for row in db.select(
        "SELECT DISTINCT ON (u.image_id) u.image_id, p.dh_id, p.dealer_id, p.post_user, "
        "p.visit_date, p.source_url FROM image_urls u "
        "JOIN visit_points p ON p.source_url = u.source_url "
        "WHERE u.image_id = ANY(%s) ORDER BY u.image_id, p.dh_id",
        (ids,),
    ):
        found[row["image_id"]] = {
            "dh_id": row["dh_id"], "dealer_id": row["dealer_id"] or "",
            "post_user": row["post_user"] or "", "visit_date": row["visit_date"],
            "url": row["source_url"] or "",
        }
    missing = [one for one in ids if one not in found]
    if missing:
        for row in db.select(
            "SELECT DISTINCT ON (image_id) image_id, source_url FROM image_urls "
            "WHERE image_id = ANY(%s) ORDER BY image_id, ingested_at NULLS LAST",
            (missing,),
        ):
            found[row["image_id"]] = {"dh_id": None, "dealer_id": "", "post_user": "",
                                      "visit_date": None, "url": row["source_url"] or ""}
    return found


def _upsert(db, pairs: Dict[Tuple[str, str], float]) -> int:
    """Write these pairs with both sides' filings; a pair already stored is refreshed."""
    if not pairs:
        return 0
    filings = _filings(db, [one for key in pairs for one in key])
    blank = {"dh_id": None, "dealer_id": "", "post_user": "", "visit_date": None, "url": ""}
    rows = []
    for (a, b), similarity in pairs.items():
        left, right = filings.get(a, blank), filings.get(b, blank)
        rows.append((a, b, round(float(similarity), 6),
                     *[left[one] for one in _SIDE_COLUMNS],
                     *[right[one] for one in _SIDE_COLUMNS]))
    columns = ", ".join(_COLUMNS)
    marks = ", ".join(["%s"] * len(_COLUMNS))
    updates = ", ".join(f"{one} = EXCLUDED.{one}" for one in _COLUMNS[2:])
    return db.execute_many(
        f"INSERT INTO {TABLE} ({columns}) VALUES ({marks}) "
        f"ON CONFLICT (image_a, image_b) DO UPDATE SET {updates}, found_at = now()",
        rows,
    )


def fill(db, *, namespace: str = "", dimension: int = 1536,
         min_similarity: float = MIN_SIMILARITY, neighbours: int = NEIGHBOURS,
         batch: int = BATCH, since: Optional[datetime] = None, limit: Optional[int] = None,
         pause_s: float = 0.0, on_batch: Optional[Callable[[FillResult], None]] = None
         ) -> FillResult:
    """Find and store every pair at or above `min_similarity`.

    `since`: only photographs whose vector was written after it (incremental).
    `limit`: stop after this many photographs (a trial run).
    `pause_s`: rest between batches, so a long fill does not hold the shared
    database's CPU.
    """
    schema = _vector_schema(db)
    if not schema:
        raise RuntimeError("pgvector is not installed on the record database; "
                           "look-alikes are found through its index")
    result = FillResult()
    started = time.monotonic()
    k = max(1, int(neighbours))
    ef = str(min(_EF_CEILING, max(_EF_FLOOR, 2 * k)))
    iterative = bool(db.scalar(
        "SELECT count(*) FROM pg_settings WHERE name = 'hnsw.iterative_scan'", (), 0))
    near_sql = _near_sql(schema)
    since_sql = " AND updated_at > %s" if since else ""
    cursor = ""
    _start_run(db, min_similarity, k)
    while True:
        params: List[Any] = [namespace, dimension, cursor]
        if since:
            params.append(since)
        take = batch if limit is None else min(batch, max(0, limit - result.photos))
        if take <= 0:
            break
        params.append(take)
        source = db.select(
            f"SELECT doc_id, updated_at FROM {VECTORS} WHERE namespace = %s AND dimension = %s "
            f"AND embedding_v IS NOT NULL AND doc_id > %s{since_sql} ORDER BY doc_id LIMIT %s",
            params,
        )
        if not source:
            break
        ids = [row["doc_id"] for row in source]
        with db.transaction() as cur:
            cur.execute(_PLAN_SQL, (ef,))
            if iterative:
                cur.execute(_ITERATIVE_SQL)
            cur.execute(near_sql, {"ns": namespace, "dim": dimension, "ids": ids, "k": k,
                                   "max_distance": 1.0 - float(min_similarity)})
            near = cur.fetchall()
        pairs: Dict[Tuple[str, str], float] = {}
        for row in near:
            key = pair_key(str(row["src"]), str(row["other"]))
            similarity = max(0.0, min(1.0, 1.0 - float(row["distance"])))
            pairs[key] = max(similarity, pairs.get(key, 0.0))
        _upsert(db, pairs)
        result.photos += len(source)
        result.pairs += len(pairs)
        result.batches += 1
        newest = max((row["updated_at"] for row in source if row["updated_at"]), default=None)
        if newest and (result.scanned_to is None or newest > result.scanned_to):
            result.scanned_to = newest
        cursor = ids[-1]
        _progress_run(db, result)
        if on_batch:
            on_batch(result)
        if len(source) < take:
            break
        if pause_s:
            time.sleep(pause_s)
    result.seconds = time.monotonic() - started
    _finish_run(db, result)
    return result


def _start_run(db, min_similarity: float, neighbours: int) -> None:
    db.execute(
        f"INSERT INTO {RUNS} (name, min_similarity, neighbours, photos, pairs, started_at, finished_at) "
        "VALUES (%s, %s, %s, 0, 0, now(), NULL) ON CONFLICT (name) DO UPDATE SET "
        "min_similarity = EXCLUDED.min_similarity, neighbours = EXCLUDED.neighbours, "
        "photos = 0, pairs = 0, started_at = now(), finished_at = NULL",
        (RUN_NAME, float(min_similarity), int(neighbours)),
    )


def _progress_run(db, result: FillResult) -> None:
    db.execute(f"UPDATE {RUNS} SET photos = %s, pairs = %s WHERE name = %s",
               (result.photos, result.pairs, RUN_NAME))


def _finish_run(db, result: FillResult) -> None:
    # `scanned_to` only moves forward: an incremental run that read nothing new
    # must not lose the mark the last full run left.
    db.execute(
        f"UPDATE {RUNS} SET photos = %s, pairs = %s, finished_at = now(), "
        "scanned_to = GREATEST(scanned_to, %s) WHERE name = %s",
        (result.photos, result.pairs, result.scanned_to, RUN_NAME),
    )


def last_run(db) -> Optional[Dict[str, Any]]:
    """The newest fill: when, at what bar, how far it read, and whether it finished."""
    rows = db.select(f"SELECT * FROM {RUNS} WHERE name = %s", (RUN_NAME,))
    return rows[0] if rows else None


# --- reading ------------------------------------------------------------------


def _where(min_similarity: float, scope: str, ihb: str, employee: str) -> Tuple[str, List[Any]]:
    clauses = ["similarity >= %s"]
    params: List[Any] = [float(min_similarity)]
    if scope == "different_ihb":
        clauses.append("a_dealer_id <> '' AND b_dealer_id <> '' AND a_dealer_id <> b_dealer_id")
    elif scope == "same_ihb":
        clauses.append("a_dealer_id <> '' AND a_dealer_id = b_dealer_id")
    if ihb:
        clauses.append("(a_dealer_id = %s OR b_dealer_id = %s)")
        params += [ihb, ihb]
    if employee:
        clauses.append("(a_post_user = %s OR b_post_user = %s)")
        params += [employee, employee]
    return " AND ".join(clauses), params


def _side(row: Dict[str, Any], prefix: str) -> Dict[str, Any]:
    image = row["image_a"] if prefix == "a" else row["image_b"]
    return {"image_id": image, **{one: row[f"{prefix}_{one}"] for one in _SIDE_COLUMNS}}


def _pair(row: Dict[str, Any]) -> Dict[str, Any]:
    a, b = _side(row, "a"), _side(row, "b")
    return {
        "similarity": float(row["similarity"]),
        "a": a,
        "b": b,
        "same_ihb": bool(a["dealer_id"]) and a["dealer_id"] == b["dealer_id"],
        "same_employee": bool(a["post_user"]) and a["post_user"] == b["post_user"],
        "found_at": row.get("found_at"),
    }


def list_pairs(db, *, min_similarity: float = MIN_SIMILARITY, scope: str = "all",
               ihb: str = "", employee: str = "", offset: int = 0, limit: int = 50
               ) -> Dict[str, Any]:
    """One page of pairs, closest first, with the counts the panel's tiles show."""
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
    where, params = _where(min_similarity, scope, ihb.strip(), employee.strip())
    rows = db.select(
        f"SELECT * FROM {TABLE} WHERE {where} "
        "ORDER BY similarity DESC, image_a, image_b OFFSET %s LIMIT %s",
        [*params, max(0, int(offset)), max(1, min(200, int(limit)))],
    )
    total = int(db.scalar(f"SELECT count(*) FROM {TABLE} WHERE {where}", params, 0) or 0)
    # The tiles: every pair at the bar, before the scope and the search narrow it.
    base, base_params = _where(min_similarity, "all", ihb.strip(), employee.strip())
    counts = db.select(
        "SELECT count(*) AS pairs, "
        "count(*) FILTER (WHERE a_dealer_id <> '' AND b_dealer_id <> '' "
        "                 AND a_dealer_id <> b_dealer_id) AS different_ihb, "
        "count(*) FILTER (WHERE a_dealer_id <> '' AND a_dealer_id = b_dealer_id) AS same_ihb "
        f"FROM {TABLE} WHERE {base}",
        base_params,
    )[0]
    photos = int(db.scalar(
        f"SELECT count(*) FROM (SELECT image_a FROM {TABLE} WHERE {base} "
        f"UNION SELECT image_b FROM {TABLE} WHERE {base}) AS one", base_params + base_params, 0) or 0)
    return {
        "pairs": [_pair(row) for row in rows],
        "total": total,
        "counts": {"pairs": int(counts["pairs"] or 0), "photos": photos,
                   "different_ihb": int(counts["different_ihb"] or 0),
                   "same_ihb": int(counts["same_ihb"] or 0)},
    }


def lookalikes_of(db, image_id: str, *, min_similarity: float = MIN_SIMILARITY
                  ) -> List[Dict[str, Any]]:
    """Every stored photograph this one is paired with, closest first, as the other side."""
    rows = db.select(
        f"SELECT * FROM {TABLE} WHERE (image_a = %s OR image_b = %s) AND similarity >= %s "
        "ORDER BY similarity DESC",
        (image_id, image_id, float(min_similarity)),
    )
    out = []
    for row in rows:
        pair = _pair(row)
        this, other = (pair["a"], pair["b"]) if row["image_a"] == image_id else (pair["b"], pair["a"])
        out.append({**other, "similarity": pair["similarity"],
                    "same_ihb": pair["same_ihb"], "same_employee": pair["same_employee"],
                    "this": this})
    return out


def filings_of(db, image_id: str) -> List[Dict[str, Any]]:
    """Every visit on the index that filed this photograph, oldest first."""
    return [
        {"dh_id": row["dh_id"], "dealer_id": row["dealer_id"] or "",
         "post_user": row["post_user"] or "", "visit_date": row["visit_date"],
         "url": row["source_url"] or ""}
        for row in db.select(
            "SELECT DISTINCT p.dh_id, p.dealer_id, p.post_user, p.visit_date, p.source_url "
            "FROM image_urls u JOIN visit_points p ON p.source_url = u.source_url "
            "WHERE u.image_id = %s ORDER BY p.dh_id",
            (image_id,),
        )
    ]


def links_of(db, image_id: str) -> List[str]:
    """Every link this photograph was read from, whether or not a visit names it."""
    return [row["source_url"] for row in db.select(
        "SELECT source_url FROM image_urls WHERE image_id = %s ORDER BY ingested_at NULLS LAST",
        (image_id,))]

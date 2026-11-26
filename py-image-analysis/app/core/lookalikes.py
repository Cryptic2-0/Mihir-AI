"""Look-alikes: every pair of stored photographs 95% or more alike (the bar is a setting).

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
photograph with no visit on the index (a test upload) keeps its link
and blank visit fields.

**Incremental.** Each run records the newest `updated_at` it read. `fill(...,
since=...)` reads only photographs embedded or re-embedded after it; their
pairs with older photographs are found from the new side.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

TABLE = "image_lookalikes"
RUNS = "image_lookalike_runs"
VECTORS = "image_vectors"
RUN_NAME = "corpus"

# What counts as a duplicate. 90% was tried on 500 photographs (2026-11-07): the
# band from 90% to 95% was mostly one employee's face at two different sites.
MIN_SIMILARITY = 0.95
# Nearest photographs read per photograph. At 95% a photograph has 0.7 duplicates
# on average; 30 keeps the walk short on a stage index that is mostly read from disk.
NEIGHBOURS = 30
# The neighbour query only: the record database's statement timeout (120 s) is
# for screens, and a batch that meets a cold part of the index can pass it.
QUERY_TIMEOUT_S = 900
BATCH = 500
# pgvector's HNSW returns at most `hnsw.ef_search` rows per walk; asked for
# `neighbours`, the walk keeps twice that many candidates for recall.
_EF_FLOOR = 40
_EF_CEILING = 1000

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
    last_id: str = ""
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
         pause_s: float = 0.0, on_batch: Optional[Callable[[FillResult], None]] = None,
         after: str = "", query_timeout_s: float = QUERY_TIMEOUT_S) -> FillResult:
    """Find and store every pair at or above `min_similarity`.

    `since`: only photographs whose vector was written after it (incremental).
    `limit`: stop after this many photographs (a trial run).
    `pause_s`: rest between batches, so a long fill does not hold the shared
    database's CPU.
    `after`: start after this photograph id -- to resume a run that stopped
    (`FillResult.last_id`, printed by the script after every batch).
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
    cursor = after or ""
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
            cur.execute("SELECT set_config('statement_timeout', %s, true)",
                        (str(int(query_timeout_s * 1000)),))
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
        result.last_id = cursor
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


def remember(db, image_id: str, hits: Iterable[Tuple[Any, Any, Any]],
             min_similarity: float = MIN_SIMILARITY) -> int:
    """Store the fraud check's own corpus-wide matches for one upload.

    The check already finds the nearest stored photographs of every upload, scored,
    and threw the scores away; the ones at or above `min_similarity` are this
    table's pairs, so keeping them costs one small write and no extra index walk.
    `hits` are `(id, similarity, metadata)` as `vector_store.search` returns them.
    Pairs already stored are refreshed, like a fill's.
    """
    own = str(image_id or "").strip()
    if not own:
        return 0
    pairs: Dict[Tuple[str, str], float] = {}
    for other, score, _ in hits or []:
        other = str(other or "").strip()
        if not other or other == own or score is None or float(score) < min_similarity:
            continue
        key = pair_key(own, other)
        pairs[key] = max(float(score), pairs.get(key, 0.0))
    return _upsert(db, pairs) if pairs else 0


# --- the Pipeline page's button ------------------------------------------------
#
# `scripts/fill_lookalikes.py --new`, run by the API in a background thread: only
# the photographs embedded since the last finished run. One at a time per process;
# a second press while one runs is refused. Measured on stage (2026-11-26): the API
# holds under 1 MB per batch and one pooled connection; the work is the database's:
# a cold batch of 500 read ~3.6 GB of index pages through a 128 MB shared_buffers
# in ~60 s, the same batch warm took ~2 s, with no temp files. That server has 1 GB
# of memory, so the index never stays warm: the button reads small batches and
# rests between them, slower but leaving the database answering everyone else.
GENTLE_BATCH = 100
GENTLE_PAUSE_S = 2.0

_JOB_LOCK = threading.Lock()
_JOB: Dict[str, Any] = {}


def reset_job() -> None:
    """Forget the last button run (tests)."""
    with _JOB_LOCK:
        _JOB.clear()
        _JOB.update(running=False, started_at=None, finished_at=None, photos=0, pairs=0,
                    error="", by="")


reset_job()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def start_new_fill(get_db: Callable[[], Any], *, namespace: str, dimension: int, by: str = "",
                   batch: int = GENTLE_BATCH, pause_s: float = GENTLE_PAUSE_S,
                   spawn: Optional[Callable[[Callable[[], None]], None]] = None) -> bool:
    """Start a `--new` fill in the background; False when one is already running."""
    with _JOB_LOCK:
        if _JOB["running"]:
            return False
        _JOB.update(running=True, started_at=_now(), finished_at=None, photos=0, pairs=0,
                    error="", by=str(by or "").strip())

    def progress(result: FillResult) -> None:
        with _JOB_LOCK:
            _JOB.update(photos=result.photos, pairs=result.pairs)

    def work() -> None:
        try:
            db = get_db()
            run = last_run(db)
            result = fill(db, namespace=namespace, dimension=dimension,
                          since=run.get("scanned_to") if run else None,
                          batch=batch, pause_s=pause_s, on_batch=progress)
            with _JOB_LOCK:
                _JOB.update(photos=result.photos, pairs=result.pairs)
        except Exception as exc:  # noqa: BLE001 -- the page says why; the next press tries again
            logger.exception("Look-alike fill from the Pipeline page failed")
            with _JOB_LOCK:
                _JOB["error"] = str(exc) or type(exc).__name__
        finally:
            with _JOB_LOCK:
                _JOB.update(running=False, finished_at=_now())

    (spawn or (lambda target: threading.Thread(target=target, name="lookalike-fill",
                                                daemon=True).start()))(work)
    return True


def job_status(db, *, namespace: str, dimension: int) -> Dict[str, Any]:
    """The button's state, the last finished run, and how many photographs it has not read."""
    with _JOB_LOCK:
        job = dict(_JOB)
    run = last_run(db)
    since = run.get("scanned_to") if run else None
    where = "namespace = %s AND dimension = %s AND embedding_v IS NOT NULL"
    params: List[Any] = [namespace, dimension]
    if since:
        where += " AND updated_at > %s"
        params.append(since)
    job["waiting"] = int(db.scalar(f"SELECT count(*) FROM {VECTORS} WHERE {where}", tuple(params), 0) or 0)
    job["last_run"] = run
    return job


# --- reading ------------------------------------------------------------------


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


def rank(pairs: Iterable[Tuple[str, str, float]]) -> List[Dict[str, Any]]:
    """One row per picture, the one with the most duplicates first, nobody twice.

    `pairs` is (image, image, similarity). Pictures are taken in order of how
    many duplicates each has (ties: the closer best duplicate first, then the
    id). Each picture taken becomes a row and claims its duplicates; a claimed
    picture never gets a row of its own, so a set of copies of one photograph is
    one row under the copy with the most matches, not one row per copy. A
    picture no earlier row claimed still gets its row, even when one of its
    duplicates was claimed already -- it is not a copy of that row's picture.
    """
    neighbours: Dict[str, Dict[str, float]] = {}
    for one, other, similarity in pairs:
        neighbours.setdefault(one, {})[other] = float(similarity)
        neighbours.setdefault(other, {})[one] = float(similarity)
    order = sorted(neighbours, key=lambda image: (-len(neighbours[image]),
                                                  -max(neighbours[image].values()), image))
    claimed = set()
    rows = []
    for image in order:
        if image in claimed:
            continue
        mine = neighbours[image]
        duplicates = sorted(mine.items(), key=lambda item: (-item[1], item[0]))
        rows.append({"image_id": image, "duplicates": duplicates})
        claimed.add(image)
        claimed.update(mine)
    return rows


# The ranking over every pair at a bar, kept until the table changes: building it
# reads every pair, and the panel asks for it on every page turn and filter.
_RANKED: Dict[float, Tuple[Tuple[Any, ...], Dict[str, Any]]] = {}


def _ranked(db, min_similarity: float) -> Dict[str, Any]:
    bar = round(float(min_similarity), 4)
    mark = db.select(f"SELECT count(*) AS n, max(found_at) AS at FROM {TABLE} WHERE similarity >= %s",
                     (bar,))[0]
    key = (int(mark["n"] or 0), mark["at"])
    held = _RANKED.get(bar)
    if held and held[0] == key:
        return held[1]
    sides: Dict[str, Dict[str, Any]] = {}
    pairs = []
    for row in db.select(f"SELECT * FROM {TABLE} WHERE similarity >= %s", (bar,)):
        a, b = _side(row, "a"), _side(row, "b")
        sides[a["image_id"]], sides[b["image_id"]] = a, b
        pairs.append((a["image_id"], b["image_id"], float(row["similarity"])))
    rows = []
    for row in rank(pairs):
        group = [sides[row["image_id"]], *(sides[one] for one, _ in row["duplicates"])]
        ihbs = {one["dealer_id"] for one in group if one["dealer_id"]}
        employees = {one["post_user"] for one in group if one["post_user"]}
        rows.append({
            "image": sides[row["image_id"]],
            "count": len(row["duplicates"]),
            "closest": row["duplicates"][0][1],
            "duplicates": [{**sides[one], "similarity": similarity}
                           for one, similarity in row["duplicates"]],
            "ihbs": len(ihbs),
            "employees": len(employees),
            "_ihb_ids": ihbs,
            "_employee_ids": employees,
        })
    ranked = {"rows": rows, "photos": len(sides)}
    _RANKED[bar] = (key, ranked)
    return ranked


# How a picture and its duplicates were filed: all for one IHB (or by one field
# employee), or for more than one. A picture none of whose filings is on the
# visit index is neither.
SPREADS = ("same", "different")


def _spread(known: int, wanted: str) -> bool:
    if not wanted:
        return True
    return known == 1 if wanted == "same" else known > 1


def list_pictures(db, *, min_similarity: float = MIN_SIMILARITY, ihb: str = "", employee: str = "",
                  ihbs: str = "", employees: str = "", offset: int = 0, limit: int = 50,
                  preview: int = 6) -> Dict[str, Any]:
    """One page of pictures with duplicates, most duplicates first, each picture once.

    `ihbs`: "same" -- the picture and all its duplicates were filed for one IHB;
    "different" -- for more than one. `employees` likewise, by field employee.
    The two combine: `ihbs="different", employees="same"` is one employee's
    picture filed for several IHBs.
    `ihb`, `employee`: only pictures with that IHB or field employee among
    the picture and its duplicates. Each row carries its first `preview`
    duplicates; the whole list is `lookalikes_of`.
    """
    for name, value in (("ihbs", ihbs), ("employees", employees)):
        if value and value not in SPREADS:
            raise ValueError(f"{name} must be one of {', '.join(SPREADS)}")
    ranked = _ranked(db, min_similarity)
    rows = ranked["rows"]
    shown = [row for row in rows
             if _spread(row["ihbs"], ihbs) and _spread(row["employees"], employees)
             and (not ihb.strip() or ihb.strip() in row["_ihb_ids"])
             and (not employee.strip() or employee.strip() in row["_employee_ids"])]
    start = max(0, int(offset))
    page = shown[start:start + max(1, min(200, int(limit)))]
    return {
        "pictures": [{**{key: value for key, value in row.items() if not key.startswith("_")},
                      "image": dict(row["image"]),
                      "duplicates": [dict(one) for one in row["duplicates"][:max(0, preview)]]}
                     for row in page],
        "total": len(shown),
        "counts": {"pictures": len(rows), "photos": ranked["photos"],
                   "different_ihbs": sum(1 for row in rows if row["ihbs"] > 1),
                   "same_ihb": sum(1 for row in rows if row["ihbs"] == 1),
                   "same_employee": sum(1 for row in rows if row["employees"] == 1),
                   "different_employees": sum(1 for row in rows if row["employees"] > 1)},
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

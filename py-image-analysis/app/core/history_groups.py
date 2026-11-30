"""History's Groups view: a subject's flagged or fraud photos, grouped by likeness.

A flagged photograph is usually like a photograph filed SOMEWHERE ELSE -- another
IHB, another employee -- and rarely like the same person's other flagged photos
(measured on stage 2026-11-26: 2624's nine fraud photos have no 95% look-alike
among themselves, and each was flagged against a different outside photo). So a
group holds the subject's own photos AND the photos they were flagged against:

* each own photo is joined to every photo a FLAGGED comparison matched it with
  (`image_comparisons`, fraud or suspected, the upload on the left);
* any two photos already in play that are alike by their stored vectors are
  joined too: 90% when both were filed for the same IHB, 95% otherwise. That
  joins groups but adds no photo of its own: a twin of a matched photo that
  nothing flagged is not evidence about this subject.

Why two bars. 90% everywhere (2026-11-26) chained one employee's selfies into one
group: his face makes any two of them 90-95% alike whatever the site, and one
link per step is enough (prod 2026-11-30: 4145's turned-away photos made one group
of 78 over 68 IHBs; 2624's flagged ones, 265 photos). Within one IHB that band is
the same site photographed again, which 95% would split; across IHBs it takes 95%.
Read straight from `image_vectors` among the photos in play (tens, so no index
walk), so Groups do not wait on the `image_lookalikes` fill.

No model call, no new table: two reads over a list the tab already holds.
`build_groups` is pure; `groups_for` reads the rows and hands them in.
"""
from typing import Any, Dict, Iterable, List, Optional

# The likeness that joins two photos already in play filed for the same IHB, and
# the one it takes across two IHBs (or when either IHB is unknown).
MIN_SIMILARITY = 0.90
ACROSS_IHBS_SIMILARITY = 0.95

_FLAGGED = ("fraud", "suspected")
_WORSE = {"": 0, "clean": 1, "unclear": 2, "suspected": 3, "fraud": 4}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _word(row: Dict[str, Any]) -> str:
    return _text(row.get("fraud")).lower()


def build_groups(own: Iterable[str], comparisons: Iterable[Dict[str, Any]],
                 alike: Iterable[Dict[str, Any]],
                 filings: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The groups, most of the subject's own photos first.

    `comparisons` are rows of `image_comparisons` with the subject's photos on the
    left (any verdict: an unflagged one only names the comparison a lone photo
    opens). `alike` are `{a_url, b_url, similarity}` pairs; a pair joins at
    `MIN_SIMILARITY` within one IHB and `ACROSS_IHBS_SIMILARITY` otherwise, and a
    pair without a similarity does not join. Each group is
    `{photos, own, ihbs, first_visit, last_visit}`; each photo is `{url, own,
    comparison_id, dealer_id, post_user, visit_date}`. An own photo opens its
    worst comparison; a matched photo, the flagged comparison that brought it in.
    """
    mine = [url for url in dict.fromkeys(_text(one) for one in own) if url]
    if not mine:
        return []
    owned = set(mine)
    info: Dict[str, Dict[str, Any]] = {
        url: {"url": url, "own": True, "comparison_id": None, "dealer_id": None,
              "post_user": None, "visit_date": None, "_rank": -1}
        for url in mine
    }
    parent = {url: url for url in mine}

    def find(url: str) -> str:
        while parent[url] != url:
            parent[url] = parent[parent[url]]
            url = parent[url]
        return url

    def join(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for row in comparisons:
        left, right = _text(row.get("left_url")), _text(row.get("right_url"))
        if left not in owned:
            continue
        word = _word(row)
        mine_row = info[left]
        mine_row["dealer_id"] = mine_row["dealer_id"] or _text(row.get("left_dealer_id")) or None
        mine_row["post_user"] = mine_row["post_user"] or _text(row.get("left_post_user")) or None
        mine_row["visit_date"] = mine_row["visit_date"] or _text(row.get("left_visit_date")) or None
        if _WORSE.get(word, 0) > mine_row["_rank"]:
            mine_row["_rank"] = _WORSE.get(word, 0)
            mine_row["comparison_id"] = _text(row.get("comparison_id")) or None
        if word not in _FLAGGED or not right or right == left:
            continue
        if right not in info:
            info[right] = {"url": right, "own": right in owned,
                           "comparison_id": _text(row.get("comparison_id")) or None,
                           "dealer_id": _text(row.get("right_dealer_id")) or None,
                           "post_user": _text(row.get("right_post_user")) or None,
                           "visit_date": _text(row.get("right_visit_date")) or None, "_rank": -1}
            parent[right] = right
        join(left, right)

    # An own photo no comparison describes -- a turned-away one never reached the
    # fraud check -- takes its IHB, filer and date from its intake check. Before the
    # likeness joins, which need its IHB.
    for url, filed in (filings or {}).items():
        photo = info.get(url)
        if not photo or not photo["own"]:
            continue
        for key in ("dealer_id", "post_user", "visit_date"):
            photo[key] = photo[key] or _text(filed.get(key)) or None

    for row in alike:
        a, b = _text(row.get("a_url")), _text(row.get("b_url"))
        if a not in parent or b not in parent or row.get("similarity") is None:
            continue
        ihb = info[a]["dealer_id"]
        same_ihb = bool(ihb) and ihb == info[b]["dealer_id"]
        if float(row["similarity"]) >= (MIN_SIMILARITY if same_ihb else ACROSS_IHBS_SIMILARITY):
            join(a, b)

    members: Dict[str, List[Dict[str, Any]]] = {}
    for url, photo in info.items():
        members.setdefault(find(url), []).append(photo)
    groups = []
    for photos in members.values():
        own_count = sum(1 for photo in photos if photo["own"])
        if not own_count:
            continue
        # The subject's own photos first, each side oldest first.
        photos.sort(key=lambda p: (not p["own"], p["visit_date"] or "", p["url"]))
        days = sorted(p["visit_date"] for p in photos if p["visit_date"])
        groups.append({
            "photos": [{k: v for k, v in p.items() if not k.startswith("_")} for p in photos],
            "own": own_count,
            "ihbs": len({p["dealer_id"] for p in photos if p["dealer_id"]}),
            "first_visit": days[0] if days else None,
            "last_visit": days[-1] if days else None,
        })
    groups.sort(key=lambda g: (-g["own"], -len(g["photos"]), g["photos"][0]["url"]))
    return groups


def _alike_sql(schema: str) -> str:
    """Every pair of the listed photos whose stored vectors are `min` or more alike,
    with that likeness: `build_groups` holds pairs across IHBs to a higher bar.
    Positional parameters (`record_db.select` takes no names): namespace, dimension,
    namespace, dimension, the links, the links, the bar."""
    distance = f"v1.embedding_v OPERATOR({schema}.<=>) v2.embedding_v"
    return (
        f"SELECT u1.source_url AS a_url, u2.source_url AS b_url, 1 - ({distance}) AS similarity "
        "FROM image_urls u1 JOIN image_urls u2 ON u1.source_url < u2.source_url "
        "JOIN image_vectors v1 ON v1.doc_id = u1.image_id AND v1.namespace = %s AND v1.dimension = %s "
        "JOIN image_vectors v2 ON v2.doc_id = u2.image_id AND v2.namespace = %s AND v2.dimension = %s "
        "WHERE u1.source_url = ANY(%s) AND u2.source_url = ANY(%s) "
        "AND v1.embedding_v IS NOT NULL AND v2.embedding_v IS NOT NULL "
        f"AND 1 - ({distance}) >= %s"
    )


def groups_for(own: Iterable[str], db, *, namespace: str = "", dimension: int = 1536,
               min_similarity: float = MIN_SIMILARITY) -> List[Dict[str, Any]]:
    """`build_groups` over the record database: the subject's comparisons, then the
    pairs `min_similarity` alike among every photo those brought in. Two reads."""
    mine = [url for url in dict.fromkeys(_text(one) for one in own) if url]
    if not mine:
        return []
    marks = ", ".join(["%s"] * len(mine))
    comparisons = db.select(
        "SELECT comparison_id, left_url, right_url, fraud, left_dealer_id, right_dealer_id, "
        "left_post_user, right_post_user, left_visit_date, right_visit_date "
        f"FROM image_comparisons WHERE left_url IN ({marks})",
        tuple(mine),
    ) or []
    nodes = set(mine) | {
        _text(row.get("right_url")) for row in comparisons
        if _word(row) in _FLAGGED and _text(row.get("right_url"))
    }
    alike = []
    schema = _vector_schema(db)
    if schema and len(nodes) > 1:
        links = sorted(nodes)
        alike = db.select(_alike_sql(schema), (
            namespace, dimension, namespace, dimension, links, links, float(min_similarity),
        )) or []
    filings = {
        _text(row.get("source_url")): row for row in db.select(
            "SELECT DISTINCT ON (source_url) source_url, dealer_id, post_user, visit_date "
            "FROM image_intake WHERE source_url = ANY(%s) ORDER BY source_url, checked_at DESC",
            (mine,),
        ) or []
    }
    return build_groups(mine, comparisons, alike, filings)


def _vector_schema(db) -> Optional[str]:
    """Where pgvector is installed; without it, groups are joined by comparisons alone."""
    from app.core.lookalikes import _vector_schema as schema_of

    return schema_of(db)

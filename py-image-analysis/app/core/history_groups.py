"""History's Groups view: a subject's flagged or fraud photos, grouped by likeness.

A flagged photograph is usually like a photograph filed SOMEWHERE ELSE -- another
IHB, another employee -- and rarely like the same person's other flagged photos
(measured on stage 2026-11-26: 2624's nine fraud photos have no 95% look-alike
among themselves, and each was flagged against a different outside photo). So a
group holds the subject's own photos AND the photos they were flagged against:

* each own photo is joined to every photo a FLAGGED comparison matched it with
  (`image_comparisons`, fraud or suspected, the upload on the left);
* any two photos already in play that are look-alikes (`image_lookalikes`, 95%,
  the Look-alike page's pairs) are joined too. Look-alikes join groups but add no
  photo of their own: a 95% twin of a matched photo that nothing flagged is not
  evidence about this subject.

Vector similarity at 90% was measured and left out: on one employee's photos the
90-95% band is mostly their own face at different sites.

No model call, no new table: two reads over a list the tab already holds.
`build_groups` is pure; `groups_for` reads the rows and hands them in.
"""
from typing import Any, Dict, Iterable, List, Optional

_FLAGGED = ("fraud", "suspected")
_WORSE = {"": 0, "clean": 1, "unclear": 2, "suspected": 3, "fraud": 4}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _word(row: Dict[str, Any]) -> str:
    return _text(row.get("fraud")).lower()


def build_groups(own: Iterable[str], comparisons: Iterable[Dict[str, Any]],
                 lookalikes: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The groups, most of the subject's own photos first.

    `comparisons` are rows of `image_comparisons` with the subject's photos on the
    left (any verdict: an unflagged one only names the comparison a lone photo
    opens). `lookalikes` are rows of `image_lookalikes`. Each group is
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

    for row in lookalikes:
        a, b = _text(row.get("a_url")), _text(row.get("b_url"))
        if a in parent and b in parent:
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


def groups_for(own: Iterable[str], db) -> List[Dict[str, Any]]:
    """`build_groups` over the record database: the subject's comparisons, then the
    look-alike pairs among every photo those brought in. Two bounded `IN (...)`s."""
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
    in_play = ", ".join(["%s"] * len(nodes))
    lookalikes = db.select(
        f"SELECT a_url, b_url FROM image_lookalikes WHERE a_url IN ({in_play}) AND b_url IN ({in_play})",
        tuple(nodes) * 2,
    ) or []
    return build_groups(mine, comparisons, lookalikes)

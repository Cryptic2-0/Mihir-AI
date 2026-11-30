"""History's Groups view: a subject's flagged (or fraud) photos with the photos they
were flagged against, joined where they share a photo or are look-alikes."""
from app.core.history_groups import build_groups


def _pair(cid, left, right, fraud="fraud", **side):
    return {"comparison_id": cid, "left_url": left, "right_url": right, "fraud": fraud,
            "left_dealer_id": side.get("ld", "D1"), "right_dealer_id": side.get("rd", "D9"),
            "left_post_user": "7", "right_post_user": side.get("ru", "8"),
            "left_visit_date": side.get("lday", "2026-10-02"), "right_visit_date": side.get("rday", "2026-09-01")}


def test_photos_sharing_a_matched_photo_are_one_group_with_it():
    groups = build_groups(
        ["own/a", "own/b", "own/c"],
        [_pair("c1", "own/a", "out/x"), _pair("c2", "own/b", "out/x", fraud="suspected"),
         _pair("c3", "own/c", "out/y")],
        [],
    )
    assert [sorted(p["url"] for p in g["photos"]) for g in groups] == [
        ["out/x", "own/a", "own/b"], ["out/y", "own/c"]]
    first = groups[0]
    assert first["own"] == 2 and first["ihbs"] == 2
    by_url = {p["url"]: p for p in first["photos"]}
    assert by_url["own/a"]["own"] is True and by_url["own/a"]["comparison_id"] == "c1"
    assert by_url["out/x"]["own"] is False and by_url["out/x"]["dealer_id"] == "D9"
    assert by_url["out/x"]["post_user"] == "8" and by_url["out/x"]["comparison_id"] in {"c1", "c2"}
    assert first["first_visit"] == "2026-09-01" and first["last_visit"] == "2026-10-02"


def test_look_alikes_join_groups_but_add_no_new_photos():
    groups = build_groups(
        ["own/a", "own/b"],
        [_pair("c1", "own/a", "out/x"), _pair("c2", "own/b", "out/y")],
        [{"a_url": "out/x", "b_url": "out/y", "similarity": 0.96},
         {"a_url": "own/a", "b_url": "stranger/z", "similarity": 0.99}],
    )
    assert len(groups) == 1
    assert sorted(p["url"] for p in groups[0]["photos"]) == ["out/x", "out/y", "own/a", "own/b"]


def test_a_photo_with_no_flagged_match_stands_alone_and_comes_last():
    groups = build_groups(
        ["own/a", "own/b", "own/lonely"],
        [_pair("c1", "own/a", "out/x"), _pair("c2", "own/b", "out/x"),
         _pair("c9", "own/lonely", "out/q", fraud="clean")],
        [],
    )
    assert [g["own"] for g in groups] == [2, 1]
    assert [p["url"] for p in groups[-1]["photos"]] == ["own/lonely"]
    # Nothing flagged it against another photo, but it still opens its own comparison.
    assert groups[-1]["photos"][0]["comparison_id"] == "c9"


def test_the_worst_comparison_is_the_one_a_photo_opens():
    groups = build_groups(
        ["own/a"],
        [_pair("c1", "own/a", "out/x", fraud="suspected"), _pair("c2", "own/a", "out/y", fraud="fraud")],
        [],
    )
    own = next(p for p in groups[0]["photos"] if p["own"])
    assert own["comparison_id"] == "c2"


def test_nothing_in_nothing_out():
    assert build_groups([], [], []) == []


def test_the_route_groups_the_tab_the_screen_is_on(client, monkeypatch):
    import app.api.v1.endpoints.history as module

    monkeypatch.setattr(module, "_our_urls", lambda **_: ["own/a", "own/b", "own/c", "own/d"])
    monkeypatch.setattr(module, "outcomes_for_urls",
                        lambda links: {"own/a": "flagged", "own/b": "flagged", "own/d": "refused"})
    monkeypatch.setattr(module, "ruled_fraud_urls", lambda links, excluded=(): {"own/c"})
    asked = []

    def grouped(own, db, **_):
        asked.append(sorted(own))
        return [{"photos": [{"url": u, "own": True, "comparison_id": None, "dealer_id": "D1",
                             "post_user": "7", "visit_date": None} for u in own],
                 "own": len(own), "ihbs": 1, "first_visit": None, "last_visit": None}]

    monkeypatch.setattr(module, "groups_for", grouped)
    monkeypatch.setattr(module, "get_record_db", lambda: object())
    monkeypatch.setattr(module, "record_db_enabled", lambda: True, raising=False)

    class _Directory:
        def dealer_names(self, ids):
            return {"D1": "Gupta Builders"}

        def user_names(self, ids):
            return {"7": "Asha Rao"}

    monkeypatch.setattr(module, "get_crm_directory", lambda: _Directory())

    flagged = client.get("/api/v1/history/users/7/groups?outcome=flagged").json()
    fraud = client.get("/api/v1/history/dealers/D1/groups?outcome=fraud").json()
    refused = client.get("/api/v1/history/users/7/groups?outcome=refused").json()
    assert asked == [["own/a", "own/b"], ["own/c"], ["own/d"]]
    assert refused["outcome"] == "refused" and refused["photos"] == 1
    assert flagged["outcome"] == "flagged" and flagged["photos"] == 2
    photo = flagged["groups"][0]["photos"][0]
    assert photo["dealer_name"] == "Gupta Builders" and photo["user_name"] == "Asha Rao"
    assert fraud["groups"][0]["own"] == 1
    assert client.get("/api/v1/history/users/7/groups?outcome=all").status_code == 400


class _VectorsDb:
    """Answers the two reads `groups_for` makes, and keeps the similarity read's SQL."""

    def __init__(self, comparisons, alike):
        self.comparisons, self.alike, self.sql = comparisons, alike, []

    def select(self, sql, params=()):
        self.sql.append((sql, params))
        if "FROM image_comparisons" in sql:
            return self.comparisons
        if "FROM image_intake" in sql:
            return [{"source_url": "own/a", "dealer_id": "D1", "post_user": "7", "visit_date": "2026-10-02"}]
        if "pg_extension" in sql:
            return [{"schema": "public"}]
        if "image_vectors" in sql:
            return self.alike
        raise AssertionError(sql)


def test_groups_join_photos_90_percent_alike_read_from_the_vectors():
    from app.core.history_groups import MIN_SIMILARITY, groups_for

    # Both matched photos are filed under D9 (see `_pair`), so 90% is enough.
    db = _VectorsDb([_pair("c1", "own/a", "out/x"), _pair("c2", "own/b", "out/y")],
                    [{"a_url": "out/x", "b_url": "out/y", "similarity": 0.91}])
    groups = groups_for(["own/a", "own/b"], db, namespace="ns", dimension=1536)
    assert MIN_SIMILARITY == 0.90
    assert len(groups) == 1 and groups[0]["own"] == 2
    sql, params = next((s, p) for s, p in db.sql if "image_vectors" in s)
    assert "AS similarity" in sql
    assert "image_lookalikes" not in sql
    assert params[:4] == ("ns", 1536, "ns", 1536) and params[-1] == 0.90
    assert params[4] == params[5] == ["out/x", "out/y", "own/a", "own/b"]
    assert "%(" not in sql


def test_turned_away_photos_group_by_likeness_and_take_their_filing_from_intake():
    """A refused photo never reached the fraud check: no comparison names it, so
    likeness alone groups it, and its intake check says where and when it was filed."""
    groups = build_groups(
        ["own/r1", "own/r2", "own/r3"], [],
        [{"a_url": "own/r1", "b_url": "own/r2", "similarity": 0.91}],
        {"own/r1": {"dealer_id": "D1", "post_user": "7", "visit_date": "2026-10-03"},
         "own/r2": {"dealer_id": "D1", "post_user": "7", "visit_date": "2026-10-04"},
         "own/r3": {"dealer_id": "D2", "post_user": "7", "visit_date": "2026-10-05"}},
    )
    assert [sorted(p["url"] for p in g["photos"]) for g in groups] == [["own/r1", "own/r2"], ["own/r3"]]
    first = {p["url"]: p for p in groups[0]["photos"]}
    assert first["own/r1"]["dealer_id"] == "D1" and first["own/r1"]["visit_date"] == "2026-10-03"
    assert first["own/r1"]["comparison_id"] is None


def _filed(**dealers):
    return {"own/" + url: {"dealer_id": dealer, "post_user": "7", "visit_date": "2026-10-01"}
            for url, dealer in dealers.items()}


def _alike(a, b, similarity):
    return {"a_url": "own/" + a, "b_url": "own/" + b, "similarity": similarity}


def _sets(groups):
    return sorted(sorted(p["url"][4:] for p in g["photos"]) for g in groups)


def test_one_employees_selfies_at_different_ihbs_do_not_join_at_90():
    """Prod 2026-11-30, employee 4145: his face makes his selfies 90-95% alike at
    any site, and chained they made one group of 78 photos over 68 IHBs."""
    urls = ["a", "b", "c", "d"]
    groups = build_groups(
        ["own/" + u for u in urls], [],
        [_alike("a", "b", 0.93), _alike("b", "c", 0.92), _alike("c", "d", 0.94)],
        _filed(a="D1", b="D2", c="D3", d="D4"),
    )
    assert _sets(groups) == [["a"], ["b"], ["c"], ["d"]]


def test_across_ihbs_it_takes_95_and_within_one_ihb_90():
    groups = build_groups(
        ["own/a", "own/b", "own/c", "own/d", "own/e"], [],
        [_alike("a", "b", 0.91),    # same IHB, re-photographed: joins
         _alike("c", "d", 0.95),    # different IHBs, at the bar: joins
         _alike("d", "e", 0.949)],  # different IHBs, under it: does not
        _filed(a="D1", b="D1", c="D2", d="D3", e="D4"),
    )
    assert _sets(groups) == [["a", "b"], ["c", "d"], ["e"]]


def test_a_photo_with_no_known_ihb_needs_95_to_join():
    groups = build_groups(
        ["own/a", "own/b", "own/c"], [],
        [_alike("a", "b", 0.93), _alike("a", "c", 0.97)],
        _filed(a="D1"),
    )
    assert _sets(groups) == [["a", "c"], ["b"]]


"""The fraud check keeps its own corpus-wide matches as look-alike pairs.

`_by_match` already finds the upload's nearest stored photographs, scored; it now
hands them to `_remember_lookalikes`, which stores the ones at 95% or more. Never
at the check's expense: a failure to remember is logged and the matches return.
"""
from app.core import candidates


class _Store:
    def get_vector(self, image_id):
        return [0.1, 0.2]

    def search(self, vector, top_k=5):
        return [("img-up", 1.0, {"source_url": "u/up"}),
                ("img-b", 0.97, {"source_url": "u/b"}),
                ("img-c", 0.80, {"source_url": "u/c"})]


def test_the_corpus_search_hands_its_matches_to_be_remembered(monkeypatch):
    seen = []
    monkeypatch.setattr(candidates, "_remember_lookalikes", lambda image_id, hits: seen.append((image_id, hits)))
    picked = candidates._by_match(_Store(), "img-up", 5, [])
    assert [link for link, _ in picked] == ["u/b", "u/c"]
    assert seen and seen[0][0] == "img-up" and [one[0] for one in seen[0][1]] == ["img-up", "img-b", "img-c"]


def test_a_failure_to_remember_never_costs_the_check(monkeypatch):
    def broken(image_id, hits):
        raise RuntimeError("database down")

    monkeypatch.setattr(candidates, "_remember_lookalikes", broken)
    gaps = []
    picked = candidates._by_match(_Store(), "img-up", 5, gaps)
    assert [link for link, _ in picked] == ["u/b", "u/c"] and gaps == []


def test_remembering_writes_through_the_look_alike_store(monkeypatch):
    from app.core import lookalikes

    kept = []
    monkeypatch.setattr(candidates, "_record_db_for_lookalikes", lambda: "db")
    monkeypatch.setattr(lookalikes, "remember", lambda db, image_id, hits: kept.append((db, image_id, len(hits))))
    candidates._remember_lookalikes("img-up", [("img-b", 0.97, {})])
    assert kept == [("db", "img-up", 1)]

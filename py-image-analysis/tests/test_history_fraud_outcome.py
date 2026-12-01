"""History's "Fraud" tab: the photographs head office ruled fraud.

The same rule as the fraud employee report (`app/core/fraud_employees.py`): the
flag UPHELD (`decision` = 0) on fraud grounds, by a named reviewer who is not on
the excluded list. A refusal upheld, an approval, an open row and a test ruling
are not fraud.
"""
from app.core.history import ruled_fraud_urls


def _ruling(db, image_id, url, *, decision, reason="fraud", reviewer="soumya"):
    db.execute(
        "INSERT INTO image_reviews (image_id, subject, source_url, reason, decision, reviewer, "
        "opened_at, decided_at) VALUES (%s, '', %s, %s, %s, %s, now(), now())",
        (image_id, url, reason, decision, reviewer),
    )


def test_only_frauds_head_office_upheld_count(record_tables):
    db = record_tables
    db.execute("DELETE FROM image_reviews")
    try:
        _ruling(db, "i1", "u/fraud", decision=0)
        _ruling(db, "i2", "u/both", decision=0, reason="challenge; fraud")
        _ruling(db, "i3", "u/refusal", decision=0, reason="challenge")
        _ruling(db, "i4", "u/approved", decision=1)
        _ruling(db, "i5", "u/open", decision=None, reviewer="")
        _ruling(db, "i6", "u/smoke", decision=0, reviewer="smoke-test")
        _ruling(db, "i7", "u/withdrawn", decision=0, reviewer="")
        _ruling(db, "i8", "u/elsewhere", decision=0)

        found = ruled_fraud_urls(
            ["u/fraud", "u/both", "u/refusal", "u/approved", "u/open", "u/smoke", "u/withdrawn", "u/none"],
            excluded=["smoke-test"], db=db,
        )
        assert found == {"u/fraud", "u/both"}
        assert ruled_fraud_urls([], excluded=[], db=db) == set()
    finally:
        db.execute("DELETE FROM image_reviews")


def test_the_fraud_tab_narrows_the_visits_to_those_photographs(monkeypatch):
    import app.api.v1.endpoints.history as module

    monkeypatch.setattr(module, "_our_urls", lambda **_: ["u/a", "u/b", "u/c"])
    asked = {}

    def ruled(links, *, excluded=()):
        asked["links"], asked["excluded"] = list(links), list(excluded)
        return {"u/b"}

    monkeypatch.setattr(module, "ruled_fraud_urls", ruled)
    terms = module._filters(None, None, "all", "fraud", post_user="2624")
    assert terms["urls"] == ["u/b"] and terms["without_urls"] is False
    assert asked["links"] == ["u/a", "u/b", "u/c"]
    assert "smoke-test" in asked["excluded"]


def test_an_unknown_outcome_still_means_everything(monkeypatch):
    import app.api.v1.endpoints.history as module

    terms = module._filters(None, None, "all", "nonsense", post_user="2624")
    assert "urls" not in terms


def test_flagged_is_what_still_waits_for_head_office(record_tables):
    """A ruled flag leaves History's Flagged tab and count; the report's count stays."""
    from app.core.history import coverage_for, outcomes_for_urls

    db = record_tables
    db.execute("DELETE FROM image_comparisons")
    db.execute("DELETE FROM image_reviews")
    try:
        urls = ["u/open", "u/upheld", "u/cleared", "u/reopened", "u/none"]
        for n, url in enumerate(urls):
            db.execute(
                "INSERT INTO image_comparisons (comparison_id, left_url, right_url, left_post_user, fraud) "
                "VALUES (%s, %s, 'm', '2624', 'suspected')", (f"{n}" * 64, url))
        _ruling(db, "i1", "u/open", decision=None, reviewer="")
        _ruling(db, "i2", "u/upheld", decision=0)
        _ruling(db, "i3", "u/cleared", decision=1)
        # Ruled under one visit, reopened under another: still waiting.
        _ruling(db, "i4", "u/reopened", decision=0)
        db.execute(
            "INSERT INTO image_reviews (image_id, subject, source_url, reason, decision, reviewer, "
            "opened_at) VALUES ('i4', 'dh:2', 'u/reopened', 'fraud', NULL, '', now())")

        kinds = outcomes_for_urls(urls, db=db)
        assert {u for u, w in kinds.items() if w == "flagged"} == {"u/open", "u/reopened", "u/none"}
        assert kinds["u/upheld"] == "examined" and kinds["u/cleared"] == "examined"

        assert coverage_for(post_user="2624", db=db, awaiting_only=True).flagged == 3
        assert coverage_for(post_user="2624", db=db).flagged == 5
        assert coverage_for(post_user="x", urls=urls, db=db, awaiting_only=True).flagged == 3
    finally:
        db.execute("DELETE FROM image_reviews")
        db.execute("DELETE FROM image_comparisons")

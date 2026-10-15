"""The harness itself: it costs nothing and touches no table but to read."""
from tests_live.conftest import DECOY_FLOOR


def test_harness_picks_fresh_visits_and_cleans_up(fresh_visits, decoy_ids, spend):
    from app.core.record_db import get_record_db

    visits = fresh_visits(2)
    assert len(visits) == 2
    assert all(visit["source_url"].startswith("https://") for visit in visits)
    links = [visit["source_url"] for visit in visits]
    known = get_record_db().select("SELECT source_url FROM image_urls WHERE source_url = ANY(%s)", (links,))
    assert known == []

    ids = decoy_ids(2)
    assert len(ids) == 2 and all(i >= DECOY_FLOOR for i in ids)
    assert spend.total_inr() == 0.0

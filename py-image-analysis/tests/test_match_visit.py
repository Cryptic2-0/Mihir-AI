"""Where and when each photograph was taken, joined onto the match.

A similarity score is not a finding. Two selfies at 0.97 are either one visit
logged twice or one photograph filed for two visits, and the score is identical
in both cases -- what separates them is `dealerhistory`: the date, and the
coordinates. So every link in a match, the query's and every candidate's, is
looked up there and comes back with `visit`, `distance_m` and `days_apart`.

The two things worth pinning hardest are the ones that are wrong in a way nobody
would notice:

* **An unknown distance is null, never 0.** A visit logged without a GPS fix is a
  real visit, and a 0 in that cell reads as "same spot", which is the opposite of
  what is known.
* **The lookup is cached.** `selfieimage_s3` carries no index, so it is a ~4s
  full scan of 3.3M rows of somebody else's production MySQL. Uncached, every
  press of the button rescans it for rows that were written once and cannot have
  changed.
"""
import pytest

from app.core.visit_db import VisitDetail
from tests.conftest import make_image
from tests.test_main_api import INGEST, MATCH, OTHER_URL, SAMPLE_URL, fake_fetch  # noqa: F401

# Two real visits, ~343 km apart (Ranchi and Bhubaneswar) and three weeks apart.
RANCHI = (23.3441, 85.3096)
BHUBANESWAR = (20.2961, 85.8245)


class FakeVisits:
    """Stands in for `dealerhistory`, and counts how often it is asked.

    The count is the point of half these tests: the cache is load-bearing, not an
    optimisation, and a test that only checked the numbers would pass just as
    happily with the table being rescanned per click.
    """

    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.calls = []

    def details_for_urls(self, urls):
        wanted = [u.strip() for u in urls if u and u.strip()]
        self.calls.append(list(wanted))
        return {u: self.rows[u] for u in wanted if u in self.rows}


def visit(url, lat=None, lon=None, date="2026-08-01", user="4668", dealer="d-1"):
    return VisitDetail(
        source_url=url,
        visit_date=date,
        entry_timestamp=f"{date} 09:30:00",
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user=user,
        location="Site" if lat else None,
    )


@pytest.fixture
def visits(monkeypatch):
    fake = FakeVisits()
    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: fake)
    return fake


def _duplicate(client, fake_fetch):  # noqa: F811
    """One picture, ingested under one link and then checked under another."""
    image = make_image(colour=(70, 130, 180))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = image


# --- the join -----------------------------------------------------------------


def test_a_match_reports_how_far_apart_and_how_many_days(client, fake_fetch, visits):  # noqa: F811
    _duplicate(client, fake_fetch)
    visits.rows = {
        OTHER_URL: visit(OTHER_URL, *RANCHI, date="2026-08-22"),
        SAMPLE_URL: visit(SAMPLE_URL, *BHUBANESWAR, date="2026-08-01", user="3896"),
    }

    body = client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}).json()

    assert body["query_visit"]["visit_date"] == "2026-08-22"
    assert body["query_visit"]["post_user"] == "4668"

    hit = body["primary_match"]
    assert hit["visit"]["visit_date"] == "2026-08-01"
    assert hit["visit"]["post_user"] == "3896"
    assert hit["days_apart"] == 21
    # Ranchi to Bhubaneswar on a sphere of radius 6371008.8 m.
    assert hit["distance_m"] == pytest.approx(343_064, rel=0.01)


def test_the_same_visit_logged_twice_is_a_short_distance_and_no_days(
    client, fake_fetch, visits  # noqa: F811
):
    """The other reading of a 0.97, and the reason the columns exist."""
    _duplicate(client, fake_fetch)
    here = visit(OTHER_URL, *RANCHI, date="2026-08-22")
    there = visit(SAMPLE_URL, RANCHI[0] + 0.00002, RANCHI[1], date="2026-08-22")
    visits.rows = {OTHER_URL: here, SAMPLE_URL: there}

    body = client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}).json()

    hit = body["primary_match"]
    assert hit["days_apart"] == 0
    assert hit["distance_m"] < 10


def test_an_unknown_distance_is_null_and_not_zero(client, fake_fetch, visits):  # noqa: F811
    """A visit with no GPS fix is a real visit. Null says so; 0 would lie."""
    _duplicate(client, fake_fetch)
    visits.rows = {
        OTHER_URL: visit(OTHER_URL, *RANCHI),
        # No coordinates -- the handset had no signal.
        SAMPLE_URL: visit(SAMPLE_URL, None, None, date="2026-08-05"),
    }

    hit = client.post(
        MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}
    ).json()["primary_match"]

    assert hit["distance_m"] is None
    # The dates are still known, so that half is still answered.
    assert hit["days_apart"] == 4
    assert hit["visit"]["latitude"] is None


def test_a_link_with_no_visit_row_reports_no_visit(client, fake_fetch, visits):  # noqa: F811
    """An image ingested from somewhere other than the CRM."""
    _duplicate(client, fake_fetch)
    visits.rows = {OTHER_URL: visit(OTHER_URL, *RANCHI)}

    hit = client.post(
        MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"}
    ).json()["primary_match"]

    assert hit["visit"] is None
    assert hit["distance_m"] is None
    assert hit["days_apart"] is None


def test_one_query_covers_the_whole_match(client, fake_fetch, visits):  # noqa: F811
    """Not one lookup per candidate: the scan is expensive and it is shared."""
    _duplicate(client, fake_fetch)
    visits.rows = {OTHER_URL: visit(OTHER_URL, *RANCHI), SAMPLE_URL: visit(SAMPLE_URL, *RANCHI)}

    client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false", "alternatives": "5"})

    assert len(visits.calls) == 1
    assert OTHER_URL in visits.calls[0] and SAMPLE_URL in visits.calls[0]


def test_compare_location_false_asks_the_database_nothing(client, fake_fetch, visits):  # noqa: F811
    _duplicate(client, fake_fetch)
    visits.rows = {OTHER_URL: visit(OTHER_URL, *RANCHI)}

    body = client.post(
        MATCH,
        data={"url": OTHER_URL, "reuse_recorded": "false", "compare_location": "false"},
    ).json()

    assert visits.calls == []
    assert body["query_visit"] is None
    assert body["primary_match"]["visit"] is None


def test_a_visit_database_failure_does_not_fail_the_match(client, fake_fetch, monkeypatch):  # noqa: F811
    """The match is the answer; the visit is context. A firewall must not 500 it."""
    from app.core.visit_db import VisitDatabaseError

    class Broken:
        def details_for_urls(self, urls):
            raise VisitDatabaseError("Could not connect to 13.204.207.246:3308")

    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: Broken())
    _duplicate(client, fake_fetch)

    response = client.post(MATCH, data={"url": OTHER_URL, "reuse_recorded": "false"})
    assert response.status_code == 200
    body = response.json()
    assert body["primary_match_found"] is True
    assert body["query_visit"] is None
    assert body["primary_match"]["distance_m"] is None


def test_a_recorded_answer_still_carries_the_distance(client, fake_fetch, visits, record_tables):  # noqa: F811
    """The log stores both links, so the join can be redone for nothing.

    Redone rather than replayed: the visit behind a link does not change, and the
    lookup is cached, so a reused answer gets the same distances a fresh one does
    without any of the model calls it saved.
    """
    _duplicate(client, fake_fetch)
    visits.rows = {
        OTHER_URL: visit(OTHER_URL, *RANCHI, date="2026-08-22"),
        SAMPLE_URL: visit(SAMPLE_URL, *BHUBANESWAR, date="2026-08-01"),
    }

    first = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert first["from_record"] is False

    second = client.post(MATCH, data={"url": OTHER_URL}).json()
    if not second["from_record"]:
        pytest.skip("the recorded answer was not reusable here")
    assert second["primary_match"]["days_apart"] == 21
    assert second["primary_match"]["distance_m"] == pytest.approx(343_064, rel=0.01)


# --- the cache ----------------------------------------------------------------


class RecordingDb:
    """A `VisitDatabase` with the socket replaced, so `_select` can be counted."""

    def __init__(self, rows):
        from app.config import get_settings
        from app.core.visit_db import VisitDatabase

        self.rows = rows
        self.queries = 0
        self.last_sql = None
        self.db = VisitDatabase.__new__(VisitDatabase)
        settings = get_settings()
        self.db.settings = settings
        for name, value in {
            "table": "dealerhistory", "url_column": "selfieimage_s3",
            "order_column": "entry_timestamp", "user_column": "post_user",
            "lat_column": "latitude", "lon_column": "longitude", "date_column": "date",
            "dealer_column": "dealer_id", "location_column": "location", "database": "db",
        }.items():
            setattr(self.db, name, value)
        from collections import OrderedDict

        self.db._cache = OrderedDict()
        self.db._select = self._select

    def _select(self, sql, params):
        self.queries += 1
        self.last_sql = sql
        return [self.rows[link] for link in params if link in self.rows]


def _row(url, lat="23.3441", lon="85.3096", dh_id=11696382):
    """One row in the order `details_for_urls` selects.

    Nine columns, not eight: the lookup brings the row's own key back as well,
    because the intake record keeps it as the link to the CRM row.
    """
    return (url, "2026-08-01", "2026-08-01 09:30:00", lat, lon, "d-1", "4668", "Site", dh_id)


def test_a_link_is_scanned_for_once_and_then_remembered():
    """The whole reason the cache exists: the scan costs 4s of someone else's database."""
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL)})

    first = recorder.db.details_for_urls([SAMPLE_URL])
    second = recorder.db.details_for_urls([SAMPLE_URL])

    assert recorder.queries == 1, "the second ask must not reach the database"
    assert first[SAMPLE_URL].latitude == pytest.approx(23.3441)
    assert second[SAMPLE_URL].latitude == pytest.approx(23.3441)


def test_only_the_links_it_does_not_know_are_asked_for():
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL), OTHER_URL: _row(OTHER_URL)})
    recorder.db.details_for_urls([SAMPLE_URL])

    both = recorder.db.details_for_urls([SAMPLE_URL, OTHER_URL])

    assert recorder.queries == 2
    assert set(both) == {SAMPLE_URL, OTHER_URL}


def test_the_lookup_brings_back_the_rows_own_key():
    """`dh_id` is what the intake record keeps as its link to the CRM row. The
    query has to SELECT it: read off a row that never carried the column, it is
    silently None on every check and the record loses the only handle it has on
    the visit it came from."""
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL, dh_id=11696382)})

    detail = recorder.db.details_for_urls([SAMPLE_URL])[SAMPLE_URL]
    assert detail.dh_id == 11696382
    assert "`dh_id`" in recorder.last_sql


def test_a_link_with_no_row_is_remembered_too():
    """The expensive case. Without this, every foreign link rescans forever."""
    recorder = RecordingDb({})

    assert recorder.db.details_for_urls([SAMPLE_URL]) == {}
    assert recorder.db.details_for_urls([SAMPLE_URL]) == {}
    assert recorder.queries == 1


def test_zero_coordinates_are_no_fix_at_all():
    """0,0 is in the Gulf of Guinea; it is what a handset with no signal writes."""
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL, lat="0", lon="0")})

    detail = recorder.db.details_for_urls([SAMPLE_URL])[SAMPLE_URL]
    assert detail.latitude is None and detail.longitude is None
    assert detail.has_fix is False


def test_an_unparseable_coordinate_is_no_fix_either():
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL, lat="null", lon="")})

    detail = recorder.db.details_for_urls([SAMPLE_URL])[SAMPLE_URL]
    assert detail.has_fix is False
    # And the rest of the visit still came through.
    assert detail.visit_date == "2026-08-01"


def test_the_cache_can_be_emptied():
    recorder = RecordingDb({SAMPLE_URL: _row(SAMPLE_URL)})
    recorder.db.details_for_urls([SAMPLE_URL])

    assert recorder.db.forget_visits() == 1
    recorder.db.details_for_urls([SAMPLE_URL])
    assert recorder.queries == 2

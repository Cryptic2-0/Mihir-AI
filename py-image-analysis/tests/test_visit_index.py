"""The visit location index: our own indexed copy of where every visit was filed.

The location search used to scan all 3.4 million rows of the CRM's visit table
on every upload (1.97 s, measured). The index answers the same question from a
small table of our own, with a Redis geo set over it. What has to hold:

- it returns exactly the visits the CRM scan would, newest first;
- it is only trusted when it is COMPLETE for the settings in force -- a search
  over a partial index would silently miss neighbours, and a missed neighbour
  is a missed fraud -- and otherwise says so, so the caller scans the CRM;
- a sync picks up new visits, and re-reads the newest ones, because a visit's
  photograph link is written a moment after its row is;
- Redis is an accelerator, never the record: when it is down, empty or behind,
  the same answer comes from Postgres.

Postgres, the CRM and Redis are all stood in for; the SQL itself is exercised by
`scripts/build_visit_index.py` against the real databases.
"""
import math

import pytest

from app.config import Settings
from app.core import visit_index
from app.core.geo import bounding_box, haversine_m
from app.core.visit_db import VisitDetail
from app.core.visit_index import VisitIndex


def visit(dh_id, lat=22.5, lon=88.3, dealer="d1", when=None):
    return VisitDetail(
        source_url=f"https://x.invalid/{dh_id}.png", visit_date="2026-10-01",
        # Later ids are later visits, so "newest first" is "highest id first".
        entry_timestamp=when or f"2026-10-{1 + dh_id // 100:02d} 10:{dh_id % 60:02d}:00",
        latitude=lat, longitude=lon, dealer_id=dealer, post_user="7", location="", dh_id=dh_id,
    )


class FakeCrm:
    """`dealerhistory`, as far as the index reads it."""

    def __init__(self, visits, newest=None):
        self.visits = {one.dh_id: one for one in visits}
        self.newest = newest
        self.asked = []

    def eligible_bounds(self):
        if not self.visits:
            return None, self.newest
        return min(self.visits), self.newest_dh_id()

    def newest_dh_id(self):
        return self.newest if self.newest is not None else max(self.visits, default=None)

    def eligible_between(self, after, upto):
        self.asked.append((after, upto))
        return [self.visits[key] for key in sorted(self.visits) if after < key <= upto]


class FakeRedis:
    """A geo set and two strings, which is all the mirror uses."""

    def __init__(self):
        self.points = {}
        self.strings = {}
        self.down = False

    def _check(self):
        if self.down:
            raise ConnectionError("redis is down")

    def geoadd(self, name, values):
        self._check()
        for i in range(0, len(values), 3):
            self.points[str(values[i + 2])] = (values[i], values[i + 1])

    def zrem(self, name, *members):
        self._check()
        for member in members:
            self.points.pop(str(member), None)

    def zcard(self, name):
        self._check()
        return len(self.points)

    def geosearch(self, name, longitude=None, latitude=None, radius=None, unit="m", **_):
        self._check()
        return [
            member for member, (lon, lat) in self.points.items()
            if haversine_m(latitude, longitude, lat, lon) <= radius
        ]

    def get(self, key):
        self._check()
        return self.strings.get(key)

    def set(self, key, value, ex=None):
        self._check()
        self.strings[key] = value

    def delete(self, *keys):
        self._check()
        for key in keys:
            self.strings.pop(key, None)
            if key == visit_index.GEO_KEY:
                self.points.clear()


class MemoryIndex(VisitIndex):
    """The index with its Postgres touch points held in memory."""

    def __init__(self, crm, redis=None, **settings):
        base = {"record_db_host": "db.example.com", "account_type_id": 10,
                "db_min_date": "2025-06-01", "visit_index_chunk": 100, "visit_index_tail": 50}
        base.update(settings)
        super().__init__(db=object(), crm=crm, redis=redis, settings=Settings(**base))
        self.rows = {}
        self.saved = None
        # What each `_replace_range` removed and wrote.
        self.writes = []

    def _load_state(self):
        return dict(self.saved) if self.saved else None

    def _save_state(self, state):
        self.saved = dict(state)

    def _replace_range(self, after, upto, visits):
        wanted = {one.dh_id: one for one in visits}
        removed = [key for key in self.rows if after < key <= upto and key not in wanted]
        for key in removed:
            del self.rows[key]
        written = [key for key, one in wanted.items() if self.rows.get(key) != one]
        for key in written:
            self.rows[key] = wanted[key]
        self.writes.append((removed, written))
        return removed, written

    def _drop_upto(self, dh_id):
        for key in [key for key in self.rows if key <= dh_id]:
            del self.rows[key]

    def _count(self):
        return len(self.rows)

    def _box_rows(self, min_lat, max_lat, min_lon, max_lon, limit, ids=None):
        pool = self.rows.values() if ids is None else [self.rows[i] for i in ids if i in self.rows]
        found = [one for one in pool
                 if min_lat <= one.latitude <= max_lat and min_lon <= one.longitude <= max_lon]
        found.sort(key=lambda one: one.entry_timestamp or "", reverse=True)
        return found[:limit] if limit else found

    def _points_after(self, after, limit):
        keys = sorted(key for key in self.rows if key > after)[:limit]
        return [(key, self.rows[key].latitude, self.rows[key].longitude) for key in keys]


HERE = (22.5, 88.3)
NEAR = (22.5005, 88.3005)      # about 75 m away
FAR = (23.5, 88.3)             # about 111 km away


def box(radius=300.0):
    return bounding_box(HERE[0], HERE[1], radius)


@pytest.fixture
def crm():
    return FakeCrm([
        visit(101, *HERE), visit(102, *NEAR), visit(103, *FAR), visit(250, *NEAR, dealer="d2"),
    ])


def test_an_index_that_was_never_built_does_not_answer(crm):
    index = MemoryIndex(crm)
    assert index.usable() is False
    assert index.visits_in_box(*box()) is None


def test_build_copies_every_eligible_visit_and_records_its_range(crm):
    index = MemoryIndex(crm)
    built = index.build()
    assert sorted(index.rows) == [101, 102, 103, 250]
    assert (built["low"], built["high"], built["rows"]) == (100, 250, 4)
    assert index.usable() is True
    # In primary-key chunks, never one read of everything.
    assert crm.asked == [(100, 200), (200, 250)]


def test_a_search_returns_what_is_inside_the_box_newest_first(crm):
    index = MemoryIndex(crm)
    index.build()
    found = index.visits_in_box(*box())
    assert [one.dh_id for one in found] == [250, 102, 101]      # by entry_timestamp, newest first
    assert all(isinstance(one, VisitDetail) for one in found)
    assert found[0].source_url == "https://x.invalid/250.png"


def test_a_search_honours_its_limit(crm):
    index = MemoryIndex(crm)
    index.build()
    assert len(index.visits_in_box(*box(), limit=2)) == 2


def test_an_index_built_for_another_account_kind_is_not_trusted(crm):
    index = MemoryIndex(crm)
    index.build()
    other = MemoryIndex(crm, account_type_id=4)
    other.rows, other.saved = index.rows, index.saved
    assert other.usable() is False
    assert other.visits_in_box(*box()) is None


def test_an_index_built_for_another_date_floor_is_not_trusted(crm):
    index = MemoryIndex(crm)
    index.build()
    other = MemoryIndex(crm, db_min_date="2024-01-01")
    other.rows, other.saved = index.rows, index.saved
    assert other.usable() is False


def test_sync_picks_up_visits_filed_since(crm):
    index = MemoryIndex(crm)
    index.build()
    crm.visits[300] = visit(300, *HERE)
    synced = index.sync()
    assert 300 in index.rows
    assert synced["high"] == 300
    assert [one.dh_id for one in index.visits_in_box(*box())] == [300, 250, 102, 101]


def test_sync_rereads_the_newest_visits_because_the_photograph_arrives_late(crm):
    """A row is created first and its link written a moment later. A sync that
    only ever read past its high-water mark would never see that visit."""
    index = MemoryIndex(crm)
    crm.newest = 260                       # 255 exists in the table, with no photograph yet
    index.build()
    assert index.saved["high"] == 260
    crm.visits[255] = visit(255, *HERE)    # the link has now been written
    index.sync()
    assert 255 in index.rows


def test_sync_drops_a_recent_visit_that_stopped_being_eligible(crm):
    index = MemoryIndex(crm)
    index.build()
    del crm.visits[250]
    index.sync()
    assert 250 not in index.rows


def test_sync_before_a_build_does_nothing(crm):
    index = MemoryIndex(crm)
    assert index.sync() is None
    assert index.rows == {}


def test_a_rebuild_forgets_visits_below_the_new_floor(crm):
    index = MemoryIndex(crm)
    index.build()
    del crm.visits[101]
    del crm.visits[102]                    # the floor moved: 103 is now the first eligible
    index.build()
    assert sorted(index.rows) == [103, 250]
    assert index.saved["low"] == 102


# --- the Redis mirror ---------------------------------------------------------


def test_the_mirror_is_filled_by_a_build_and_used_by_a_search(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    assert sorted(redis.points) == ["101", "102", "103", "250"]
    asked = []
    real = index._box_rows
    index._box_rows = lambda *a, ids=None, **k: asked.append(ids) or real(*a, ids=ids, **k)
    found = index.visits_in_box(*box())
    assert [one.dh_id for one in found] == [250, 102, 101]
    assert sorted(asked[0]) == [101, 102, 250], "the ids came from the geo set"


def test_a_mirror_that_is_behind_is_not_used(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    redis.points.pop("250")                # Redis lost an entry: it no longer matches
    asked = []
    real = index._box_rows
    index._box_rows = lambda *a, ids=None, **k: asked.append(ids) or real(*a, ids=ids, **k)
    found = index.visits_in_box(*box())
    assert [one.dh_id for one in found] == [250, 102, 101], "Postgres still has it"
    assert asked == [None], "the search went to Postgres, not to the geo set"


def test_redis_down_changes_nothing_about_the_answer(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    redis.down = True
    assert [one.dh_id for one in index.visits_in_box(*box())] == [250, 102, 101]


def test_a_sync_keeps_the_mirror_in_step(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    crm.visits[300] = visit(300, *HERE)
    del crm.visits[250]
    index.sync()
    assert sorted(redis.points) == ["101", "102", "103", "300"]
    assert index.mirror_ready() is True


def test_a_sync_with_nothing_new_writes_nothing_to_the_mirror(crm):
    """The tail is re-read every 30 s and is almost always unchanged: re-adding
    it each time was 575 geo writes a sync into an append-only-file Redis."""
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    added = []
    real = redis.geoadd
    redis.geoadd = lambda name, values: added.append(values) or real(name, values)
    index.sync()
    assert added == []
    assert index.mirror_ready() is True


def test_a_sync_mirrors_only_the_visit_that_changed(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    crm.visits[250] = visit(250, *FAR, dealer="d2")
    index.sync()
    assert index.writes[-1] == ([], [250])
    assert redis.points["250"] == (FAR[1], FAR[0])


# --- the SQL, against the test schema -------------------------------------------


def _stored(db):
    """Each row's physical version: it moves whenever the row is rewritten."""
    return {row["dh_id"]: (row["ctid"], row["xmin"]) for row in db.select(
        f"SELECT dh_id, ctid::text AS ctid, xmin::text AS xmin FROM {visit_index.TABLE}")}


def test_replacing_a_range_writes_only_the_rows_that_differ(record_tables):
    """Delete-then-insert rewrote every row of the tail on every sync: 2,300 row
    writes in two minutes on an idle stage, 3.7 GB of write-ahead log a day."""
    db = record_tables
    db.execute(f"DELETE FROM {visit_index.TABLE}")
    index = VisitIndex(db=db, crm=FakeCrm([]), redis=FakeRedis(),
                       settings=Settings(record_db_host="db.example.com"))
    first = [visit(101, *HERE), visit(102, *NEAR), visit(103, *FAR)]

    assert index._replace_range(100, 200, first) == ([], [101, 102, 103])
    before = _stored(db)

    assert index._replace_range(100, 200, first) == ([], [])
    assert _stored(db) == before, "an unchanged row is not rewritten"

    moved = [visit(101, *HERE), visit(102, *FAR)]
    assert index._replace_range(100, 200, moved) == ([103], [102])
    after = _stored(db)
    assert sorted(after) == [101, 102]
    assert after[101] == before[101]
    assert after[102] != before[102]
    row = db.select_one(f"SELECT latitude, longitude FROM {visit_index.TABLE} WHERE dh_id = 102")
    assert (row["latitude"], row["longitude"]) == FAR


def test_replacing_a_range_leaves_the_rows_outside_it(record_tables):
    db = record_tables
    db.execute(f"DELETE FROM {visit_index.TABLE}")
    index = VisitIndex(db=db, crm=FakeCrm([]), redis=FakeRedis(),
                       settings=Settings(record_db_host="db.example.com"))
    index._replace_range(0, 500, [visit(101, *HERE), visit(250, *NEAR)])
    assert index._replace_range(200, 300, []) == ([250], [])
    assert sorted(_stored(db)) == [101]


def test_heal_rebuilds_a_mirror_that_was_lost(crm):
    redis = FakeRedis()
    index = MemoryIndex(crm, redis=redis)
    index.build()
    redis.points.clear()
    redis.strings.clear()
    assert index.mirror_ready() is False
    index.heal_mirror()
    assert sorted(redis.points) == ["101", "102", "103", "250"]
    assert index.mirror_ready() is True


# --- the door the location search comes through -------------------------------


class ScanningCrm:
    def __init__(self):
        self.scans = 0

    def visits_in_box(self, *args, **kwargs):
        self.scans += 1
        return ["from the CRM scan"]


def test_the_search_uses_the_index_when_it_can(crm, monkeypatch):
    index = MemoryIndex(crm)
    index.build()
    monkeypatch.setattr(visit_index, "get_visit_index", lambda: index)
    scanning = ScanningCrm()
    found = visit_index.visits_in_box(scanning, *box(), limit=0)
    assert [one.dh_id for one in found] == [250, 102, 101]
    assert scanning.scans == 0


def test_the_search_scans_the_crm_when_the_index_cannot_answer(crm, monkeypatch):
    monkeypatch.setattr(visit_index, "get_visit_index", lambda: MemoryIndex(crm))   # never built
    scanning = ScanningCrm()
    assert visit_index.visits_in_box(scanning, *box(), limit=0) == ["from the CRM scan"]
    assert scanning.scans == 1


def test_the_search_scans_the_crm_when_the_index_fails(crm, monkeypatch):
    index = MemoryIndex(crm)
    index.build()

    def broken(*_args, **_kwargs):
        raise RuntimeError("record database unreachable")

    index._box_rows = broken
    monkeypatch.setattr(visit_index, "get_visit_index", lambda: index)
    scanning = ScanningCrm()
    assert visit_index.visits_in_box(scanning, *box(), limit=0) == ["from the CRM scan"]


def test_no_index_configured_means_the_crm_scan(monkeypatch):
    monkeypatch.setattr(visit_index, "get_visit_index", lambda: None)
    scanning = ScanningCrm()
    assert visit_index.visits_in_box(scanning, *box(), limit=5) == ["from the CRM scan"]


def test_the_geo_radius_covers_the_whole_box():
    """The geo set is asked for a circle; it must contain the box's corners."""
    min_lat, max_lat, min_lon, max_lon = box()
    lat, lon, radius = visit_index.circle_around(min_lat, max_lat, min_lon, max_lon)
    for corner_lat in (min_lat, max_lat):
        for corner_lon in (min_lon, max_lon):
            assert haversine_m(lat, lon, corner_lat, corner_lon) <= radius
    assert math.isclose(lat, HERE[0], abs_tol=1e-9) and math.isclose(lon, HERE[1], abs_tol=1e-9)


# --- the visit behind a link ------------------------------------------------------


class LinkIndex(MemoryIndex):
    def _rows_for_links(self, links):
        return sorted((one for one in self.rows.values() if one.source_url in links),
                      key=lambda one: one.dh_id)


def test_the_index_answers_the_visit_behind_a_link(crm):
    index = LinkIndex(crm)
    index.build()
    link = next(iter(index.rows.values())).source_url
    found = index.details_for_urls([link, "s3://not-held.jpg", "", link])
    assert list(found) == [link]
    assert found[link].dealer_id and found[link].latitude is not None


def test_the_crm_is_scanned_only_for_the_links_the_index_does_not_hold(crm, monkeypatch):
    from tests.test_visit_db import _linked_visit_row, db_with_rows

    index = LinkIndex(crm)
    index.build()
    held = next(iter(index.rows.values())).source_url
    monkeypatch.setattr("app.core.visit_index.get_visit_index", lambda: index)
    db, statements, _ = db_with_rows([_linked_visit_row("https://x/other.png", "22.5", "88.3")])

    found = db.details_for_urls([held, "https://x/other.png"])
    assert set(found) == {held, "https://x/other.png"}
    # One CRM query, and it asked only for the link the index did not hold.
    assert len(statements) == 1 and statements[0][1] == ("https://x/other.png",)

    # Everything held: the CRM is not asked at all.
    db2, statements2, _ = db_with_rows([])
    assert set(db2.details_for_urls([held])) == {held}
    assert statements2 == []


def test_an_index_that_cannot_answer_leaves_the_crm_scan_as_it_was(crm, monkeypatch):
    from tests.test_visit_db import _linked_visit_row, db_with_rows

    class Broken(LinkIndex):
        def _rows_for_links(self, links):
            raise RuntimeError("the record database went away")

    monkeypatch.setattr("app.core.visit_index.get_visit_index", lambda: Broken(crm))
    db, statements, _ = db_with_rows([_linked_visit_row("https://x/a.png", "22.5", "88.3")])
    assert set(db.details_for_urls(["https://x/a.png"])) == {"https://x/a.png"}
    assert len(statements) == 1

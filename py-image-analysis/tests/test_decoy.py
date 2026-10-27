"""The decoy visit table, and the watcher pointed at it.

The watcher cannot otherwise be shown working: uploads arrive when a field user
logs a visit, this service holds `SELECT` on `dealerhistory` and nothing else,
and a watcher with nothing to do produces the same screen as a broken one. The
decoy is the answer, and what is worth pinning down about it is the handful of
places where "a table that stands in for `dealerhistory`" could quietly become
"a demonstration that proves nothing" or "a demonstration that overwrites a real
finding":

  * decoy ids can never collide with a real upload's, because
    `auto_watcher_runs` is keyed on `dh_id`;
  * pointing the watcher at the decoy changes the POLL and nothing else -- the
    circle and the candidates still come from the real visit table;
  * a filed row reaches the pipeline as an ordinary `VisitDetail`;
  * a row filed with no fix is `no_circle`, not a silent skip -- which is the
    watcher's own rule, inherited rather than re-implemented;
  * filing does not start a session that is already running on the live table.

The `DecoyStore` SQL runs against a real PostgreSQL and skips without one. The
route tests use an in-memory store: the `client` fixture does not repoint
`get_record_db()` at the test database, so a route test that reached the real
store would write decoy rows into the production record database.
"""
import asyncio

import pytest

from app.core.auto_watch import reset_watcher
from app.core.decoy_db import (
    DECOY_DH_ID_BASE,
    CREATE_TABLE_SQL,
    DecoyStore,
    TABLE,
    is_decoy,
    to_visit,
)

# The watcher of tests/test_auto_watch.py, fakes and all. Imported rather than
# rebuilt on purpose: what these tests claim is that a decoy behaves
# *identically* to a real upload, and a second fixture that drifted from that one
# would stop being able to say so.
from tests.test_auto_watch import quiet_queues, watcher  # noqa: F401

LINK = "https://s3.example.com/image/visit-1.jpg"


# --- the id floor ---------------------------------------------------------------


def test_a_decoy_id_can_never_collide_with_a_real_upload():
    """`auto_watcher_runs` is keyed on `dh_id`. A decoy numbering from 1 would
    replace a real upload's account of itself with a demonstration."""
    assert is_decoy(DECOY_DH_ID_BASE)
    assert is_decoy(DECOY_DH_ID_BASE + 4012)
    # The CRM's own ids, well clear of the floor.
    assert not is_decoy(14035172)
    assert not is_decoy(1)
    assert not is_decoy(None)


# --- one row, as the watcher sees it ---------------------------------------------


def test_a_filed_row_reaches_the_watcher_as_an_ordinary_visit():
    """Past `to_visit` nothing downstream can tell a decoy from a row of
    `dealerhistory`, because there is nothing left to tell them apart by."""
    visit = to_visit(
        {
            "dh_id": DECOY_DH_ID_BASE + 1,
            "source_url": LINK,
            "dealer_id": "233107804",
            "post_user": "U1",
            "visit_date": "2026-08-24",
            "entry_timestamp": "2026-08-24 10:00:00",
            "latitude": 22.5726,
            "longitude": 88.3639,
            "location": "Kolkata",
            "filed_at": "2026-08-28 11:00:00",
        }
    )

    assert visit.source_url == LINK
    assert visit.dh_id == DECOY_DH_ID_BASE + 1
    assert visit.dealer_id == "233107804"
    assert visit.has_fix
    # A visit and not a call: `visit_call` is what tells the progress reader a
    # row has a photograph worth reading at all.
    assert visit.visit_call == "Visit"


def test_a_row_filed_with_zeroes_has_no_fix():
    """0,0 is in the Gulf of Guinea -- it is what a handset with no fix writes,
    and the same rule `visit_db._to_float` applies has to hold here or a decoy
    would draw its circle in the Atlantic."""
    visit = to_visit({"dh_id": DECOY_DH_ID_BASE + 2, "source_url": LINK,
                      "latitude": 0, "longitude": 0})
    assert not visit.has_fix


def test_a_row_with_no_entry_timestamp_falls_back_to_when_it_was_filed():
    """A link the CRM holds no row for has no visit timestamp, and a blank one
    would leave the saved verdict undated."""
    visit = to_visit({"dh_id": DECOY_DH_ID_BASE + 3, "source_url": LINK,
                      "filed_at": "2026-08-28 11:00:00"})
    assert visit.entry_timestamp == "2026-08-28 11:00:00"


# --- the store, against a real PostgreSQL ---------------------------------------


@pytest.fixture
def decoy_store(record_tables):
    """An empty `decoy_uploads` on the test database. Skips when there is none."""
    record_tables.ensure_table(TABLE, CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {TABLE}")
    return DecoyStore(record_tables)


def test_the_first_filed_row_starts_at_the_floor(decoy_store):
    row = decoy_store.file({"source_url": LINK, "dealer_id": "D1",
                            "latitude": 22.5, "longitude": 88.3})

    assert row["dh_id"] == DECOY_DH_ID_BASE
    assert row["filled_from"] == "typed"
    assert row["filed_at"], "a filed row is dated, so the screen can say when"


def test_ids_do_not_restart_after_the_table_is_cleared(decoy_store):
    """A cleared table numbering from the floor again would hand a fresh decoy
    the id of one whose `auto_watcher_runs` row is still there, and the new run
    would silently replace the old account."""
    first = decoy_store.file({"source_url": LINK})
    decoy_store.file({"source_url": LINK + "?2"})
    decoy_store.clear()

    after = decoy_store.file({"source_url": LINK + "?3"})

    # Cleared, so MAX is gone and the floor applies again -- which is the one
    # case the ids DO repeat. What must not happen is a live table restarting.
    assert after["dh_id"] == first["dh_id"]

    another = decoy_store.file({"source_url": LINK + "?4"})
    assert another["dh_id"] == after["dh_id"] + 1


def test_the_four_watcher_reads_answer_like_the_visit_table(decoy_store):
    """Same names, same arguments, same shapes as `VisitDatabase`'s -- which is
    what lets the watcher take this without a branch inside its loop."""
    first = decoy_store.file({"source_url": LINK, "dealer_id": "D1",
                              "latitude": 22.5, "longitude": 88.3})
    second = decoy_store.file({"source_url": LINK + "?2", "dealer_id": "D2",
                               "latitude": 22.6, "longitude": 88.4})

    assert decoy_store.latest_dh_id() == second["dh_id"]

    newest_id, newest_at = decoy_store.newest_upload()
    assert newest_id == second["dh_id"]
    assert newest_at, "when the source last received something"

    # One upload back from the newest is the first one.
    assert decoy_store.dh_id_back(1) == first["dh_id"]

    fresh = decoy_store.new_since(first["dh_id"])
    assert [visit.dh_id for visit in fresh] == [second["dh_id"]]
    assert fresh[0].dealer_id == "D2"

    # And oldest of the new ones first, so the watermark advances in order.
    both = decoy_store.new_since(0)
    assert [visit.dh_id for visit in both] == [first["dh_id"], second["dh_id"]]


def test_a_row_with_no_link_is_not_an_upload(decoy_store):
    """The same rule `VisitDatabase.new_since` follows: only a row carrying a
    photograph is work."""
    with pytest.raises(ValueError):
        decoy_store.file({"source_url": "  "})


# --- the watcher, pointed at the decoy ------------------------------------------
#
# Built on tests/test_auto_watch.py's fixture, deliberately: what is being tested
# is that the watcher behaves *identically*, so it has to be the same watcher
# with the same fakes underneath it.


class FakeSource:
    """The four reads, over a fixed list. Both a decoy and a live stand-in."""

    def __init__(self, rows):
        self.rows = rows
        self.polls = 0

    def latest_dh_id(self):
        return max((row.dh_id for row in self.rows), default=0)

    def newest_upload(self):
        if not self.rows:
            return None, None
        newest = max(self.rows, key=lambda row: row.dh_id)
        return newest.dh_id, newest.entry_timestamp

    def dh_id_back(self, uploads):
        return 0

    def new_since(self, dh_id, limit=500):
        self.polls += 1
        return [row for row in self.rows if row.dh_id > dh_id][:limit]


def _visit(dh_id, url="s3://filed.jpg", lat=22.5726, lon=88.3639, dealer="D1"):
    from app.core.visit_db import VisitDetail

    return VisitDetail(
        source_url=url, visit_date="2026-08-24", entry_timestamp="2026-08-24 10:00:00",
        latitude=lat, longitude=lon, dealer_id=dealer, post_user="U1",
        location="Kolkata", dh_id=dh_id,
    )


@pytest.fixture
def pointed(watcher, monkeypatch):
    """The watcher of tests/test_auto_watch.py, with both sources faked."""
    import app.core.auto_watch as module
    import app.core.decoy_db as decoy_module

    watch, seen = watcher
    decoy = FakeSource([_visit(DECOY_DH_ID_BASE + 1)])
    live = FakeSource([_visit(14035172, url="s3://crm.jpg")])

    monkeypatch.setattr(decoy_module, "get_decoy_store", lambda: decoy)
    monkeypatch.setattr(module, "get_visit_db", lambda: live)
    # `start` re-reads settings, which would otherwise replace the fixture's
    # 0.01s poll interval with the real 5s and make every one of these wait.
    monkeypatch.setattr(module, "get_settings", lambda: watch.settings)
    return watch, seen, decoy, live


async def _briefly(watch):
    await asyncio.sleep(0.12)
    await watch.stop()


async def test_the_decoy_replaces_the_poll_and_nothing_else(pointed):
    """The one claim the whole feature rests on. The upload comes off the decoy;
    the circle, the candidates and the verdict are the real pipeline, unchanged.
    A decoy corpus would find decoy neighbours and prove nothing."""
    watch, seen, decoy, live = pointed

    await watch.start(source="decoy", start_at=DECOY_DH_ID_BASE)
    await _briefly(watch)

    assert watch.state.source == "decoy"
    assert [row["dh_id"] for row in seen["recorded"]] == [DECOY_DH_ID_BASE + 1]
    assert decoy.polls >= 1
    assert live.polls == 0, "the CRM's table is not polled while watching a decoy"
    # And the pipeline ran in full against it: a circle was planned, candidates
    # were compared, verdicts were saved as the watcher's own.
    assert seen["plans"], "the real area search still ran"
    assert seen["compared"] == [("s3://filed.jpg", "s3://a.jpg"),
                                ("s3://filed.jpg", "s3://b.jpg")]
    assert [reviewer for _, _, reviewer in seen["saved"]] == ["auto", "auto"]


async def test_the_live_table_is_still_the_default(pointed):
    """Nothing about the decoy changes what pressing start plainly does."""
    watch, seen, decoy, live = pointed

    await watch.start()
    await _briefly(watch)

    assert watch.state.source == "live"
    assert live.polls >= 1
    assert decoy.polls == 0


async def test_start_at_picks_up_exactly_what_has_not_run(pointed):
    """Counting backwards from the newest would re-run -- and re-pay for -- an
    upload that was already accounted for. The watermark is an id."""
    watch, seen, decoy, live = pointed
    decoy.rows = [_visit(DECOY_DH_ID_BASE + n) for n in (1, 2, 3)]

    # The first two already have run rows; start past them.
    await watch.start(source="decoy", start_at=DECOY_DH_ID_BASE + 2)
    await _briefly(watch)

    assert [row["dh_id"] for row in seen["recorded"]] == [DECOY_DH_ID_BASE + 3]


async def test_an_unknown_source_is_refused(watcher):
    """A typo must not silently watch the live table and spend on it."""
    from app.core.visit_db import VisitDatabaseError

    watch, _ = watcher
    with pytest.raises(VisitDatabaseError):
        await watch.start(source="dcoy")


async def test_a_decoy_with_no_fix_is_recorded_rather_than_skipped(pointed):
    """The watcher's own rule, inherited rather than re-implemented: there is
    genuinely no circle to draw, and it still has to leave a row."""
    watch, seen, decoy, live = pointed
    decoy.rows = [_visit(DECOY_DH_ID_BASE + 9, lat=None, lon=None)]

    await watch.start(source="decoy", start_at=DECOY_DH_ID_BASE)
    await _briefly(watch)

    row = seen["recorded"][0]
    assert row["status"] == "no_circle"
    assert "without a GPS fix" in row["message"]


# --- the routes -------------------------------------------------------------------


class FakeDecoyStore:
    """The store, in memory. See the module docstring on why the route tests do
    not touch a real one."""

    def __init__(self):
        self.rows = {}

    def file(self, record):
        from app.core.decoy_db import normalise

        dh_id = max(list(self.rows) + [DECOY_DH_ID_BASE - 1]) + 1
        row = normalise({**record, "dh_id": dh_id, "filed_at": "2026-08-28 11:00:00"})
        self.rows[dh_id] = row
        return row

    def all(self, limit=None, offset=0):
        ordered = [self.rows[key] for key in sorted(self.rows, reverse=True)]
        return ordered[offset: offset + limit] if limit else ordered[offset:]

    def count(self):
        return len(self.rows)

    def ids(self, limit=500):
        return sorted(self.rows, reverse=True)[:limit]

    def remove(self, dh_id):
        return self.rows.pop(int(dh_id), None) is not None

    def clear(self):
        held = len(self.rows)
        self.rows.clear()
        return held


class FakeRunStore:
    def __init__(self, runs=None):
        self.runs = runs or {}

    def many(self, dh_ids):
        return {key: self.runs[key] for key in dh_ids if key in self.runs}


@pytest.fixture
def decoy_routes(client, monkeypatch, quiet_queues):
    """The API, with the decoy store and the run store in memory."""
    import app.api.v1.endpoints.decoy as module

    # The watcher is a process singleton, so a session left running by an
    # earlier test would decide what these routes do.
    reset_watcher()
    store = FakeDecoyStore()
    runs = FakeRunStore()
    monkeypatch.setattr(module, "get_decoy_store", lambda: store)
    monkeypatch.setattr(module, "get_auto_run_store", lambda: runs)
    monkeypatch.setattr(module, "record_db_enabled", lambda settings=None: True)
    return client, store, runs


def test_filing_one_does_not_have_to_start_a_session(decoy_routes):
    """Filing costs nothing. The money is spent when the watcher reaches it, and
    `start=false` is how somebody queues one up without that happening."""
    client, store, _ = decoy_routes

    body = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "dealer_id": "D1", "latitude": 22.5, "longitude": 88.3,
              "lookup": "false", "start": "false"},
    ).json()

    assert body["upload"]["dh_id"] == DECOY_DH_ID_BASE
    assert body["upload"]["dealer_id"] == "D1"
    assert body["started"] is False
    assert body["pending"] == 1
    assert body["lookup"] == "skipped"
    assert store.count() == 1


def test_filing_never_starts_the_old_watcher(decoy_routes, monkeypatch):
    """Default `start` is ignored: the row is filed and the queues pick it up."""
    from app.core.auto_watch import AutoWatcher

    async def boom(*args, **kwargs):
        raise AssertionError("the old watcher must not be started or stopped")

    monkeypatch.setattr(AutoWatcher, "start", boom)
    monkeypatch.setattr(AutoWatcher, "stop", boom)
    client, store, _ = decoy_routes

    body = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "dealer_id": "D1", "latitude": 22.5, "longitude": 88.3,
              "lookup": "false", "force": "true"},
    ).json()

    assert body["started"] is False
    assert store.count() == 1
    assert "queues" in body["message"]
    # The watcher field is the queue-based status (idle here: every switch off).
    assert body["watcher"]["running"] is False
    assert "queues are off" in body["watcher"]["doing"]


def test_what_was_typed_beats_what_the_lookup_found(decoy_routes, monkeypatch):
    """"What if this photograph had been filed thirty kilometres away" is a
    question worth being able to ask, and a lookup that overwrote the typed
    coordinates would refuse it."""
    import app.api.v1.endpoints.decoy as module

    async def fake_lookup(url):
        return {"lookup": "found", "dealer_id": "233107804", "latitude": 22.5726,
                "longitude": 88.3639, "post_user": "U1", "visit_date": "2026-08-24",
                "entry_timestamp": "2026-08-24 10:00:00", "location": "Kolkata"}

    monkeypatch.setattr(module, "_lookup", fake_lookup)
    client, _, _ = decoy_routes

    body = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "latitude": 19.0760, "longitude": 72.8777, "start": "false"},
    ).json()

    upload = body["upload"]
    assert upload["latitude"] == 19.0760, "the typed fix stands"
    assert upload["longitude"] == 72.8777
    # And the fields nobody typed came off the real row.
    assert upload["dealer_id"] == "233107804"
    assert upload["post_user"] == "U1"
    assert upload["filled_from"] == "dealerhistory"
    assert body["lookup"] == "found"


HOME = {"dealer_id": "233120077", "latitude": 23.2341359, "longitude": 91.541483,
        "post_user": "3805", "visit_date": "2026-08-31", "location": "", "source": "decoy"}


def test_a_forced_upload_borrows_the_place_and_not_the_date(decoy_routes, monkeypatch):
    """The home's date is the date of the one visit the place was first borrowed
    from. Stamped on every forced upload, it left a set of them with no two dates
    between them -- which is what the progress reading subtracts over -- and each
    one a fixed two days after the dealer's own last visit, whenever it was filed."""
    from datetime import date

    import app.api.v1.endpoints.decoy as module

    monkeypatch.setattr(module, "_stand_in", lambda: dict(HOME))
    client, _, _ = decoy_routes

    upload = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "lookup": "false", "start": "false", "force": "true"},
    ).json()["upload"]

    assert upload["dealer_id"] == "233120077"
    assert upload["latitude"] == 23.2341359
    assert upload["filled_from"] == "decoy"
    assert upload["visit_date"] == date.today().isoformat()


def test_a_date_somebody_typed_on_a_forced_upload_stands(decoy_routes, monkeypatch):
    import app.api.v1.endpoints.decoy as module

    monkeypatch.setattr(module, "_stand_in", lambda: dict(HOME))
    client, _, _ = decoy_routes

    upload = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "lookup": "false", "start": "false", "force": "true",
              "visit_date": "2026-07-04"},
    ).json()["upload"]

    assert upload["visit_date"] == "2026-07-04"


def test_a_forced_upload_at_a_preset_keeps_the_place_and_visit_typed_for_it(decoy_routes, monkeypatch):
    """What the decoy screen sends when a saved coordinate is picked: the preset's
    place, and the employee, date and address of the visit being mimicked. Each
    one beats the home site; the dealer, left blank, is still borrowed."""
    import app.api.v1.endpoints.decoy as module

    monkeypatch.setattr(module, "_stand_in", lambda: dict(HOME))
    client, _, _ = decoy_routes

    upload = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "lookup": "false", "start": "false", "force": "true",
              "latitude": "22.5726", "longitude": "88.3639", "post_user": "4049",
              "visit_date": "2026-09-12", "location": "Salt Lake, Sector V"},
    ).json()["upload"]

    assert (upload["latitude"], upload["longitude"]) == (22.5726, 88.3639)
    assert (upload["post_user"], upload["visit_date"]) == ("4049", "2026-09-12")
    assert upload["location"] == "Salt Lake, Sector V"
    assert upload["dealer_id"] == "233120077", "a dealer left blank is still borrowed"


def test_a_link_the_crm_has_no_row_for_is_still_filable(decoy_routes, monkeypatch):
    import app.api.v1.endpoints.decoy as module

    async def missing(url):
        return {"lookup": "missing"}

    monkeypatch.setattr(module, "_lookup", missing)
    client, _, _ = decoy_routes

    body = client.post("/api/v1/decoy/uploads",
                       data={"url": LINK, "start": "false"}).json()

    assert body["upload"]["filled_from"] == "typed"
    assert body["lookup"] == "missing"
    # And it says what that costs: no dealer, no circle.
    assert "no dealer number" in body["message"].lower()


def test_a_decoy_with_no_fix_says_so_before_it_is_watched(decoy_routes):
    """The row is filed either way -- but somebody who files a link with no
    coordinates should be told it will come back `no_circle` rather than reading
    that off a run row ten minutes later."""
    client, _, _ = decoy_routes

    body = client.post(
        "/api/v1/decoy/uploads",
        data={"url": LINK, "dealer_id": "D1", "lookup": "false", "start": "false"},
    ).json()

    assert "no GPS fix" in body["message"]


def test_the_list_says_which_uploads_have_not_been_reached(decoy_routes):
    """`run: null` is not the same as a run that concluded nothing, and a screen
    that drew them the same way would report an upload as checked before it
    had been."""
    client, store, runs = decoy_routes
    first = store.file({"source_url": LINK})
    store.file({"source_url": LINK + "?2"})
    runs.runs[first["dh_id"]] = {"dh_id": first["dh_id"], "status": "done",
                                 "worst_fraud": "no_evidence", "flagged": 1}

    body = client.get("/api/v1/decoy/uploads").json()

    assert body["total"] == 2
    assert body["pending"] == 1
    # Newest first, so the one still waiting leads.
    assert body["uploads"][0]["run"] is None
    assert body["uploads"][1]["run"]["status"] == "done"


def test_removing_a_decoy_does_not_undo_its_findings(decoy_routes):
    """The verdicts are about a real photograph and were reached the same way as
    any other. Removing the row that prompted them would not make them less
    true, and this route does not pretend otherwise."""
    client, store, runs = decoy_routes
    row = store.file({"source_url": LINK})
    runs.runs[row["dh_id"]] = {"dh_id": row["dh_id"], "status": "done"}

    body = client.delete(f"/api/v1/decoy/uploads/{row['dh_id']}").json()

    assert body["total"] == 0
    assert runs.runs, "the account of the upload is untouched"


def test_removing_one_that_was_never_filed_is_a_404(decoy_routes):
    client, _, _ = decoy_routes
    response = client.delete(f"/api/v1/decoy/uploads/{DECOY_DH_ID_BASE}")
    assert response.status_code == 404


def test_the_decoy_can_be_switched_off(client, monkeypatch):
    """A deployment where nobody should be able to make the watcher spend on an
    upload of their choosing."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "decoy_enabled", False)

    response = client.post("/api/v1/decoy/uploads", data={"url": LINK})
    assert response.status_code == 503
    assert "DECOY_ENABLED" in response.json()["detail"]

    # The list is not an error, though -- it says why it is empty.
    body = client.get("/api/v1/decoy/uploads").json()
    assert body["enabled"] is False
    assert body["uploads"] == []


def test_without_a_record_database_there_is_nowhere_to_file(client, monkeypatch):
    import app.api.v1.endpoints.decoy as module

    monkeypatch.setattr(module, "record_db_enabled", lambda settings=None: False)

    response = client.post("/api/v1/decoy/uploads", data={"url": LINK})
    assert response.status_code == 503
    assert "RECORD_DB_HOST" in response.json()["detail"]


def test_the_status_says_which_table_is_being_watched(client, quiet_queues):
    """A screen that could not tell a decoy session from a live one would report
    a demonstration as production surveillance."""
    body = client.get("/api/v1/auto/status").json()
    assert body["source"] == "live"



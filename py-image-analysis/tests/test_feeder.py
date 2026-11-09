"""The feeder: CRM and decoy visits enter the intake queue, and its place is kept."""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.decoy_db import DecoyStore
from app.core.decoy_db import TABLE as DECOY_TABLE
from app.core.feeder import FEED_TABLE, Feeder, FeedStore, visits_of_kind
from app.core.job_store import JobStore
from app.core.visit_db import VisitDetail


def run(coro):
    return asyncio.run(coro)


class FakeCrm:
    """A stand-in CRM: rows in dh_id order, and a dealer-to-account-type map."""

    def __init__(self, rows, allowed=("D1",), office=()):
        self.rows = rows
        self.allowed = set(allowed)
        self.office = set(office)

    def latest_dh_id(self):
        return max((r.dh_id for r in self.rows), default=None)

    def new_since(self, dh_id, limit=500):
        return [r for r in sorted(self.rows, key=lambda r: r.dh_id) if r.dh_id > dh_id][:limit]

    def filed_between(self, low, high, limit=500):
        return [r for r in sorted(self.rows, key=lambda r: r.dh_id)
                if low < r.dh_id <= high and r.source_url][:limit]

    def dealers_of_kind(self, dealer_ids, account_type_id):
        return {d for d in dealer_ids if d in self.allowed}

    def office_visits(self, rows):
        return {r.dh_id for r in rows if r.dh_id in self.office}


def visit(dh_id, dealer="D1", url=None):
    return VisitDetail(
        source_url=f"http://x/{dh_id}.jpg" if url is None else url,
        dh_id=dh_id, dealer_id=dealer, post_user="u", location="Pune",
        latitude=18.5, longitude=73.8, visit_date="2026-10-15",
    )


@pytest.fixture
def stores(record_tables):
    for table in (FEED_TABLE, DECOY_TABLE):
        try:
            record_tables.execute(f"DELETE FROM {table}")
        except Exception:  # noqa: BLE001 -- table not created yet
            pass
    decoys = DecoyStore(db=record_tables)
    decoys.db  # create the table
    record_tables.execute(f"DELETE FROM {DECOY_TABLE}")
    return SimpleNamespace(
        feed=FeedStore(db=record_tables), jobs=JobStore(db=record_tables), decoys=decoys)


HOLDS = SimpleNamespace(holds=lambda: True)


def settings(batch=10, kind=10, lookback=500, skip_office=True):
    return SimpleNamespace(auto_watcher_batch=batch, auto_watcher_poll_interval_s=5.0,
                           auto_watcher_account_type_id=0, account_type_id=kind,
                           auto_watcher_lookback=lookback,
                           pipeline_skip_office_visits=skip_office)


def feeder(stores, crm=None, batch=10, lookback=500, skip_office=True):
    sources = {"decoy": lambda: stores.decoys}
    if crm is not None:
        sources["crm"] = lambda: crm
    return Feeder(store=stores.feed, jobs=stores.jobs,
                  settings=settings(batch, lookback=lookback, skip_office=skip_office),
                  sources=sources, lease=HOLDS)


def file(stores, dh_id, **extra):
    stores.decoys.file({"dh_id": dh_id, "source_url": f"http://x/{dh_id}.jpg",
                        "dealer_id": "D9", **extra})


def pending(stores):
    return [j["dh_id"] for j in stores.jobs.db.select(
        "SELECT dh_id FROM pipeline_jobs WHERE step = 'intake' ORDER BY job_id")]


def test_the_first_poll_starts_from_now(stores):
    file(stores, 900000001)
    f = feeder(stores)
    assert run(f.poll_once("decoy")) == 0
    assert stores.feed.position("decoy") == 900000001
    assert pending(stores) == []
    file(stores, 900000002)
    assert run(f.poll_once("decoy")) == 1
    assert pending(stores) == [900000002]


def test_the_first_decoy_filed_into_an_empty_table_is_fed(stores):
    """With nothing in the table the first poll keeps position 0, so the first
    decoy filed afterwards is new, not "now"."""
    f = feeder(stores)
    assert run(f.poll_once("decoy")) == 0
    assert stores.feed.position("decoy") == 0
    file(stores, 900000001)
    assert run(f.poll_once("decoy")) == 1
    assert pending(stores) == [900000001]


def test_a_restart_resumes_where_it_stopped(stores):
    file(stores, 900000001)
    run(feeder(stores).poll_once("decoy"))
    file(stores, 900000002)
    file(stores, 900000003)
    # A new feeder, as after a restart: the position is in the table.
    assert run(feeder(stores).poll_once("decoy")) == 2
    assert pending(stores) == [900000002, 900000003]
    assert stores.feed.position("decoy") == 900000003
    assert run(feeder(stores).poll_once("decoy")) == 0


def test_visits_of_another_account_type_advance_without_a_job(stores):
    crm = FakeCrm([visit(1)], allowed=("D1",))
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(2, dealer="OTHER"), visit(3, dealer="D1"), visit(4, url="")]
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [3]
    assert stores.feed.position("crm") == 4
    job = stores.jobs.pending_for("intake", "dh:3")
    assert job["meta"]["source"] == "crm" and job["meta"]["location"] == "Pune"
    assert job["dealer_id"] == "D1" and job["source_url"] == "http://x/3.jpg"


def test_a_failed_add_does_not_move_the_position(stores):
    file(stores, 900000001)
    f = feeder(stores)
    run(f.poll_once("decoy"))
    file(stores, 900000002)
    file(stores, 900000003)
    real = stores.jobs.add

    def flaky(step, **kw):
        if kw["dh_id"] == 900000003:
            raise RuntimeError("database down")
        return real(step, **kw)

    stores.jobs.add = flaky
    with pytest.raises(RuntimeError):
        run(f.poll_once("decoy"))
    assert pending(stores) == [900000002]
    assert stores.feed.position("decoy") == 900000002
    stores.jobs.add = real
    assert run(f.poll_once("decoy")) == 1
    assert pending(stores) == [900000002, 900000003]


def test_a_full_batch_is_followed_at_once(stores):
    file(stores, 900000000)
    f = feeder(stores, batch=2)
    run(f.poll_once("decoy"))
    for n in (1, 2, 3):
        file(stores, 900000000 + n)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    f._sleep = fake_sleep
    stores.feed.set_switch(True)
    # First pass: a full batch (2 of 2) -> no sleep, poll again; second pass: 1 of 2 -> sleep.
    with pytest.raises(asyncio.CancelledError):
        run(f._poll_source("decoy"))
    assert pending(stores) == [900000001, 900000002, 900000003]
    assert sleeps == [5.0]


def test_the_switch_is_off_until_started_and_says_who(stores):
    assert stores.feed.switch() == {"enabled": False, "changed_by": "", "changed_at": None}
    on = stores.feed.set_switch(True, " ops ")
    assert on["enabled"] is True and on["changed_by"] == "ops" and on["changed_at"]
    assert stores.feed.switch() == on
    assert stores.feed.set_switch(False)["enabled"] is False


def test_a_stopped_feeder_never_reads_its_source(stores):
    reads = []

    class Watched:
        def latest_dh_id(self):
            reads.append("latest")
            return 5

        def new_since(self, dh_id, limit=500):
            reads.append("new_since")
            return []

    f = Feeder(store=stores.feed, jobs=stores.jobs, settings=settings(),
               sources={"crm": lambda: Watched()}, lease=HOLDS)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    f._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        run(f._poll_source("crm"))
    assert reads == [] and sleeps == [5.0, 5.0]
    assert stores.feed.position("crm") is None

    # Started: the next pass reads it.
    stores.feed.set_switch(True)
    sleeps.clear()
    with pytest.raises(asyncio.CancelledError):
        run(f._poll_source("crm"))
    assert reads[0] == "latest" and stores.feed.position("crm") == 5


def test_skip_to_now_moves_every_source_forward_and_never_back(stores):
    crm = FakeCrm([visit(1), visit(2)])
    f = feeder(stores, crm)
    stores.feed.advance("crm", 1)
    # The decoy table is empty: its place is left as it is.
    assert f.skip_to_now() == {"decoy": None, "crm": 2}
    assert stores.feed.position("crm") == 2
    stores.feed.advance("crm", 50)
    assert f.skip_to_now()["crm"] == 50
    file(stores, 900000001)
    assert f.skip_to_now()["decoy"] == 900000001
    assert pending(stores) == []


def test_visits_of_kind_keeps_everything_when_the_lookup_fails():
    class Broken:
        def dealers_of_kind(self, *a):
            raise RuntimeError("down")

    keep, dropped = visits_of_kind(Broken(), [visit(1), visit(2)], 10)
    assert keep == {1, 2} and dropped == 0


# --- a photo that lands after its visit row -----------------------------------
#
# history_version_v7_1 files the visit with no photo; createFollowUp_v4 puts the
# photo on the same row a moment later. By then the read may have moved past it.


def late_crm(**kw):
    """The feeder has started from visit 100; 101 is filed without its photo, 102 with."""
    crm = FakeCrm([visit(100)], **kw)
    return crm


def test_a_photo_filed_after_its_visit_is_fed_on_a_later_poll(stores):
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, url=""), visit(102)]
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [102]
    crm.rows[1] = visit(101)
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [102, 101]
    assert stores.feed.position("crm") == 102
    job = stores.jobs.pending_for("intake", "dh:101")
    assert job["source_url"] == "http://x/101.jpg" and job["meta"]["source"] == "crm"


def test_the_look_back_queues_a_visit_once(stores):
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, url=""), visit(102)]
    run(f.poll_once("crm"))
    crm.rows[1] = visit(101)
    run(f.poll_once("crm"))
    # Finished jobs still count as queued: the visit is not fed a second time.
    stores.jobs.db.execute("UPDATE pipeline_jobs SET state = 'done'")
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [102, 101]


def test_the_look_back_never_reaches_behind_the_first_poll(stores):
    crm = FakeCrm([visit(n) for n in range(50, 100)])
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows.append(visit(100))
    assert run(f.poll_once("crm")) == 1
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [100]


def test_start_from_now_moves_the_look_back_floor(stores):
    crm = FakeCrm([visit(n) for n in range(1, 11)])
    f = feeder(stores, crm)
    stores.feed.advance("crm", 10)
    run(f.poll_once("crm"))
    crm.rows += [visit(n) for n in range(11, 21)]
    f.skip_to_now()
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == []


def test_the_look_back_applies_the_account_filter(stores):
    crm = late_crm(allowed=("D1",))
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, dealer="OTHER", url=""), visit(102)]
    run(f.poll_once("crm"))
    crm.rows[1] = visit(101, dealer="OTHER")
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [102]


def test_look_back_zero_turns_it_off(stores):
    crm = late_crm()
    f = feeder(stores, crm, lookback=0)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, url=""), visit(102)]
    run(f.poll_once("crm"))
    crm.rows[1] = visit(101)
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [102]


def test_clearing_the_intake_queue_is_not_undone_by_the_look_back(stores):
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101), visit(102)]
    run(f.poll_once("crm"))
    stores.jobs.empty_step("intake")
    stores.feed.pin_floors()  # what Clear does
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == []


def test_a_restart_keeps_the_look_back_floor(stores):
    crm = late_crm()
    run(feeder(stores, crm).poll_once("crm"))
    crm.rows += [visit(101, url=""), visit(102)]
    run(feeder(stores, crm).poll_once("crm"))
    crm.rows[1] = visit(101)
    # A third process: the photo of 101 landed after 102 was fed, and is still fed.
    assert run(feeder(stores, crm).poll_once("crm")) == 1
    assert pending(stores) == [102, 101]


def test_a_failed_account_lookup_skips_the_look_back(stores):
    """The forward read keeps everything when the lookup fails; the look-back,
    which re-reads hundreds of rows a poll, waits for the next poll instead."""
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, dealer="OTHER", url=""), visit(102)]
    run(f.poll_once("crm"))
    crm.rows[1] = visit(101, dealer="OTHER")

    def broken(*args):
        raise RuntimeError("dealer_master down")

    crm.dealers_of_kind = broken
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [102]


def test_a_visit_filed_again_with_a_new_photo_is_queued_again(stores):
    """The CRM keeps one row per account a day: a second filing updates it and
    `createFollowUp_v4` puts the new photo on the same `dh_id`."""
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows.append(visit(101))
    run(f.poll_once("crm"))
    stores.jobs.db.execute("UPDATE pipeline_jobs SET state = 'done'")
    crm.rows[1] = visit(101, url="http://x/101-again.jpg")
    assert run(f.poll_once("crm")) == 1
    assert stores.jobs.pending_for("intake", "dh:101")["source_url"] == "http://x/101-again.jpg"
    assert run(f.poll_once("crm")) == 0


def test_a_visit_the_app_already_had_checked_is_not_queued_again(stores):
    """The app's call checks a visit before the feeder reaches it."""
    crm = late_crm()
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101), visit(102)]
    stores.jobs.add("intake", subject="dh:101", dh_id=101, source_url="http://x/101.jpg")
    stores.jobs.db.execute("UPDATE pipeline_jobs SET state = 'done'")
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [101, 102]
    assert stores.feed.position("crm") == 102


def test_advance_never_moves_the_position_back(stores):
    stores.feed.advance("crm", 110)
    stores.feed.advance("crm", 105)
    assert stores.feed.position("crm") == 110


def test_a_standby_process_does_not_feed(stores):
    """During a deploy overlap the process without the lease reads nothing and
    leaves the place where it is."""
    reads = []

    class Watched:
        def latest_dh_id(self):
            reads.append("latest")
            return 5

        def new_since(self, dh_id, limit=500):
            reads.append("new_since")
            return [visit(9)]

    stores.feed.set_switch(True)
    stores.feed.advance("crm", 5)
    f = Feeder(store=stores.feed, jobs=stores.jobs, settings=settings(),
               sources={"crm": lambda: Watched()}, lease=SimpleNamespace(holds=lambda: False))
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    f._sleep = fake_sleep
    with pytest.raises(asyncio.CancelledError):
        run(f._poll_source("crm"))
    assert reads == [] and sleeps == [5.0]
    assert pending(stores) == [] and stores.feed.position("crm") == 5
    assert f.status()["crm"]["standby"] is True
    holder = Feeder(store=stores.feed, jobs=stores.jobs, settings=settings(),
                    sources={"crm": lambda: Watched()}, lease=HOLDS)
    holder._lease_holds()
    assert holder.status()["crm"]["standby"] is False


def test_standby_is_unknown_before_the_lease_is_asked(stores):
    """Not yet asked is not the same as holding the lease."""
    f = Feeder(store=stores.feed, jobs=stores.jobs, settings=settings(),
               sources={"crm": lambda: object()}, lease=HOLDS)
    assert f.status()["crm"]["standby"] is None
    assert f._lease_holds() is True
    assert f.status()["crm"]["standby"] is False


# --- office visits are left out of the pipeline ------------------------------------


def test_an_office_visit_advances_without_a_job(stores):
    crm = FakeCrm([visit(1)], office={2})
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(2), visit(3)]
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [3]
    assert stores.feed.position("crm") == 3


def test_office_visits_are_fed_when_the_switch_is_off(stores):
    crm = FakeCrm([visit(1)], office={2})
    f = feeder(stores, crm, skip_office=False)
    run(f.poll_once("crm"))
    crm.rows += [visit(2)]
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [2]


def test_a_failed_office_lookup_keeps_the_visit(stores):
    crm = FakeCrm([visit(1)], office={2})
    f = feeder(stores, crm)
    run(f.poll_once("crm"))

    def broken(rows):
        raise RuntimeError("geotag table unreachable")

    crm.office_visits = broken
    crm.rows += [visit(2)]
    assert run(f.poll_once("crm")) == 1
    assert pending(stores) == [2]


def test_the_look_back_leaves_out_office_visits(stores):
    crm = late_crm(office={101})
    f = feeder(stores, crm)
    run(f.poll_once("crm"))
    crm.rows += [visit(101, url=""), visit(102)]
    run(f.poll_once("crm"))
    crm.rows[1] = visit(101)
    assert run(f.poll_once("crm")) == 0
    assert pending(stores) == [102]

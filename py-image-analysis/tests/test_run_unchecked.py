"""scripts/run_unchecked.py: a capped run of intake jobs over unchecked IHB visits."""
import hashlib
import importlib.util
from pathlib import Path

import pytest

from app.core.job_store import JobStore
from app.core.visit_db import VisitDetail

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_unchecked.py"
_spec = importlib.util.spec_from_file_location("run_unchecked", _SCRIPT)
ru = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ru)

RUN = "oct-2026-haiku"


# --- the pure helpers --------------------------------------------------------


def test_unchecked_rules():
    link = "http://x/1.jpg"
    # An image_intake row for the link: it has been through intake.
    assert ru.is_unchecked(link, {link}, {link: "corpus"}) is False
    assert ru.is_unchecked(link, {link}, {}) is False
    # The backfill's vector-only photograph: not checked.
    assert ru.is_unchecked(link, set(), {link: "corpus"}) is True
    # No image at all, whether the link is absent from the map or maps to None.
    assert ru.is_unchecked(link, set(), {}) is True
    assert ru.is_unchecked(link, set(), {link: None}) is True
    # Any state past the backfill is a photograph the pipeline has dealt with.
    for state in ("staged", "held", "in_review", "closed", "cleared", "rejected_local"):
        assert ru.is_unchecked(link, set(), {link: state}) is False, state
    # Another link's intake row or state says nothing about this one.
    assert ru.is_unchecked(link, {"http://x/2.jpg"}, {"http://x/2.jpg": "staged"}) is True
    # A visit with no link has nothing to check.
    assert ru.is_unchecked("", set(), {}) is False


def test_fence():
    assert ru.fence_action(100, 3000, 0, 200) == "top_up"
    assert ru.fence_action(100, 3000, 150, 200) == "wait"
    assert ru.fence_action(2950, 3000, 10, 200) == "stop"
    # The threshold is the budget less 50, inclusive, and it beats a low queue.
    assert ru.fence_action(2949.99, 3000, 0, 200) == "top_up"
    assert ru.fence_action(2950, 3000, 0, 200) == "stop"
    assert ru.fence_action(3400, 3000, 500, 200) == "stop"
    # Topped up as the queue drains: at or under half a batch, not above it.
    assert ru.fence_action(0, 3000, 100, 200) == "top_up"
    assert ru.fence_action(0, 3000, 101, 200) == "wait"


def test_inr_rate_is_the_workers():
    from app.core.queue_worker import INR_PER_USD

    assert ru.INR_PER_USD == INR_PER_USD == 88.0


# --- the record database -----------------------------------------------------


@pytest.fixture
def db(record_tables):
    for table in ("pipeline_jobs", "image_intake", "image_urls", "image_pipeline"):
        record_tables.execute(f"DELETE FROM {table}")
    return record_tables


def _job(db, run, step, state, cost=0.0, subject=None, meta=None):
    store = JobStore(db=db)
    subject = subject or f"dh:{abs(hash((run, step, state, cost))) % 10**8}"
    tagged = dict(meta or {})
    if run:
        tagged["run"] = run
    job = store.add(step, subject=subject, dh_id=1, source_url="http://x/j.jpg", meta=tagged)
    db.execute("UPDATE pipeline_jobs SET state = %s, cost_usd = %s WHERE job_id = %s",
               (state, cost, job["job_id"]))
    return job["job_id"]


def test_run_spend_counts_only_the_runs_tagged_jobs(db):
    _job(db, RUN, "intake", "done", 0.01, subject="dh:1")
    _job(db, RUN, "verdict", "done", 0.02, subject="dh:1")
    _job(db, RUN, "stage", "failed", 0.03, subject="dh:1")
    _job(db, "another-run", "intake", "done", 5.0, subject="dh:2")
    _job(db, None, "intake", "done", 7.0, subject="dh:3")
    spent = ru.run_spend_inr(db, RUN)
    assert spent == pytest.approx(0.06 * 88.0)
    assert ru.run_spend_inr(db, "never-ran") == 0.0


def test_withdraw_deletes_only_the_runs_waiting_intake_jobs(db):
    _job(db, RUN, "intake", "waiting", subject="dh:10")
    _job(db, RUN, "intake", "waiting", subject="dh:11")
    kept = {
        _job(db, RUN, "intake", "running", subject="dh:12"),
        _job(db, RUN, "intake", "done", subject="dh:13"),
        _job(db, RUN, "verdict", "waiting", subject="dh:14"),
        _job(db, RUN, "stage", "waiting", subject="dh:17"),
        _job(db, "another-run", "intake", "waiting", subject="dh:15"),
        _job(db, None, "intake", "waiting", subject="dh:16"),
    }
    assert ru.run_waiting_intake(db, RUN) == 2
    assert ru.withdraw_waiting_intake(db, RUN) == 2
    assert {r["job_id"] for r in db.select("SELECT job_id FROM pipeline_jobs")} == kept
    assert ru.run_waiting_intake(db, RUN) == 0
    assert ru.withdraw_waiting_intake(db, RUN) == 0


# --- the walk and the loop, with a stand-in CRM ------------------------------


class FakeCrm:
    """Rows in dh_id order; `allowed` are the IHB accounts; `office` the office visits."""

    table = "dealerhistory"
    date_column = "date"

    def __init__(self, rows, allowed=("D1",), office=()):
        self.rows = rows
        self.allowed = set(allowed)
        self.office = set(office)
        self.reads = 0

    def new_since(self, dh_id, limit=500):
        self.reads += 1
        return [r for r in sorted(self.rows, key=lambda r: r.dh_id) if r.dh_id > dh_id][:limit]

    def dealers_of_kind(self, dealer_ids, account_type_id):
        return {d for d in dealer_ids if d in self.allowed}

    def office_visits(self, rows):
        return {r.dh_id for r in rows if r.dh_id in self.office}

    def _select(self, sql, params):
        assert sql.lstrip().upper().startswith("SELECT MIN(")
        wanted = str(params[0])
        found = [r.dh_id for r in self.rows if (r.visit_date or "")[:10] >= wanted]
        return [(min(found) if found else None,)]


def visit(dh_id, dealer="D1", date="2026-10-15", url=None):
    return VisitDetail(
        source_url=f"http://x/{dh_id}.jpg" if url is None else url,
        dh_id=dh_id, dealer_id=dealer, post_user="u7", location="Pune",
        latitude=18.5, longitude=73.8, visit_date=date)


def _mark_checked(db, link, *, intake=False, state=None):
    image_id = "img-" + hashlib.sha1(link.encode()).hexdigest()[:10]
    if intake:
        db.execute("INSERT INTO image_intake (intake_id, source_url) VALUES (%s, %s)",
                   (hashlib.sha256(link.encode()).hexdigest(), link))
    if state is not None:
        from app.core.url_record import url_key

        db.execute("INSERT INTO image_urls (url_sha256, source_url, image_id) VALUES (%s, %s, %s)",
                   (url_key(link), link, image_id))
        db.execute("INSERT INTO image_pipeline (image_id, state, source_url) VALUES (%s, %s, %s)",
                   (image_id, state, link))


class Harness:
    """Runs the loop with no real clock: each `sleep` is the queues finishing every
    waiting job (what the stage server's workers do), at `cost` dollars an intake."""

    def __init__(self, db, crm, *, batch=200, budget=3000.0, skip_office=True,
                 dry_run=False, cost=0.0, position=0, since="2026-10-01"):
        self.db, self.crm, self.cost = db, crm, cost
        self.jobs = JobStore(db=db)
        self.said, self.sleeps = [], 0
        self.waiting_seen = []
        self.kwargs = dict(
            run_id=RUN, since=since, kind=10, skip_office=skip_office, budget_inr=budget,
            batch=batch, position=position, dry_run=dry_run, poll_s=60.0, page=3)

    def sleep(self, _seconds):
        self.sleeps += 1
        assert self.sleeps < 50, "the loop did not end"
        self.waiting_seen.append(ru.run_waiting_intake(self.db, RUN))
        self.db.execute(
            "UPDATE pipeline_jobs SET state = 'done', cost_usd = %s WHERE state = 'waiting'",
            (self.cost,))

    def go(self):
        return ru.run_loop(self.crm, self.db, self.jobs, sleep=self.sleep,
                           say=self.said.append, **self.kwargs)


def _subjects(db):
    return [r["subject"] for r in db.select("SELECT subject FROM pipeline_jobs ORDER BY job_id")]


def test_first_dh_id_since(db):
    crm = FakeCrm([visit(5, date="2026-09-30"), visit(6, date="2026-10-01"),
                   visit(7, date="2026-10-02")])
    assert ru.first_dh_id_since(crm, "2026-10-01") == 6
    assert ru.first_dh_id_since(crm, "2026-12-01") is None


def test_queues_only_the_unchecked_ihb_visits_oldest_first_in_the_feeders_shape(db):
    rows = [
        visit(1, date="2026-09-29"),                       # before --since
        visit(2),                                          # unchecked: queued
        visit(3, dealer="D9"),                             # not an IHB
        visit(4),                                          # office visit
        visit(5),                                          # has an intake row
        visit(6),                                          # staged
        visit(7),                                          # corpus: queued
        visit(8, url=""),                                  # no link
        visit(9),                                          # pending job already
        visit(10, date="2026-10-20"),                      # unchecked: queued
        visit(11, url="http://x/2.jpg"),                   # same file as visit 2
    ]
    crm = FakeCrm(rows, office={4})
    _mark_checked(db, "http://x/5.jpg", intake=True)
    _mark_checked(db, "http://x/6.jpg", state="staged")
    _mark_checked(db, "http://x/7.jpg", state="corpus")
    JobStore(db=db).add("intake", subject="dh:9", dh_id=9, source_url="http://x/9.jpg")
    pending_id = db.scalar("SELECT job_id FROM pipeline_jobs WHERE subject = 'dh:9'")

    harness = Harness(db, crm)
    summary = harness.go()

    assert _subjects(db) == ["dh:9", "dh:2", "dh:7", "dh:10"]
    jobs = {j["subject"]: j for j in map(
        lambda r: JobStore(db=db).get(r["job_id"]), db.select("SELECT job_id FROM pipeline_jobs"))}
    for subject in ("dh:2", "dh:7", "dh:10"):
        job = jobs[subject]
        assert job["step"] == "intake" and job["state"] == "done"
        assert job["meta"]["run"] == RUN and job["meta"]["source"] == "run"
        assert job["meta"]["visit_date"] and job["meta"]["location"] == "Pune"
        assert job["dealer_id"] == "D1" and job["post_user"] == "u7"
        assert job["dh_id"] == int(subject[3:]) and job["source_url"] == f"http://x/{subject[3:]}.jpg"
    # The visit that already had a pending job keeps it, untagged and unchanged.
    assert jobs["dh:9"]["job_id"] == pending_id and "run" not in jobs["dh:9"]["meta"]
    assert summary["queued"] == 3 and summary["reason"] == "done"


def test_the_queue_is_topped_up_in_batches_and_never_runs_ahead(db):
    crm = FakeCrm([visit(n) for n in range(1, 8)])
    harness = Harness(db, crm, batch=2)
    summary = harness.go()
    assert _subjects(db) == [f"dh:{n}" for n in range(1, 8)]
    assert summary["queued"] == 7 and summary["reason"] == "done"
    # Never more than a batch waiting at the moment the queues drain.
    assert max(harness.waiting_seen) <= 2


def test_a_resumed_run_skips_what_an_earlier_session_queued(db):
    crm = FakeCrm([visit(n) for n in range(1, 4)])
    JobStore(db=db).add("intake", subject="dh:2", dh_id=2, source_url="http://x/2.jpg",
                        meta={"run": RUN, "source": "run"})
    summary = Harness(db, crm).go()
    assert _subjects(db) == ["dh:2", "dh:1", "dh:3"]
    assert summary["queued"] == 2


def test_a_failed_read_is_tried_again_and_loses_no_visit(db, monkeypatch):
    crm = FakeCrm([visit(n) for n in range(1, 8)])
    real, calls = ru.checked_lookups, []

    def flaky(database, links):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("the record database blinked")
        return real(database, links)

    monkeypatch.setattr(ru, "checked_lookups", flaky)
    harness = Harness(db, crm)
    summary = harness.go()
    assert _subjects(db) == [f"dh:{n}" for n in range(1, 8)]
    assert summary["queued"] == 7 and summary["inspected"] == 7
    assert any("blinked" in line for line in harness.said)


def test_the_loop_gives_up_after_five_failures_in_a_row(db, monkeypatch):
    crm = FakeCrm([visit(1)])

    def broken(database, links):
        raise RuntimeError("down")

    monkeypatch.setattr(ru, "checked_lookups", broken)
    with pytest.raises(RuntimeError, match="down"):
        Harness(db, crm).go()
    assert _subjects(db) == []


def test_the_fence_withdraws_only_the_runs_waiting_intake_and_stops(db):
    # Spent so far: 2,950 rupees, on jobs tagged with the run.
    _job(db, RUN, "verdict", "done", 2950.0 / 88.0, subject="dh:100")
    mine = _job(db, RUN, "intake", "waiting", subject="dh:101")
    verdict = _job(db, RUN, "verdict", "waiting", subject="dh:102")
    running = _job(db, RUN, "intake", "running", subject="dh:103")
    other = _job(db, "another-run", "intake", "waiting", subject="dh:104")
    feeder = _job(db, None, "intake", "waiting", subject="dh:105")
    crm = FakeCrm([visit(n) for n in range(1, 6)])
    harness = Harness(db, crm)
    summary = harness.go()
    left = {r["job_id"] for r in db.select("SELECT job_id FROM pipeline_jobs")}
    assert mine not in left
    assert {verdict, running, other, feeder} <= left
    # Stopped before it queued anything of its own.
    assert not any(s in _subjects(db) for s in ("dh:1", "dh:2", "dh:3"))
    assert summary["reason"] == "stop" and summary["withdrawn"] == 1
    assert summary["spent_inr"] == pytest.approx(2950.0)
    assert any("2,950.00" in line for line in harness.said)
    assert harness.sleeps == 0


def test_the_loop_stops_when_the_spend_reaches_the_fence_mid_run(db):
    crm = FakeCrm([visit(n) for n in range(1, 40)])
    # Each finished intake costs Rs 100: the fence at Rs 250 falls after three.
    harness = Harness(db, crm, batch=2, budget=300.0, cost=100.0 / 88.0)
    summary = harness.go()
    assert summary["reason"] == "stop"
    assert summary["spent_inr"] >= 250.0
    assert ru.run_waiting_intake(db, RUN) == 0
    # It never queued past what it was allowed to.
    assert summary["queued"] <= 6


def test_dry_run_counts_and_writes_nothing(db):
    rows = [visit(1, date="2026-09-29"), visit(2), visit(3, dealer="D9"), visit(4),
            visit(5), visit(6), visit(7)]
    crm = FakeCrm(rows, office={4})
    _mark_checked(db, "http://x/5.jpg", intake=True)
    _mark_checked(db, "http://x/6.jpg", state="staged")
    before = db.scalar("SELECT COUNT(*) FROM pipeline_jobs")
    harness = Harness(db, crm, dry_run=True)
    summary = harness.go()
    assert db.scalar("SELECT COUNT(*) FROM pipeline_jobs") == before == 0
    assert summary["reason"] == "dry_run"
    assert summary["unchecked"] == 2          # dh 2 and 7
    assert summary["inspected"] == 7
    assert summary["queued"] == 0
    assert harness.sleeps == 0

"""scripts/run_unchecked.py: a capped run of intake jobs over unchecked IHB visits."""
import hashlib
import importlib.util
import json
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


def test_fence_counts_the_reserve_as_committed_money():
    # committed = spent + reserve, against the same budget - 50 line.
    assert ru.fence_action(2900, 3000, 0, 200, 49.99) == "top_up"
    assert ru.fence_action(2900, 3000, 0, 200, 50) == "stop"
    assert ru.fence_action(2900, 3000, 150, 200, 50) == "stop"
    # A backlog the spend cannot see yet: stop, where the spend alone would wait.
    assert ru.fence_action(2900, 3000, 150, 200) == "wait"
    assert ru.fence_action(2900, 3000, 150, 200, reserve_inr=0.59 * 150) == "stop"
    # The reserve never lifts a stop, and a zero reserve is the brief's fence.
    assert ru.fence_action(3400, 3000, 500, 200, 0.0) == "stop"
    assert ru.fence_action(100, 3000, 0, 200, 0.0) == "top_up"
    assert ru.fence_action(100, 3000, 150, 200, 0.0) == "wait"


def test_the_reserve_per_job():
    # From the 2026-11-18 Haiku projection: 0.14 + 0.59 for an intake, 0.59 a verdict.
    assert (ru.RESERVE_INTAKE_INR, ru.RESERVE_VERDICT_INR, ru.RESERVE_STAGE_INR) == (
        0.73, 0.59, 0.0)
    assert ru.run_reserve_inr({}) == 0.0
    assert ru.run_reserve_inr({"intake": 2, "verdict": 3, "stage": 5}) == pytest.approx(
        2 * 0.73 + 3 * 0.59)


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


def test_run_outstanding_counts_the_runs_waiting_and_running_jobs_of_every_step(db):
    _job(db, RUN, "intake", "waiting", subject="dh:20")
    _job(db, RUN, "intake", "waiting", subject="dh:21")
    _job(db, RUN, "intake", "running", subject="dh:22")
    _job(db, RUN, "verdict", "waiting", subject="dh:23")
    _job(db, RUN, "verdict", "running", subject="dh:24")
    _job(db, RUN, "stage", "waiting", subject="dh:25")
    _job(db, RUN, "intake", "done", subject="dh:26")
    _job(db, RUN, "verdict", "failed", subject="dh:27")
    _job(db, "another-run", "verdict", "waiting", subject="dh:28")
    _job(db, None, "intake", "waiting", subject="dh:29")
    queries = []
    real_select = db.select

    def counting(sql, params=()):
        queries.append(sql)
        return real_select(sql, params)

    db.select = counting
    try:
        outstanding = ru.run_outstanding(db, RUN)
    finally:
        del db.select
    assert outstanding == {"intake": 3, "verdict": 2, "stage": 1}
    assert len(queries) == 1
    assert ru.run_reserve_inr(outstanding) == pytest.approx(3 * 0.73 + 2 * 0.59)
    assert ru.run_outstanding(db, "never-ran") == {}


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


class DownCrm(FakeCrm):
    """A CRM that cannot be read."""

    def new_since(self, dh_id, limit=500):
        self.reads += 1
        raise ConnectionError("the CRM is down")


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
                 dry_run=False, cost=0.0, position=0, since="2026-10-01", per_poll=None):
        self.db, self.crm, self.cost, self.per_poll = db, crm, cost, per_poll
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
        self.tick()

    def tick(self):
        """What the queues get done in a minute: every waiting job, or only the
        oldest `per_poll` of them (0 is a stuck queue)."""
        limit = "" if self.per_poll is None else f" ORDER BY job_id LIMIT {int(self.per_poll)}"
        self.db.execute(
            "UPDATE pipeline_jobs SET state = 'done', cost_usd = %s WHERE job_id IN "
            f"(SELECT job_id FROM pipeline_jobs WHERE state = 'waiting'{limit})",
            (self.cost,))

    def go(self):
        return ru.run_loop(self.crm, self.db, self.jobs, sleep=self.sleep,
                           say=self.said.append, **self.kwargs)


class Backlogged(Harness):
    """The queues as the stage server runs them, with a verdict step that lags: a
    minute finishes every waiting intake job (at `cost`) and queues its verdict job,
    as the intake worker does, and finishes the verdict jobs only from poll
    `verdicts_from` on (never, when None), at `verdict_cost` each."""

    def __init__(self, *args, verdicts_from=None, verdict_cost=0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.verdicts_from, self.verdict_cost = verdicts_from, verdict_cost
        self.intakes_seen = []

    def tick(self):
        self.intakes_seen.append(
            self.db.scalar("SELECT COUNT(*) FROM pipeline_jobs WHERE step = 'intake'"))
        waiting = self.db.select(
            "SELECT job_id, subject, dh_id, source_url, meta FROM pipeline_jobs "
            "WHERE step = 'intake' AND state = 'waiting' ORDER BY job_id")
        for row in waiting:
            self.db.execute(
                "UPDATE pipeline_jobs SET state = 'done', cost_usd = %s WHERE job_id = %s",
                (self.cost, row["job_id"]))
            self.jobs.add("verdict", subject=row["subject"], dh_id=row["dh_id"],
                          source_url=row["source_url"], meta=json.loads(row["meta"]))
        if self.verdicts_from is not None and self.sleeps >= self.verdicts_from:
            self.db.execute(
                "UPDATE pipeline_jobs SET state = 'done', cost_usd = %s "
                "WHERE step = 'verdict' AND state = 'waiting'", (self.verdict_cost,))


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


COMMAND = ("python scripts/run_unchecked.py --since 2026-10-01 --run oct-2026-haiku "
           "--budget-inr 3000 --batch 200")


def _stuck_run(db):
    """A run mid-flight with a stuck queue: two waiting intake jobs of the run, a
    waiting verdict of the run, and a waiting intake each of another run and the
    feeder. Returns (the run's intake ids, everything that has to stay)."""
    mine = {_job(db, RUN, "intake", "waiting", subject="dh:300"),
            _job(db, RUN, "intake", "waiting", subject="dh:301")}
    kept = {
        _job(db, RUN, "verdict", "waiting", subject="dh:302"),
        _job(db, "another-run", "intake", "waiting", subject="dh:303"),
        _job(db, None, "intake", "waiting", subject="dh:304"),
    }
    return mine, kept


def _job_ids(db):
    return {r["job_id"] for r in db.select("SELECT job_id FROM pipeline_jobs")}


def test_the_loop_gives_up_after_five_unreadable_spends_and_withdraws(db, monkeypatch):
    mine, kept = _stuck_run(db)

    def broken(database, run_id):
        raise RuntimeError("down")

    monkeypatch.setattr(ru, "run_spend_inr", broken)
    harness = Harness(db, FakeCrm([visit(1)]), per_poll=0)
    with pytest.raises(RuntimeError, match="down"):
        harness.go()
    # Five tries, a sleep between each pair of them.
    assert harness.sleeps == 4
    # Withdrawn: the run's waiting intake, nothing else.
    assert _job_ids(db) == kept
    said = "\n".join(harness.said)
    assert "Giving up after 5 failed reads" in said
    assert "Withdrew 2 waiting intake job(s)" in said
    # The last thing printed is the exact command that puts the fence back.
    assert harness.said[-1] == f"To put the fence back, run: {COMMAND}"
    assert _subjects(db) == ["dh:302", "dh:303", "dh:304"]


def test_giving_up_still_prints_the_command_when_the_withdrawal_fails_too(db, monkeypatch):
    mine, kept = _stuck_run(db)

    def broken(database, run_id):
        raise RuntimeError("down")

    def cannot_delete(database, run_id):
        raise RuntimeError("still down")

    monkeypatch.setattr(ru, "run_spend_inr", broken)
    monkeypatch.setattr(ru, "withdraw_waiting_intake", cannot_delete)
    harness = Harness(db, FakeCrm([visit(1)]), per_poll=0)
    with pytest.raises(RuntimeError, match="down"):
        harness.go()
    assert _job_ids(db) == mine | kept
    said = "\n".join(harness.said)
    assert "Could NOT withdraw" in said and "still down" in said
    assert harness.said[-1] == f"To put the fence back, run: {COMMAND}"


def test_ctrl_c_withdraws_the_runs_waiting_intake_and_prints_the_command(db):
    mine, kept = _stuck_run(db)
    harness = Harness(db, FakeCrm([visit(n) for n in range(1, 4)]), per_poll=0)

    def interrupt(_seconds):
        raise KeyboardInterrupt

    harness.sleep = interrupt
    with pytest.raises(KeyboardInterrupt):
        harness.go()
    # The first poll topped up three of its own; those and the two it found go.
    assert _job_ids(db) == kept
    assert ru.run_waiting_intake(db, RUN) == 0
    said = "\n".join(harness.said)
    assert "Interrupted" in said and "Withdrew 5 waiting intake job(s)" in said
    assert harness.said[-1] == f"To put the fence back, run: {COMMAND}"


def test_a_crm_failure_never_ends_the_fence_loop(db):
    # Ten verdicts the queues are still working through, one finishing a minute at
    # Rs 30. The CRM is down for every poll: the top-up is skipped each time, and
    # the loop still reaches the fence (the line at Rs 250, after nine finish).
    for n in range(10):
        _job(db, RUN, "verdict", "waiting", subject=f"dh:{400 + n}")
    crm = DownCrm([visit(1)])
    harness = Harness(db, crm, batch=40, budget=300.0, cost=30.0 / 88.0, per_poll=1)
    summary = harness.go()
    assert summary["reason"] == "stop"
    assert summary["spent_inr"] == pytest.approx(270.0)
    # Nine polls failed to read the CRM, past the five that used to end the loop.
    assert crm.reads == 9 and harness.sleeps == 9
    assert sum("top-up skipped this minute" in line for line in harness.said) == 9
    assert _subjects(db) == [f"dh:{400 + n}" for n in range(10)]


def test_a_crm_failure_does_not_count_toward_giving_up_but_a_spend_failure_does(db, monkeypatch):
    # CRM down for seven polls in a row, then the spend unreadable for five: only
    # the five end the loop.
    _job(db, RUN, "verdict", "waiting", subject="dh:500")
    real = ru.run_spend_inr
    polls = []

    def spend(database, run_id):
        polls.append(1)
        if len(polls) > 7:
            raise RuntimeError("the record database is gone")
        return real(database, run_id)

    monkeypatch.setattr(ru, "run_spend_inr", spend)
    crm = DownCrm([visit(1)])
    harness = Harness(db, crm, per_poll=0)
    with pytest.raises(RuntimeError, match="record database is gone"):
        harness.go()
    assert len(polls) == 12 and crm.reads == 7
    assert harness.said[-1] == f"To put the fence back, run: {COMMAND}"


def test_a_verdict_backlog_stops_the_top_up(db):
    # Every intake finishes into a waiting verdict, and the verdicts sit for two
    # minutes. Counting only waiting intake jobs, the loop would see an empty queue
    # and add a batch a minute; counting the verdicts it waits.
    crm = FakeCrm([visit(n) for n in range(1, 13)])
    harness = Backlogged(db, crm, batch=4, verdicts_from=3)
    summary = harness.go()
    # Polls 2 and 3 find four verdicts outstanding (more than half a batch): no
    # intake is added; the verdicts finish; only then does it add the next four.
    assert harness.intakes_seen[:4] == [4, 4, 4, 8]
    assert summary["reason"] == "done" and summary["queued"] == 12
    assert any("outstanding 4 (0 intake, 4 verdict, 0 stage); wait: +0" in line
               for line in harness.said)


def test_the_fence_stops_on_the_reserve_of_a_verdict_backlog_before_the_spend_gets_there(db):
    # Budget Rs 60, so the line is Rs 10. Twenty intake jobs finish at no cost and
    # leave twenty verdicts waiting: nothing spent, but 20 x Rs 0.59 = Rs 11.80 is
    # committed, which is past the line.
    crm = FakeCrm([visit(n) for n in range(1, 60)])
    harness = Backlogged(db, crm, batch=20, budget=60.0)
    summary = harness.go()
    assert summary["reason"] == "stop"
    assert summary["spent_inr"] == 0.0
    assert summary["reserve_inr"] == pytest.approx(20 * 0.59)
    assert summary["queued"] == 20 and harness.sleeps == 1
    assert summary["withdrawn"] == 0 and summary["open_jobs"] == 20
    assert any("Rs 11.80" in line and "Rs 10.00" in line for line in harness.said)


def test_the_fence_counts_what_a_running_intake_may_still_cost(db):
    # Spent Rs 2,900 and the line is Rs 2,950: nothing waiting, so the loop would
    # carry on. With 70 intake jobs outstanding (70 x Rs 0.73 = Rs 51.10) it stops.
    _job(db, RUN, "verdict", "done", 2900.0 / 88.0, subject="dh:600")
    for n in range(70):
        _job(db, RUN, "intake", "running" if n % 2 else "waiting", subject=f"dh:{700 + n}")
    harness = Harness(db, FakeCrm([visit(1)]), per_poll=0)
    summary = harness.go()
    assert summary["reason"] == "stop" and harness.sleeps == 0
    assert summary["withdrawn"] == 35 and summary["queued"] == 0
    assert summary["reserve_inr"] == pytest.approx(70 * 0.73)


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
    # Held for the run's own outstanding jobs only: two intake and a verdict.
    assert summary["reserve_inr"] == pytest.approx(2 * 0.73 + 0.59)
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


def test_until_queues_nothing_dated_after_it_and_stops_reading_past_it(db):
    rows = [
        visit(1, date="2026-10-14"),
        visit(2, date="2026-10-20"),
        visit(3, date="2026-10-21"),   # after --until
        visit(4, date="2026-10-20"),   # filed late, still in range
        visit(5, date="2026-10-22"),
        visit(6, date="2026-10-23"),
    ] + [visit(n, date="2026-10-23") for n in range(7, 13)]
    crm = FakeCrm(rows)
    harness = Harness(db, crm, since="2026-10-14")
    harness.kwargs["until"] = "2026-10-20"
    summary = harness.go()

    assert _subjects(db) == ["dh:1", "dh:2", "dh:4"]
    assert summary["queued"] == 3 and summary["reason"] == "done"
    # Pages of 3: [1-3], [4-6], then [7-9] is wholly past the 20th, so the walk
    # ends there instead of reading the rest of the table.
    assert crm.reads == 3
    assert summary["after_until"] == 1 + 2 + 3   # dh 3; 5, 6; 7, 8, 9


def test_the_rerun_command_carries_until():
    command = ru.rerun_command(run_id="r", since="2026-10-14", until="2026-10-20",
                               budget_inr=4000.0, batch=200)
    assert "--since 2026-10-14 --until 2026-10-20" in command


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

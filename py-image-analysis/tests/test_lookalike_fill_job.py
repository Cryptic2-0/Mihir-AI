"""The Pipeline page's "Find look-alikes" button: `fill_lookalikes.py --new` run by
the API in the background, one at a time, with a status the page polls."""
from datetime import datetime

import pytest

from app.core import lookalikes


class _Db:
    def __init__(self, run=None, waiting=0):
        self.run, self.waiting = run, waiting
        self.asked = []

    def select(self, sql, params=()):
        if lookalikes.RUNS in sql:
            return [self.run] if self.run else []
        raise AssertionError(sql)

    def scalar(self, sql, params=(), default=None):
        self.asked.append(params)
        return self.waiting


@pytest.fixture(autouse=True)
def fresh_job():
    lookalikes.reset_job()
    yield
    lookalikes.reset_job()


def test_a_run_reads_only_what_was_embedded_since_the_last_one(monkeypatch):
    mark = datetime(2026, 11, 7, 10, 20, 45)
    db = _Db(run={"scanned_to": mark, "finished_at": mark})
    calls = []

    def fake_fill(handle, **kwargs):
        calls.append(kwargs)
        kwargs["on_batch"](lookalikes.FillResult(photos=500, pairs=40))
        return lookalikes.FillResult(photos=900, pairs=71)

    monkeypatch.setattr(lookalikes, "fill", fake_fill)
    started = lookalikes.start_new_fill(lambda: db, namespace="ns", dimension=1536, by="soumya",
                                        spawn=lambda work: work())
    assert started is True
    assert calls[0]["since"] == mark and calls[0]["namespace"] == "ns"
    job = lookalikes.job_status(db, namespace="ns", dimension=1536)
    assert job["running"] is False and job["photos"] == 900 and job["pairs"] == 71
    assert job["by"] == "soumya" and job["error"] == "" and job["finished_at"]


def test_only_one_runs_at_a_time(monkeypatch):
    held = []
    started = lookalikes.start_new_fill(lambda: _Db(), namespace="", dimension=1536,
                                        spawn=lambda work: held.append(work))
    again = lookalikes.start_new_fill(lambda: _Db(), namespace="", dimension=1536,
                                      spawn=lambda work: held.append(work))
    assert started is True and again is False and len(held) == 1
    assert lookalikes.job_status(_Db(), namespace="", dimension=1536)["running"] is True


def test_a_failed_run_says_why_and_frees_the_button(monkeypatch):
    def broken(handle, **kwargs):
        raise RuntimeError("pgvector is not installed")

    monkeypatch.setattr(lookalikes, "fill", broken)
    lookalikes.start_new_fill(lambda: _Db(), namespace="", dimension=1536, spawn=lambda work: work())
    job = lookalikes.job_status(_Db(), namespace="", dimension=1536)
    assert job["running"] is False and "pgvector" in job["error"]
    assert lookalikes.start_new_fill(lambda: _Db(), namespace="", dimension=1536,
                                     spawn=lambda work: None) is True


def test_the_status_counts_the_photos_still_waiting():
    mark = datetime(2026, 11, 7, 10, 20, 45)
    db = _Db(run={"scanned_to": mark, "finished_at": mark, "photos": 123031, "pairs": 87035},
             waiting=22527)
    job = lookalikes.job_status(db, namespace="ns", dimension=1536)
    assert job["waiting"] == 22527 and job["last_run"]["scanned_to"] == mark
    assert db.asked[-1] == ("ns", 1536, mark)


def test_the_routes_start_one_run_and_report_it(client, monkeypatch):
    import app.api.v1.endpoints.lookalikes as module

    db = _Db(run={"scanned_to": datetime(2026, 11, 7), "finished_at": datetime(2026, 11, 7)}, waiting=5)
    monkeypatch.setattr(module, "record_db_enabled", lambda: True)
    monkeypatch.setattr(module, "get_record_db", lambda: db)
    held = []
    real = lookalikes.start_new_fill
    monkeypatch.setattr(lookalikes, "start_new_fill",
                        lambda get_db, **kw: real(get_db, spawn=held.append, **kw))

    status = client.get("/api/v1/lookalikes/fill").json()
    assert status["running"] is False and status["waiting"] == 5

    started = client.post("/api/v1/lookalikes/fill?by=soumya")
    assert started.status_code == 202 and started.json()["running"] is True
    assert started.json()["by"] == "soumya" and len(held) == 1
    assert client.post("/api/v1/lookalikes/fill").status_code == 409


def test_the_button_runs_gently_for_a_small_database(monkeypatch):
    """The stage record database has 1 GB of memory and a 962 MB vector index, so a
    run takes small batches with a rest between them rather than the script's 500."""
    calls = []
    monkeypatch.setattr(lookalikes, "fill", lambda handle, **kw: calls.append(kw) or lookalikes.FillResult())
    lookalikes.start_new_fill(lambda: _Db(), namespace="", dimension=1536, spawn=lambda work: work())
    assert calls[0]["batch"] == lookalikes.GENTLE_BATCH == 100
    assert calls[0]["pause_s"] == lookalikes.GENTLE_PAUSE_S == 2.0


def test_the_fraud_checks_own_matches_are_remembered_at_95_percent(monkeypatch):
    written = []
    monkeypatch.setattr(lookalikes, "_upsert", lambda db, pairs: written.append(pairs) or len(pairs))
    hits = [("img-up", 1.0, {}), ("img-b", 0.97, {}), ("img-a", 0.951, {}), ("img-c", 0.93, {})]
    assert lookalikes.remember(object(), "img-up", hits) == 2
    assert written == [{("img-b", "img-up"): 0.97, ("img-a", "img-up"): 0.951}]
    assert lookalikes.remember(object(), "img-up", [("img-c", 0.5, {})]) == 0
    assert len(written) == 1

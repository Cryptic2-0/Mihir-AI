"""The console's dealer run: every visit of one dealer since the date floor, queued.

Runs on the test schema (`record_tables`): the visit index, the job queue and the
saved verdicts are real tables.
"""
import pytest

from app.core import dealer_run, visit_index
from app.core.job_store import TABLE as JOB_TABLE
from app.core.job_store import JobStore

DEALER = "233100001"
OTHER = "233100002"


@pytest.fixture
def visits(record_tables):
    """Dealer DEALER: four visits. One already ran (a finished job), one is waiting
    in the queue, two have never run. Dealer OTHER: one visit, never run."""
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    rows = [
        (900001, DEALER, "2026-04-02"), (900002, DEALER, "2026-05-10"),
        (900003, DEALER, "2026-06-01"), (900004, DEALER, "2026-07-15"),
        (900005, OTHER, "2026-05-05"),
    ]
    record_tables.execute_many(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, visit_date, latitude, longitude, "
        "dealer_id, post_user) VALUES (%s, %s, %s, 22.5, 88.3, %s, 'U1')",
        [(dh, f"https://example.invalid/{dh}.png", day, dealer) for dh, dealer, day in rows])
    jobs = JobStore(record_tables)
    jobs.db  # noqa: B018 -- the table, in the test schema
    record_tables.execute(f"DELETE FROM {JOB_TABLE}")
    ran = jobs.add("intake", subject="dh:900001", dh_id=900001,
                   source_url="https://example.invalid/900001.png", dealer_id=DEALER)
    jobs.claim("intake")
    jobs.finish(ran["job_id"], cost_usd=0.0037)
    jobs.add("intake", subject="dh:900003", dh_id=900003,
             source_url="https://example.invalid/900003.png", dealer_id=DEALER)
    yield record_tables
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute(f"DELETE FROM {JOB_TABLE}")


def test_the_overview_counts_one_dealers_visits_and_what_is_left_to_run(visits):
    found = dealer_run.overview(DEALER, db=visits)

    assert found["visits"] == 4
    assert (found["checked"], found["pending"], found["to_queue"]) == (1, 1, 2)
    assert (found["first_date"], found["last_date"]) == ("2026-04-02", "2026-07-15")
    assert found["estimate"]["door_inr"] == pytest.approx(2 * dealer_run.INTAKE_INR)
    assert found["spent_inr"] == pytest.approx(0.0037 * dealer_run.INR_PER_USD, abs=0.01)
    assert [row["dh_id"] for row in found["rows"]] == [900004, 900003, 900002, 900001]  # newest first
    assert [row["status"] for row in found["rows"]] == ["not run", "waiting", "not run", "done"]


def test_queueing_adds_the_visits_never_run_oldest_first_in_the_feeders_shape(visits):
    answer = dealer_run.queue(DEALER, db=visits)

    assert answer["queued"] == 2
    added = visits.select(f"SELECT subject, dh_id, dealer_id, post_user, meta FROM {JOB_TABLE} "
                          "WHERE job_id = ANY(%s) ORDER BY job_id", (answer["job_ids"],))
    assert [row["subject"] for row in added] == ["dh:900002", "dh:900004"]
    assert all(row["dealer_id"] == DEALER and row["post_user"] == "U1" for row in added)
    meta = added[0]["meta"]
    meta = meta if isinstance(meta, dict) else __import__("json").loads(meta)
    assert meta["source"] == dealer_run.SOURCE and meta["visit_date"] == "2026-05-10"
    assert {"latitude", "longitude", "location"} <= set(meta)
    assert answer["overview"]["to_queue"] == 0


def test_queueing_twice_adds_nothing_the_second_time(visits):
    dealer_run.queue(DEALER, db=visits)
    assert dealer_run.queue(DEALER, db=visits)["queued"] == 0


def test_including_checked_visits_reruns_them_but_never_doubles_a_waiting_one(visits):
    answer = dealer_run.queue(DEALER, include_checked=True, db=visits)

    subjects = {row["subject"] for row in visits.select(
        f"SELECT subject FROM {JOB_TABLE} WHERE job_id = ANY(%s)", (answer["job_ids"],))}
    assert subjects == {"dh:900001", "dh:900002", "dh:900004"}
    waiting = visits.scalar(f"SELECT count(*) FROM {JOB_TABLE} WHERE subject = 'dh:900003'", (), 0)
    assert waiting == 1


def test_a_dealer_with_no_visits_is_an_empty_answer_not_an_error(visits):
    assert dealer_run.overview("999", db=visits)["visits"] == 0
    assert dealer_run.queue("999", db=visits)["queued"] == 0


def test_the_api_previews_and_queues_a_dealer(visits, client):
    preview = client.get(f"/api/v1/queues/dealers/{DEALER}")
    assert preview.status_code == 200 and preview.json()["to_queue"] == 2

    queued = client.post(f"/api/v1/queues/dealers/{DEALER}")
    assert queued.status_code == 200 and queued.json()["queued"] == 2
    assert client.get(f"/api/v1/queues/dealers/{DEALER}").json()["pending"] == 3


def test_an_employees_run_covers_every_visit_they_filed(visits):
    """U1 filed all five visits, across both dealers."""
    found = dealer_run.overview("U1", kind="user", db=visits)

    assert (found["kind"], found["visits"]) == ("user", 5)
    assert (found["checked"], found["pending"], found["to_queue"]) == (1, 1, 3)
    assert dealer_run.overview(DEALER, db=visits)["kind"] == "dealer"
    assert dealer_run.queue("U1", kind="user", db=visits)["queued"] == 3


def test_the_api_previews_and_queues_an_employee(visits, client):
    preview = client.get("/api/v1/queues/users/U1")
    assert preview.status_code == 200 and preview.json()["to_queue"] == 3
    assert client.post("/api/v1/queues/users/U1").json()["queued"] == 3


# --- a date window: every IHB visit filed between two dates ---------------------------


def test_a_date_window_covers_every_visit_between_the_two_dates(visits):
    found = dealer_run.overview("2026-05-01..2026-06-30", kind="dates", db=visits)
    # 900002 and 900003 (DEALER) and 900005 (OTHER); April and July are outside.
    assert found["visits"] == 3
    assert (found["checked"], found["pending"], found["to_queue"]) == (0, 1, 2)
    assert (found["first_date"], found["last_date"]) == ("2026-05-05", "2026-06-01")


def test_queueing_a_date_window_adds_only_its_visits_never_run(visits, monkeypatch):
    body = dealer_run.queue("2026-05-01..2026-06-30", kind="dates", db=visits)
    assert body["queued"] == 2
    queued = {row["subject"] for row in visits.select(
        f"SELECT subject FROM {JOB_TABLE} WHERE job_id = ANY(%s)", (body["job_ids"],))}
    assert queued == {"dh:900002", "dh:900005"}
    assert dealer_run.queue("2026-05-01..2026-06-30", kind="dates", db=visits)["queued"] == 0


def test_one_press_on_a_date_window_queues_at_most_the_cap(visits, monkeypatch):
    monkeypatch.setattr(dealer_run, "MAX_VISITS", 1)
    assert dealer_run.queue("2026-04-01..2026-12-31", kind="dates", db=visits)["queued"] == 1
    # The next press carries on with the next visit never run.
    assert dealer_run.queue("2026-04-01..2026-12-31", kind="dates", db=visits)["queued"] == 1


@pytest.mark.parametrize("window", ["2026-06-30..2026-05-01", "2026-5-1..2026-06-30", "banana", ""])
def test_a_bad_date_window_is_refused(window, visits):
    with pytest.raises(ValueError):
        dealer_run.overview(window, kind="dates", db=visits)


def test_the_api_previews_and_queues_a_date_window(visits, client):
    preview = client.get("/api/v1/queues/dates", params={"date_from": "2026-05-01", "date_to": "2026-06-30"})
    assert preview.status_code == 200, preview.text
    assert preview.json()["to_queue"] == 2
    queued = client.post("/api/v1/queues/dates", params={"date_from": "2026-05-01", "date_to": "2026-06-30"})
    assert queued.status_code == 200 and queued.json()["queued"] == 2
    bad = client.get("/api/v1/queues/dates", params={"date_from": "2026-06-30", "date_to": "2026-05-01"})
    assert bad.status_code == 400

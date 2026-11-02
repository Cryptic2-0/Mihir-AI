"""`GET /api/v1/intake/visit/{dh_id}/previous`: what the reupload screen pre-fills from."""
from datetime import datetime
from types import SimpleNamespace

from app.core.visit_db import VisitDetail
from tests.test_my_photos_api import mine_client  # noqa: F401 -- fixture, used by name
from tests.test_visit_check import check
from tests.test_intake_challenge import challenges, wired  # noqa: F401


def now_stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def crm(monkeypatch, visits):
    import app.api.v1.endpoints.intake as module
    import app.core.visit_db as visit_db

    monkeypatch.setattr(visit_db, "get_visit_db",
                        lambda: SimpleNamespace(filed_between=lambda low, high, limit: visits))
    monkeypatch.setattr(module, "names_for", lambda rows: {"D-1": "Test Dealer"})


def visit(dh_id=7, link="https://crm/old.jpg"):
    return VisitDetail(source_url=link, visit_date="2026-11-02", dealer_id="D-1",
                       post_user="ravi.k", location="Plot 4, Salt Lake", latitude=22.58,
                       longitude=88.41, dh_id=dh_id, remarks="No Of Running Sites(N): 3")


def test_previous_returns_visit_details_and_reasons(mine_client, monkeypatch):
    client, jobs, intakes, tables = mine_client
    key = check(intakes, tables, intake_id="5" * 64, image_id="img-1", dh_id=7, checked_at=now_stamp())
    tables.execute("UPDATE image_intake SET reasons = %s, source_url = %s WHERE intake_id = %s",
                   ("blurred", "https://crm/old.jpg", key))
    crm(monkeypatch, [visit()])
    body = client.get("/api/v1/intake/visit/7/previous").json()
    assert body["dh_id"] == 7 and body["attempt"] == 1
    assert body["dealer_id"] == "D-1" and body["dealer_name"] == "Test Dealer"
    assert body["visit_date"] == "2026-11-02" and body["location"] == "Plot 4, Salt Lake"
    assert body["latitude"] == 22.58 and body["remarks"] == "No Of Running Sites(N): 3"
    assert body["photo_url"] == "https://crm/old.jpg"
    assert [r["rule"] for r in body["reasons"]] == ["blurred"]
    assert body["reupload"]["allowed"] is True


def test_previous_for_unknown_visit_is_404(mine_client, monkeypatch):
    crm(monkeypatch, [])
    assert mine_client[0].get("/api/v1/intake/visit/999/previous").status_code == 404


def test_previous_with_no_earlier_attempt_has_no_photo_or_reasons(mine_client, monkeypatch):
    client, jobs, intakes, tables = mine_client
    crm(monkeypatch, [visit()])
    body = client.get("/api/v1/intake/visit/7/previous").json()
    assert body["photo_url"] is None and body["reasons"] == [] and body["attempt"] == 1
    assert body["reupload"]["allowed"] is False


def test_previous_without_the_record_db_is_503(mine_client, monkeypatch):
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "record_db_enabled", lambda *a, **k: False)
    assert mine_client[0].get("/api/v1/intake/visit/7/previous").status_code == 503


def test_previous_carries_the_same_reupload_block_as_mine(mine_client, monkeypatch):
    client, jobs, intakes, tables = mine_client
    key = check(intakes, tables, intake_id="4" * 64, image_id="img-2", dh_id=8, checked_at=now_stamp())
    tables.execute("UPDATE image_intake SET source_url = %s WHERE intake_id = %s",
                   ("https://crm/first.jpg", key))
    jobs.add("intake", subject="dh:8", dh_id=8, post_user="ravi.k", source_url="https://crm/second.jpg")
    crm(monkeypatch, [visit(8, "https://crm/second.jpg")])
    mine = client.get("/api/v1/intake/mine", params={"post_user": "ravi.k"}).json()["items"][0]
    previous = client.get("/api/v1/intake/visit/8/previous").json()
    assert previous["reupload"] == mine["reupload"] and previous["reupload"]["used"] == 1


def test_previous_for_a_reused_refusal_reads_the_other_visits_check(mine_client, monkeypatch):
    client, jobs, intakes, tables = mine_client
    key = check(intakes, tables, intake_id="3" * 64, image_id="img-X", dh_id=400, checked_at=now_stamp())
    tables.execute("UPDATE image_intake SET reasons = %s, source_url = %s WHERE intake_id = %s",
                   ("selfie", "https://crm/x.jpg", key))
    job = jobs.add("intake", subject="dh:500", dh_id=500, post_user="ravi.k", source_url="https://crm/y.jpg")
    jobs.db.execute("UPDATE pipeline_jobs SET state = 'done', image_id = 'img-X', outcome = 'held', "
                    "finished_at = %s WHERE job_id = %s", (now_stamp(), job["job_id"]))
    crm(monkeypatch, [visit(500, "https://crm/y.jpg")])
    body = client.get("/api/v1/intake/visit/500/previous").json()
    assert [r["rule"] for r in body["reasons"]] == ["selfie"] and body["photo_url"]
    assert body["reupload"]["allowed"] is True


def test_previous_counts_a_refile_the_feeder_has_not_queued(mine_client, monkeypatch):
    client, jobs, intakes, tables = mine_client
    key = check(intakes, tables, intake_id="2" * 64, image_id="img-3", dh_id=9, checked_at=now_stamp())
    tables.execute("UPDATE image_intake SET source_url = %s WHERE intake_id = %s", ("https://crm/old.jpg", key))
    crm(monkeypatch, [visit(9, "https://crm/refiled.jpg")])
    body = client.get("/api/v1/intake/visit/9/previous").json()
    assert body["reupload"]["used"] == 1 and body["reupload"]["is_reupload"] is True
    assert body["reupload"]["allowed"] is False

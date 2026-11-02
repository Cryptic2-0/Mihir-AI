"""`GET /api/v1/intake/mine`: what the Retail CRM app's Photo checks screen lists."""
from datetime import datetime, timedelta

import pytest

from app.core.intake_photo import IntakePhotoStore
from app.core.job_store import JobStore
from tests.test_visit_check import check  # noqa: F401
from tests.test_intake_challenge import (  # noqa: F401 -- fixtures, used by name
    _seed_check,
    challenges,
    wired,
)

ITEM_FIELDS = {"dh_id", "state", "ahead", "submitted_at", "photo_url", "reasons",
               "intake_id", "challenged", "reupload"}


@pytest.fixture
def mine_client(wired, record_tables, monkeypatch):
    import app.api.v1.endpoints.intake as module

    jobs = JobStore(record_tables)
    monkeypatch.setattr(module, "get_job_store", lambda: jobs)
    monkeypatch.setattr(module, "get_intake_photo_store", lambda: IntakePhotoStore(record_tables))
    client, intake_records = wired
    return client, jobs, intake_records, record_tables


def test_mine_returns_only_the_fields_the_app_needs(mine_client):
    client, jobs, intakes, tables = mine_client
    check(intakes, tables, intake_id="a" * 64, image_id="img-1", dh_id=1,
          checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    jobs.add("intake", subject="dh:2", dh_id=2, post_user="ravi.k", source_url="https://crm/2.jpg")

    response = client.get("/api/v1/intake/mine", params={"post_user": "ravi.k"})

    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["dh_id"]: item["state"] for item in items} == {1: "refused", 2: "checking"}
    for item in items:
        assert set(item) == ITEM_FIELDS


def test_mine_marks_a_challenged_refusal(mine_client):
    client, jobs, intakes, tables = mine_client
    key = check(intakes, tables, intake_id="b" * 64, image_id="img-2", dh_id=3,
                checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    client.post(f"/api/v1/intake/{key}/challenge", data={"reason": "It is a site", "challenger": "ravi.k"})
    (item,) = client.get("/api/v1/intake/mine", params={"post_user": "ravi.k"}).json()["items"]
    assert item["challenged"] is True and item["intake_id"] == key


def test_mine_without_a_user_is_400(mine_client):
    client = mine_client[0]
    assert client.get("/api/v1/intake/mine", params={"post_user": "  "}).status_code == 400


def test_mine_without_the_record_db_is_503(mine_client, monkeypatch):
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "record_db_enabled", lambda *a, **k: False)
    assert mine_client[0].get("/api/v1/intake/mine", params={"post_user": "ravi.k"}).status_code == 503


def test_mine_for_an_unknown_user_is_an_empty_list(mine_client):
    body = mine_client[0].get("/api/v1/intake/mine", params={"post_user": "nobody"}).json()
    assert body["items"] == []


def test_mine_default_window_is_seven_days(mine_client):
    client, jobs, intakes, tables = mine_client
    fmt = "%Y-%m-%d %H:%M:%S"
    check(intakes, tables, intake_id="c" * 64, image_id="img-old", dh_id=4,
          checked_at=(datetime.now() - timedelta(days=8)).strftime(fmt))
    check(intakes, tables, intake_id="d" * 64, image_id="img-new", dh_id=5,
          checked_at=(datetime.now() - timedelta(days=6)).strftime(fmt))
    items = client.get("/api/v1/intake/mine", params={"post_user": "ravi.k"}).json()["items"]
    assert [item["dh_id"] for item in items] == [5]

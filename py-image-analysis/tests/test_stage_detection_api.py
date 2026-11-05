"""Tests for the stage detection endpoints under /api/v1/progress/."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.floor_stage_source import RunReport
from app.core.project_floors import ProjectFloors
from app.main import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


@pytest.fixture
def eligible_readings(record_tables, monkeypatch):
    """Real persisted readings with a real authoritative verdict gate."""
    from app.core.floor_stage_record import FloorReadingStore
    from app.core.submission_verdict import SubmissionVerdictStore
    from app.core.review_record import ReviewStore

    store = FloorReadingStore(record_tables)
    store.clear()
    ReviewStore(record_tables).db
    record_tables.execute("DELETE FROM image_reviews")
    monkeypatch.setattr("app.core.record_db.get_record_db", lambda: record_tables)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.get_floor_reading_store", lambda: store)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.stage_db_enabled", lambda: True)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.reconcile_stage_readings", lambda: {})

    def seed(rows):
        for row in rows:
            store.put(row)
            SubmissionVerdictStore(record_tables).put({
                "image_id": row["image_id"], "subject": row.get("subject", ""),
                "state": "cleared", "dealer_id": row.get("dealer_id", ""),
                "source_url": row.get("source_url", ""),
            })
        return store
    return seed


def test_post_run_floor_readings(client, monkeypatch):
    mock_report = RunReport(
        candidates=5,
        read=5,
        written=4,
        dropped={"not_construction": 1},
        readings=[
            {
                "image_id": "img-001",
                "source_url": "https://example.com/1.jpg",
                "comparison_id": "comp-1",
                "dealer_id": "D1",
                "visit_date": "2026-08-20",
                "project_id": 100,
                "floors_estimated": 4,
                "floor_estimate_raw": 7,
                "floor_estimate_alt": 4,
                "project_count": 1,
                "crm_current_stage": 7,
                "floors_observed": 3,
                "headline_floor": 2,
                "headline_stage": "structural_frame",
                "headline_basis": "floor_stages",
                "beyond_estimate": False,
                "floor_stages": [
                    {"floor_index": 0, "stage": "complete", "work_complete": True},
                    {"floor_index": 1, "stage": "complete", "work_complete": True},
                    {"floor_index": 2, "stage": "structural_frame", "work_complete": False},
                ],
                "whole_building_stage": "structural_frame",
                "note": "Topmost floor active",
            }
        ],
        message="",
    )

    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.run_stage_source",
        lambda **kwargs: mock_report,
    )

    resp = client.post("/api/v1/progress/floor-readings/run?limit=10&store=false")
    assert resp.status_code == 200
    data = resp.json()
    assert data["candidates"] == 5
    assert data["read"] == 5
    assert data["written"] == 4
    assert data["dropped"]["not_construction"] == 1
    assert len(data["readings"]) == 1
    assert data["readings"][0]["headline_floor"] == 2
    assert data["readings"][0]["headline_stage"] == "structural_frame"


def test_list_floor_readings_db_disabled(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.stage_db_enabled",
        lambda: False,
    )
    resp = client.get("/api/v1/progress/floor-readings")
    assert resp.status_code == 503
    assert "Stage database is not configured" in resp.json()["detail"]


def test_list_floor_readings_db_enabled(client, monkeypatch, eligible_readings):
    mock_store = MagicMock()
    mock_store.count.return_value = 1
    mock_store.list.return_value = [
        {
            "image_id": "img-001",
            "source_url": "https://example.com/1.jpg",
            "comparison_id": "comp-1",
            "dealer_id": "D1",
            "visit_date": "2026-08-20",
            "project_id": 100,
            "floors_estimated": 4,
            "floor_estimate_raw": 7,
            "floor_estimate_alt": 4,
            "project_count": 1,
            "crm_current_stage": 7,
            "floors_observed": 3,
            "headline_floor": 2,
            "headline_stage": "structural_frame",
            "headline_basis": "floor_stages",
            "beyond_estimate": False,
            "floor_stages": [],
            "whole_building_stage": "structural_frame",
            "note": "",
        }
    ]

    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.stage_db_enabled",
        lambda: True,
    )
    eligible_readings(mock_store.list.return_value)

    resp = client.get("/api/v1/progress/floor-readings?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["image_id"] == "img-001"


def test_get_single_floor_reading(client, monkeypatch, eligible_readings):
    mock_store = MagicMock()
    mock_store.get.return_value = {
        "image_id": "img-001",
        "dealer_id": "D1",
        "headline_stage": "structural_frame",
        "headline_floor": 2,
        "floor_stages": [],
        "beyond_estimate": None,
    }

    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.stage_db_enabled",
        lambda: True,
    )
    eligible_readings([mock_store.get.return_value])

    # Found
    resp = client.get("/api/v1/progress/floor-readings/img-001")
    assert resp.status_code == 200
    assert resp.json()["image_id"] == "img-001"

    # Not found
    mock_store.get.return_value = None
    resp_404 = client.get("/api/v1/progress/floor-readings/missing-id")
    assert resp_404.status_code == 404


def test_the_crm_lookups_for_a_page_of_readings_run_off_the_event_loop(client, monkeypatch, eligible_readings):
    """Both decorations open a connection to the CRM's MySQL. Made on the event
    loop, an unreachable CRM stopped every other request -- /v1/health included --
    for as long as the connect took. A worker thread has no running loop."""
    import asyncio

    seen = []

    def lookup(rows):
        try:
            asyncio.get_running_loop()
            seen.append("event loop")
        except RuntimeError:
            seen.append("worker thread")
        return rows

    mock_store = MagicMock()
    mock_store.count.return_value = 1
    mock_store.list.return_value = [{"image_id": "img-001", "floor_stages": []}]
    mock_store.get.return_value = {"image_id": "img-001", "floor_stages": []}

    module = "app.api.v1.endpoints.stage_detection"
    monkeypatch.setattr(f"{module}.stage_db_enabled", lambda: True)
    eligible_readings(mock_store.list.return_value)
    monkeypatch.setattr(f"{module}.reconcile_stage_readings", lambda: {})
    monkeypatch.setattr(f"{module}._with_declared_stage", lookup)
    monkeypatch.setattr(f"{module}._with_tmt", lookup)

    assert client.get("/api/v1/progress/floor-readings").status_code == 200
    assert client.get("/api/v1/progress/floor-readings/img-001").status_code == 200

    assert seen == ["worker thread"] * 4


def test_get_dealer_floors_live_and_cached(client, monkeypatch):
    # Cached case
    mock_store = MagicMock()
    mock_store.get.return_value = {
        "dealer_id": "D123",
        "project_id": 999,
        "floors_estimated": 4,
        "total_floor_raw": 7,
        "message": "cached",
    }
    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.stage_db_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.get_project_floor_store",
        lambda: mock_store,
    )

    resp = client.get("/api/v1/progress/dealers/D123/floors")
    assert resp.status_code == 200
    assert resp.json()["dealer_id"] == "D123"
    assert resp.json()["floors_estimated"] == 4

    # Live fallback case
    mock_store.get.return_value = None
    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.read_floors",
        lambda dealer_ids: {
            "D123": ProjectFloors(
                dealer_id="D123",
                project_id=888,
                floors_estimated=2,
                basis="only",
            )
        },
    )

    resp_live = client.get("/api/v1/progress/dealers/D123/floors")
    assert resp_live.status_code == 200
    assert resp_live.json()["project_id"] == 888
    assert resp_live.json()["floors_estimated"] == 2


class _Filers:
    """The CRM's `filers_of`, answering from a dict, or failing."""

    def __init__(self, known=None, fails=False):
        self.known, self.fails, self.asked = known or {}, fails, []

    def filers_of(self, dh_ids):
        self.asked.append(sorted(dh_ids))
        if self.fails:
            raise RuntimeError("CRM unreachable")
        return {n: self.known[n] for n in dh_ids if n in self.known}


def test_a_reading_names_the_employee_who_filed_its_visit(monkeypatch):
    from app.api.v1.endpoints import stage_detection

    crm = _Filers({14143680: {"post_user": "1394", "dealer_id": "233039047"}})
    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: crm)
    rows = stage_detection._with_filer([
        {"image_id": "img-1", "subject": "dh:14143680"},
        {"image_id": "img-2", "subject": "url:https://example.invalid/a.png"},
    ])

    assert rows[0]["post_user"] == "1394"
    assert "post_user" not in rows[1]
    assert crm.asked == [[14143680]]
    assert stage_detection.FloorReadingModel(**rows[0]).post_user == "1394"


def test_an_older_reading_with_no_visit_key_is_named_from_the_visit_index(monkeypatch, record_tables):
    # 960 of stage's readings predate the `dh:` subject. Their link finds the
    # visit in `visit_points`, our own indexed copy -- never the CRM, where a
    # lookup by link is a ~4 s scan of 3.3M rows.
    from app.api.v1.endpoints import stage_detection

    # `visit_points` is not among the tables emptied between tests: replace, then remove.
    record_tables.execute(
        "INSERT INTO visit_points (dh_id, source_url, latitude, longitude, dealer_id, post_user) "
        "VALUES (%s, %s, 0, 0, %s, %s) ON CONFLICT (dh_id) DO UPDATE SET "
        "source_url = EXCLUDED.source_url, post_user = EXCLUDED.post_user",
        (501, "https://example.invalid/old.png", "D1", "4126"))
    crm = _Filers()
    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: crm)
    monkeypatch.setattr("app.core.record_db.get_record_db", lambda: record_tables)
    try:
        rows = stage_detection._with_filer([
            {"image_id": "img-old", "subject": "", "source_url": "https://example.invalid/old.png"},
            {"image_id": "img-gone", "subject": "", "source_url": "https://example.invalid/unknown.png"},
        ])
    finally:
        record_tables.execute("DELETE FROM visit_points WHERE dh_id = %s", (501,))

    assert rows[0]["post_user"] == "4126"
    assert "post_user" not in rows[1]
    assert crm.asked == []


def test_a_crm_that_cannot_be_read_costs_the_name_not_the_page(monkeypatch):
    from app.api.v1.endpoints import stage_detection

    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: _Filers(fails=True))
    rows = stage_detection._with_filer([{"image_id": "img-1", "subject": "dh:7"}])

    assert rows == [{"image_id": "img-1", "subject": "dh:7"}]
    assert stage_detection.FloorReadingModel(image_id="img-1").post_user == ""

"""A database failure answers 502 from one handler, and never with the driver's words.

The three database classes wrap whatever psycopg or pymysql threw as
`"Query failed: <driver text>"`, and the driver text carries host names, ports and
user names. Every route used to catch its own copy and put `str(exc)` in `detail`;
now one handler answers for all of them, so these tests go through the real app.
"""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.record_db import RecordDatabaseError
from app.core.stage_db import StageDatabaseError
from app.core.visit_db import VisitDatabaseError

# What the drivers put in their messages. None of it may reach a client.
RECORD_DRIVER_TEXT = (
    'Query failed: connection to server at "10.10.141.234", port 5432 failed: '
    'FATAL:  password authentication failed for user "genaiml_user"'
)
STAGE_DRIVER_TEXT = 'Statement failed: connection to server at "stage-pg.internal" refused'
VISIT_DRIVER_TEXT = (
    "Query failed: (2003, \"Can't connect to MySQL server on 'db.prv.stage.buildyn.com' (timed out)\")"
)

RECORD_CLEAN = "The record database could not answer."
STAGE_CLEAN = "The stage database could not answer."
VISIT_CLEAN = "The CRM visit database could not answer."


def _leaks(response, *fragments):
    return [fragment for fragment in fragments if fragment in response.text]


def test_a_record_db_failure_answers_502_without_driver_text(client, monkeypatch):
    def down():
        raise RecordDatabaseError(RECORD_DRIVER_TEXT)

    # Two routes that each used to catch it and put the message in `detail`.
    monkeypatch.setattr("app.api.v1.endpoints.queues.queues_snapshot", down)
    response = client.get("/api/v1/queues")
    assert response.status_code == 502
    assert response.json() == {"detail": RECORD_CLEAN}
    assert _leaks(response, "genaiml_user", "10.10.141.234", "5432") == []

    monkeypatch.setattr(
        "app.api.v1.endpoints.queues.get_job_store",
        lambda: (_ for _ in ()).throw(RecordDatabaseError(RECORD_DRIVER_TEXT)),
    )
    response = client.get("/api/v1/queues/intake/jobs")
    assert response.status_code == 502
    assert response.json() == {"detail": RECORD_CLEAN}


def test_a_visit_db_failure_answers_502_without_driver_text(client, monkeypatch):
    class Down:
        def field_user(self, emp_id):
            raise VisitDatabaseError(VISIT_DRIVER_TEXT)

    monkeypatch.setattr("app.api.v1.endpoints.history.get_visit_db", lambda: Down())
    response = client.get("/api/v1/history/users/233150871")
    assert response.status_code == 502
    assert response.json() == {"detail": VISIT_CLEAN}
    assert _leaks(response, "buildyn", "2003", "MySQL") == []


def test_a_stage_db_failure_answers_502_without_driver_text():
    from app.api.errors import install

    app = FastAPI()
    install(app)

    @app.get("/stage")
    def stage():
        raise StageDatabaseError(STAGE_DRIVER_TEXT)

    response = TestClient(app).get("/stage")
    assert response.status_code == 502
    assert response.json() == {"detail": STAGE_CLEAN}
    assert _leaks(response, "stage-pg.internal") == []


@pytest.mark.parametrize(
    "error, text",
    [
        (RecordDatabaseError(RECORD_DRIVER_TEXT), RECORD_CLEAN),
        (StageDatabaseError(STAGE_DRIVER_TEXT), STAGE_CLEAN),
        (VisitDatabaseError(VISIT_DRIVER_TEXT), VISIT_CLEAN),
    ],
)
def test_the_handler_is_installed_on_the_real_app_for_all_three(client, error, text):
    # The real app, so the one `install` call in `create_app` is what is proved.
    @client.app.get("/_db_error_probe")
    def probe():
        raise error

    response = client.get("/_db_error_probe")
    assert response.status_code == 502
    assert response.json() == {"detail": text}


def test_a_database_failure_is_logged_with_the_route_and_the_full_error(caplog):
    from app.api.errors import install

    app = FastAPI()
    install(app)

    @app.post("/things/7")
    def things():
        raise RecordDatabaseError(RECORD_DRIVER_TEXT)

    with caplog.at_level(logging.ERROR):
        TestClient(app).post("/things/7")

    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "POST" in logged and "/things/7" in logged
    # The driver text is for the log, which is where an operator reads it.
    assert "password authentication failed" in logged


# --- the date window ---------------------------------------------------------


class _VisitDbThatMustNotBeAsked:
    """A bad date is refused before any database is touched."""

    def __getattr__(self, name):
        raise AssertionError(f"the visit database was asked for {name}")


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/history/users/233150871",
        "/api/v1/history/dealers/D1",
        "/api/v1/history/users/233150871/breakdown",
        "/api/v1/history/dealers/D1/breakdown",
    ],
)
@pytest.mark.parametrize("field", ["date_from", "date_to"])
def test_history_rejects_a_malformed_date_with_400(client, monkeypatch, path, field):
    monkeypatch.setattr(
        "app.api.v1.endpoints.history.get_visit_db", lambda: _VisitDbThatMustNotBeAsked()
    )
    response = client.get(path, params={field: "2026-13-45"})
    assert response.status_code == 400
    assert field in response.json()["detail"]
    assert "YYYY-MM-DD" in response.json()["detail"]


def test_history_still_takes_a_well_formed_date(client, monkeypatch):
    seen = {}

    class Db:
        def field_user(self, emp_id):
            seen["asked"] = True
            raise VisitDatabaseError(VISIT_DRIVER_TEXT)

    monkeypatch.setattr("app.api.v1.endpoints.history.get_visit_db", lambda: Db())
    response = client.get(
        "/api/v1/history/users/1", params={"date_from": "2026-04-01", "date_to": "2026-04-30"}
    )
    # Past the date check and into the database, which is what is down here.
    assert seen == {"asked": True}
    assert response.status_code == 502


@pytest.mark.parametrize(
    "path",
    ["/api/v1/progress/dealer?dealer_id=1", "/api/v1/brands/dealer?dealer_id=1"],
)
def test_the_progress_and_brand_routes_still_refuse_a_malformed_date(client, path):
    response = client.get(path + "&date_from=yesterday")
    assert response.status_code == 400
    assert "date_from must be a date as YYYY-MM-DD" in response.json()["detail"]


def test_the_ingest_routes_still_refuse_a_malformed_date(client):
    response = client.get("/api/v1/main/db/links", params={"date_to": "31/12/2026"})
    assert response.status_code == 400
    assert "date_to must be a date as YYYY-MM-DD" in response.json()["detail"]

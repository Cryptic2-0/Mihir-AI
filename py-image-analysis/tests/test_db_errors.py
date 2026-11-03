"""A database failure answers 502 from one handler, and never with the driver's words.

The three database classes wrap whatever psycopg or pymysql threw as
`"Query failed: <driver text>"`, and the driver text carries host names, ports and
user names. Every route used to catch its own copy and put `str(exc)` in `detail`;
now one handler answers for all of them, so these tests go through the real app.
"""
import logging

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core.record_db import RecordDatabase, RecordDatabaseError, RecordTargetRefused
from app.core.stage_db import StageDatabase, StageDatabaseError, StageTargetRefused
from app.core.visit_db import VisitDatabase, VisitDatabaseError, VisitTargetRefused
# Fixtures, used by name: the route tests below need the same wiring those files build.
from tests.test_auto_watch import quiet_queues  # noqa: F401
from tests.test_intake_challenge import challenges, wired  # noqa: F401
from tests.test_my_photos_api import mine_client  # noqa: F401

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


# --- a caller's mistake keeps its reason; an outage does not -----------------------

CONFLICT = "That conflicts with a change made at the same time. Reload and try again."


@pytest.fixture
def claims(record_tables):
    """A table with a unique key on the test schema, so a collision is a real one."""
    record_tables.execute("CREATE TABLE IF NOT EXISTS l3_claims (name TEXT PRIMARY KEY)")
    record_tables.execute("DELETE FROM l3_claims")
    yield record_tables
    record_tables.execute("DROP TABLE IF EXISTS l3_claims")


def _claim_by_statement(db):
    db.execute("INSERT INTO l3_claims (name) VALUES ('stage_x')")


def _claim_in_a_transaction(db):
    with db.transaction() as cursor:
        cursor.execute("INSERT INTO l3_claims (name) VALUES ('stage_x')")


@pytest.mark.parametrize("claim", [_claim_by_statement, _claim_in_a_transaction])
def test_a_unique_violation_answers_409_not_502(client, claims, claim):
    # The loser of a race: two requests add the same stage name, and the second
    # meets the unique index. Both ways a store writes (one statement, one
    # transaction) are the real driver error, so this pins the chain the handler reads.
    @client.app.post("/_claim_probe")
    def probe():
        claim(claims)
        return {"ok": True}

    assert client.post("/_claim_probe").status_code == 200
    loser = client.post("/_claim_probe")

    assert loser.status_code == 409
    assert loser.json() == {"detail": CONFLICT}
    assert _leaks(loser, "l3_claims", "duplicate key", "stage_x") == []


def test_a_value_the_database_cannot_read_answers_400_with_its_reason(client, record_tables):
    @client.app.get("/_value_probe")
    def probe(when: str):
        return record_tables.select("SELECT %s::timestamptz AS at", [when])

    response = client.get("/_value_probe", params={"when": "banana"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    # The database's own sentence about the caller's value, and nothing around it.
    assert "invalid input syntax" in detail and "banana" in detail
    assert _leaks(response, "SELECT", "Query failed") == []


@pytest.mark.parametrize(
    "cause",
    [
        psycopg.errors.AdminShutdown("terminating connection due to administrator command"),
        psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
        # An integrity error that is not a collision is our bug, not the caller's.
        psycopg.errors.ForeignKeyViolation("violates foreign key constraint"),
        psycopg.OperationalError("connection refused"),
        None,
    ],
    ids=["admin-shutdown", "statement-timeout", "foreign-key", "no-sqlstate", "raised-at-source"],
)
def test_everything_that_is_not_the_callers_stays_a_502(client, cause):
    @client.app.get("/_outage_probe")
    def probe():
        raise RecordDatabaseError(RECORD_DRIVER_TEXT) from cause

    response = client.get("/_outage_probe")

    assert response.status_code == 502
    assert response.json() == {"detail": RECORD_CLEAN}
    assert _leaks(response, "genaiml_user", "10.10.141.234") == []


def test_a_callers_mistake_is_logged_as_a_warning_with_the_full_error(caplog):
    from app.api.errors import install

    app = FastAPI()
    install(app)
    text = 'Statement failed: duplicate key value violates unique constraint "idx_name"'

    @app.post("/things/7")
    def things():
        raise RecordDatabaseError(text) from psycopg.errors.UniqueViolation("duplicate key")

    with caplog.at_level(logging.WARNING):
        response = TestClient(app).post("/things/7")

    assert response.status_code == 409
    [record] = [one for one in caplog.records if "/things/7" in one.getMessage()]
    assert record.levelno == logging.WARNING
    assert "POST" in record.getMessage() and "idx_name" in record.getMessage()
    assert "idx_name" not in response.text


@pytest.mark.parametrize(
    "path",
    ["/api/v1/history/dealers/%20", "/api/v1/history/dealers/%20/breakdown"],
)
def test_history_refuses_a_blank_dealer_number_with_400(client, monkeypatch, path):
    # "Supply a dealer number" is the caller's mistake, found before the CRM is asked
    # -- it used to reach `visits_for_dealer`, whose refusal answered 502.
    monkeypatch.setattr(
        "app.api.v1.endpoints.history.get_visit_db", lambda: _VisitDbThatMustNotBeAsked()
    )
    response = client.get(path)
    assert response.status_code == 400
    assert response.json() == {"detail": "Supply a dealer number"}


# --- no 5xx carries the exception's text ------------------------------------------

VISIT_UNAVAILABLE = "The CRM visit database is not configured (DB_HOST) or could not be reached."
VISIT_LEAKS = ("buildyn", "2003", "MySQL", "10.10.141.234", "genaiml_user")


class _VisitDbDown:
    """A handle that was obtained, whose every question then fails like a dead socket."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise VisitDatabaseError(VISIT_DRIVER_TEXT)

        return fail


def _refuse_the_handle(monkeypatch, module):
    def refused():
        raise VisitDatabaseError(VISIT_DRIVER_TEXT)

    monkeypatch.setattr(f"{module}.get_visit_db", refused)


@pytest.mark.parametrize("how", ["no-handle", "query-fails"])
@pytest.mark.parametrize(
    "method, path, data",
    [
        ("get", "/api/v1/main/db/links", None),
        ("post", "/api/v1/main/db/ingest", {"limit": 5, "dry_run": "true", "max_cost": "0"}),
        ("post", "/api/v1/main/db/check", {"limit": 5, "dry_run": "true", "max_cost": "0"}),
    ],
    ids=["links", "ingest", "check"],
)
def test_the_db_ingest_routes_answer_503_with_a_fixed_sentence(
    client, monkeypatch, how, method, path, data
):
    if how == "no-handle":
        _refuse_the_handle(monkeypatch, "app.api.v1.main_api")
    else:
        monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: _VisitDbDown())

    response = getattr(client, method)(path, **({"data": data} if data else {}))

    assert response.status_code == 503
    assert response.json() == {"detail": VISIT_UNAVAILABLE}
    assert _leaks(response, *VISIT_LEAKS) == []


STAGE_DB_DOWN = "The database behind the floor readings could not answer."
STAGE_DRIVER_LEAKS = ("stage-pg.internal", "10.1.2.3", "psycopg")


def _stage_list_store(error):
    class Store:
        def count(self, **kwargs):
            raise error

    return Store()


@pytest.fixture
def stage_routes(monkeypatch):
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.stage_db_enabled", lambda: True)


@pytest.mark.parametrize("error", [StageDatabaseError(STAGE_DRIVER_TEXT),
                                   RecordDatabaseError(RECORD_DRIVER_TEXT)],
                         ids=["stage-db", "record-db"])
def test_stage_readings_answer_503_with_a_fixed_sentence(client, monkeypatch, stage_routes, error):
    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.get_floor_reading_store",
        lambda: _stage_list_store(error),
    )
    listing = client.get("/api/v1/progress/floor-readings")

    def down(*args, **kwargs):
        raise error

    monkeypatch.setattr("app.api.v1.endpoints.stage_detection._visible_readings", down)
    one = client.get("/api/v1/progress/floor-readings/img-1")

    for response in (listing, one):
        assert response.status_code == 503
        assert response.json() == {"detail": STAGE_DB_DOWN}
        assert _leaks(response, *STAGE_DRIVER_LEAKS, "genaiml_user", "10.10.141.234") == []


def test_a_stage_route_that_breaks_answers_500_with_a_fixed_sentence(
    client, monkeypatch, stage_routes
):
    boom = RuntimeError("psycopg exploded talking to 10.1.2.3")

    def fail(*args, **kwargs):
        raise boom

    monkeypatch.setattr(
        "app.api.v1.endpoints.stage_detection.get_floor_reading_store",
        lambda: _stage_list_store(boom),
    )
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection._visible_readings", fail)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.run_stage_source", fail)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.read_floors", fail)
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.stage_db_enabled", lambda: False)
    floors = client.get("/api/v1/progress/dealers/D1/floors")
    monkeypatch.setattr("app.api.v1.endpoints.stage_detection.stage_db_enabled", lambda: True)

    answers = {
        "run": client.post("/api/v1/progress/floor-readings/run?store=false"),
        "list": client.get("/api/v1/progress/floor-readings"),
        "one": client.get("/api/v1/progress/floor-readings/img-1"),
        "floors": floors,
    }

    assert {name: (one.status_code, one.json()["detail"]) for name, one in answers.items()} == {
        "run": (500, "Stage detection run failed."),
        "list": (500, "Listing floor readings failed."),
        "one": (500, "Could not retrieve floor reading."),
        "floors": (500, "Could not read CRM floor estimate."),
    }
    for response in answers.values():
        assert _leaks(response, *STAGE_DRIVER_LEAKS) == []


def test_the_area_dropdowns_answer_502_when_the_crm_is_down(client, monkeypatch):
    # These were a 400 carrying the driver's text: the lookups take no input a
    # caller could get wrong, so a CRM that fails them is an outage.
    monkeypatch.setattr("app.api.v1.endpoints.area.get_visit_db", lambda: _VisitDbDown())

    for path in ("/api/v1/area/dealer-types", "/api/v1/area/dealers?account_type_id=1"):
        response = client.get(path)
        assert response.status_code == 502, path
        assert response.json() == {"detail": VISIT_CLEAN}
        assert _leaks(response, *VISIT_LEAKS) == []


def test_an_area_search_that_could_not_read_the_crm_is_a_502_not_a_400(client, monkeypatch):
    from app.core.dealer_area import AreaReadError, AreaSearchError

    def plan(*args, **kwargs):
        raise AreaReadError(VISIT_DRIVER_TEXT)

    monkeypatch.setattr("app.api.v1.endpoints.area.plan_area", plan)
    down = client.post("/api/v1/area/search", data={"dealer_id": "D1"})
    assert down.status_code == 502
    assert down.json() == {"detail": VISIT_CLEAN}
    assert _leaks(down, *VISIT_LEAKS) == []

    # The reviewer's own mistakes keep their reason.
    def refuse(*args, **kwargs):
        raise AreaSearchError("No visit in dealerhistory is logged against dealer 'nobody'.")

    monkeypatch.setattr("app.api.v1.endpoints.area.plan_area", refuse)
    mistake = client.post("/api/v1/area/search", data={"dealer_id": "nobody"})
    assert mistake.status_code == 400
    assert "logged against dealer 'nobody'" in mistake.json()["detail"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/history/users/1",
        "/api/v1/history/dealers/D1",
        "/api/v1/history/users/1/breakdown",
        "/api/v1/history/dealers/D1/breakdown",
        "/api/v1/history/users?q=ravi&scope=crm",
        "/api/v1/history/dealers?q=sharma&scope=crm",
    ],
)
def test_history_with_no_visit_database_answers_503_like_the_other_screens(
    client, monkeypatch, path
):
    _refuse_the_handle(monkeypatch, "app.api.v1.endpoints.history")

    response = client.get(path)

    assert response.status_code == 503
    assert response.json() == {"detail": VISIT_UNAVAILABLE}
    assert _leaks(response, *VISIT_LEAKS) == []


# --- M1: a live-target refusal is loud under pytest ---------------------------------


@pytest.mark.parametrize("refused", [RecordTargetRefused, StageTargetRefused, VisitTargetRefused])
def test_a_guard_refusal_is_not_swallowed_into_a_502(client, refused):
    # `db_guard` refuses a live database under pytest so that a test which reaches
    # one FAILS. The handler's quiet 502 would hide that on any route whose test
    # only asserts a field, so the refusal goes through to the test client.
    @client.app.get("/_guard_probe")
    def probe():
        raise refused("refusing to connect to database 'live' under pytest")

    with pytest.raises(refused):
        client.get("/_guard_probe")


def test_the_guards_own_refusals_are_the_loud_kind():
    live = get_settings().model_copy(update={
        "stage_db_host": "db.invalid", "record_db_host": "db.invalid",
        "stage_db_name": "uzi_image_analysis", "stage_db_schema": "",
        "record_db_name": "uzi_image_analysis", "record_db_schema": "",
        "db_host": "db.invalid", "db_port": 3306, "db_user": "u", "db_password": "p"})

    with pytest.raises(RecordTargetRefused):
        RecordDatabase(live)._connect()
    with pytest.raises(StageTargetRefused):
        StageDatabase(live)._connect()
    with pytest.raises(VisitTargetRefused):
        VisitDatabase(live)._connect()
    # Still the classes every `except RecordDatabaseError` in the app catches.
    assert issubclass(RecordTargetRefused, RecordDatabaseError)
    assert issubclass(StageTargetRefused, StageDatabaseError)
    assert issubclass(VisitTargetRefused, VisitDatabaseError)


# --- M3: a 5xx keeps its stack trace -------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [RecordDatabaseError(RECORD_DRIVER_TEXT), StageDatabaseError(STAGE_DRIVER_TEXT),
     VisitDatabaseError(VISIT_DRIVER_TEXT)],
    ids=["record", "stage", "visit"],
)
def test_a_database_failure_is_logged_with_the_traceback_that_raised_it(caplog, error):
    from app.api.errors import install

    app = FastAPI()
    install(app)

    @app.get("/things/7")
    def things():
        raise error

    with caplog.at_level(logging.ERROR):
        response = TestClient(app).get("/things/7")

    assert response.status_code == 502
    [record] = [one for one in caplog.records if one.name == "app.api.errors"]
    assert record.exc_info is not None and record.exc_info[1] is error
    # The frame that raised it, not only the message: which of several reads failed.
    assert "Traceback" in caplog.text and "in things" in caplog.text


def test_a_visit_db_that_is_not_there_is_logged_with_its_traceback(client, monkeypatch, caplog):
    _refuse_the_handle(monkeypatch, "app.api.v1.endpoints.history")

    with caplog.at_level(logging.ERROR):
        response = client.get("/api/v1/history/users/1")

    assert response.status_code == 503
    [record] = [one for one in caplog.records if one.name == "app.api.errors"]
    assert record.exc_info is not None
    assert "buildyn" in record.getMessage()
    assert "buildyn" not in response.text


# --- M2: a malformed `since` is the caller's, on all three routes --------------------

def _plain_reason(response, value):
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    # The database's own sentence about the value the caller sent.
    assert "invalid input syntax" in detail and value in detail
    assert _leaks(response, "Query failed", "SELECT", "queued_at", "checked_at") == []


def test_intake_mine_with_a_malformed_since_is_400_not_a_database_outage(mine_client):
    client = mine_client[0]
    _plain_reason(
        client.get("/api/v1/intake/mine", params={"post_user": "ravi.k", "since": "banana"}),
        "banana",
    )
    # A well-formed one still answers.
    ok = client.get("/api/v1/intake/mine", params={"post_user": "ravi.k", "since": "2026-10-01"})
    assert ok.status_code == 200


def test_intake_list_with_a_malformed_since_is_400_not_a_database_outage(wired):
    client = wired[0]
    _plain_reason(client.get("/api/v1/intake", params={"since": "banana"}), "banana")
    assert client.get("/api/v1/intake", params={"since": "2026-10-01"}).status_code == 200


def test_auto_runs_with_a_malformed_since_is_400_not_a_database_outage(
    client, record_tables, quiet_queues, monkeypatch
):
    from app.core.auto_watch_record import AutoRunRecordStore

    store = AutoRunRecordStore(record_tables)
    monkeypatch.setattr("app.api.v1.endpoints.auto.get_auto_run_store", lambda: store)
    monkeypatch.setattr("app.api.v1.endpoints.auto.record_db_enabled", lambda settings=None: True)

    _plain_reason(client.get("/api/v1/auto/runs", params={"since": "banana"}), "banana")
    assert client.get("/api/v1/auto/runs", params={"since": "2026-10-01"}).status_code == 200

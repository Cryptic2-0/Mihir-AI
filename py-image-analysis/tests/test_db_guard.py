"""Under pytest no database connection may name a live target."""
import pytest

from app.config import get_settings
from app.core.db_guard import crm_refusal, live_target_refusal
from app.core.record_db import RecordDatabase, RecordDatabaseError
from app.core.stage_db import StageDatabase, StageDatabaseError

from tests.conftest import point_suite_at_test_db


def test_refuses_a_live_target_under_the_suite(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    assert live_target_refusal("uzi_image_analysis", "") is not None
    assert live_target_refusal("uzi_image_analysis", "public") is not None


def test_allows_a_test_schema_or_database(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    assert live_target_refusal("uzi_image_analysis", "uzi_test") is None
    assert live_target_refusal("uzi_image_analysis_test", "") is None


def test_does_nothing_outside_the_suite(monkeypatch):
    monkeypatch.delenv("UZI_TEST_SUITE", raising=False)
    assert live_target_refusal("uzi_image_analysis", "") is None


def _live_settings(**extra):
    return get_settings().model_copy(update={
        "stage_db_host": "db.invalid", "record_db_host": "db.invalid",
        "stage_db_name": "uzi_image_analysis", "stage_db_schema": "",
        "record_db_name": "uzi_image_analysis", "record_db_schema": "", **extra})


def _no_connect(monkeypatch):
    import psycopg

    calls = []
    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: calls.append(kw))
    return calls


def test_stage_db_connect_refuses_a_live_target(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    calls = _no_connect(monkeypatch)
    with pytest.raises(StageDatabaseError):
        StageDatabase(_live_settings())._connect()
    assert calls == []


def test_record_db_connect_refuses_a_live_target(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    calls = _no_connect(monkeypatch)
    with pytest.raises(RecordDatabaseError):
        RecordDatabase(_live_settings())._connect()
    assert calls == []


def test_stage_db_connect_sets_the_search_path(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    calls = _no_connect(monkeypatch)
    StageDatabase(_live_settings(stage_db_schema="uzi_test"))._connect()
    assert "-c search_path=uzi_test" in calls[0]["options"]


def test_record_db_connect_turns_jit_off(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    calls = _no_connect(monkeypatch)
    RecordDatabase(_live_settings(record_db_schema="uzi_test"))._connect()
    assert "-c jit=off" in calls[0]["options"]


def test_the_suites_stage_db_is_the_test_schema():
    s = get_settings()
    if s.record_db_schema:
        assert s.stage_db_schema == s.record_db_schema
        assert s.stage_db_schema.endswith("_test")
    else:
        assert s.stage_db_name == s.record_db_name
        assert s.stage_db_name.endswith("_test")


def test_stage_db_follows_a_test_database_name():
    environ = {"TEST_RECORD_DB_NAME": "x_test"}
    point_suite_at_test_db(environ)
    assert environ["RECORD_DB_NAME"] == "x_test"
    assert environ["STAGE_DB_NAME"] == "x_test"
    environ = {"TEST_RECORD_DB_SCHEMA": "y_test"}
    point_suite_at_test_db(environ)
    assert environ["RECORD_DB_SCHEMA"] == environ["STAGE_DB_SCHEMA"] == "y_test"


def test_visit_db_connect_is_refused_under_the_suite(monkeypatch):
    import pymysql

    from app.core.visit_db import VisitDatabase, VisitDatabaseError

    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    calls = []
    monkeypatch.setattr(pymysql, "connect", lambda *a, **kw: calls.append(kw))
    settings = get_settings().model_copy(update={
        "db_host": "db.invalid", "db_port": 3306, "db_user": "u", "db_password": "p"})
    with pytest.raises(VisitDatabaseError):
        VisitDatabase(settings)._connect()
    assert calls == []


def test_crm_refusal_is_silent_outside_the_suite(monkeypatch):
    monkeypatch.delenv("UZI_TEST_SUITE", raising=False)
    assert crm_refusal() is None


def test_crm_refusal_always_refuses_under_the_suite(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    assert crm_refusal()


_SEEN_STAGE = []


def test_stage_pool_is_closed_between_tests_part_one(monkeypatch):
    from app.core.stage_db import get_stage_db

    try:
        db = get_stage_db()
    except Exception:
        pytest.skip("no stage database configured")
    fake = type("Conn", (), {"closed": False, "close": lambda self: setattr(self, "closed", True)})()
    monkeypatch.setattr(db, "_connect", lambda: fake)
    with db.connection():
        pass
    assert db._pool.idle == 1
    _SEEN_STAGE.append(fake)


def test_stage_pool_is_closed_between_tests_part_two():
    if not _SEEN_STAGE:
        pytest.skip("part one built no stage database")
    assert _SEEN_STAGE[0].closed

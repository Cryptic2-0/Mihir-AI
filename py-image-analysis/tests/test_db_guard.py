"""Under pytest no database connection may name a live target."""
import pytest

from app.config import get_settings
from app.core.db_guard import live_target_refusal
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

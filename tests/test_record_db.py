"""The record database's contracts that hold without a server.

The record tests proper need MySQL and skip without it (tests/test_url_record.py,
tests/test_match_record.py). These do not, and they cover the two things that
would otherwise only fail in production:

  * the table definitions are written down twice -- in `scripts/mysql_init.sql`,
    which an admin runs, and in each record module, which the application
    applies through `ensure_table`. Nothing but this test keeps them equal, and
    a column added to one and not the other is a write that fails at 3am;
  * the INSERT is built by joining a column list, so a column added to
    `URL_COLUMNS` without a matching placeholder is a silent off-by-one that
    puts every value in the wrong field.
"""
import re
from pathlib import Path

import pytest

from app.config import Settings
from app.core.match_record import CREATE_TABLE_SQL as MATCH_DDL
from app.core.match_record import MATCH_COLUMNS
from app.core.match_record import MYSQL_TABLE as MATCH_TABLE
from app.core.match_record import _INSERT_SQL as MATCH_INSERT
from app.core.match_record import MatchRecordStore
from app.core.record_db import RecordDatabase, RecordDatabaseError, record_db_enabled
from app.core.url_record import CREATE_TABLE_SQL as URL_DDL
from app.core.url_record import MYSQL_TABLE as URL_TABLE
from app.core.url_record import URL_COLUMNS
from app.core.url_record import _INSERT_SQL as URL_INSERT
from app.core.url_record import UrlRecordStore

MIGRATION = Path(__file__).resolve().parent.parent / "scripts" / "mysql_init.sql"


def _tables(sql: str):
    """Every CREATE TABLE in a script, by table name, whitespace-normalised.

    Comment lines are dropped first so the migration's prose does not count as
    a difference, and runs of whitespace are collapsed so indentation does not
    either. What is compared is the columns, their types and the keys.
    """
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    found = {}
    for match in re.finditer(
        r"CREATE TABLE IF NOT EXISTS\s+(\w+)\s*\((.*?)\)\s*ENGINE=(.*?);",
        body,
        re.DOTALL | re.IGNORECASE,
    ):
        name, columns, tail = match.groups()
        found[name] = (
            re.sub(r"\s+", " ", columns).strip(),
            re.sub(r"\s+", " ", tail).strip(),
        )
    return found


@pytest.fixture(scope="module")
def migration_tables():
    assert MIGRATION.exists(), f"{MIGRATION} is missing"
    return _tables(MIGRATION.read_text(encoding="utf-8"))


# --- the schema is written down twice, and has to agree ----------------------


@pytest.mark.parametrize(
    "table, module_ddl",
    [(URL_TABLE, URL_DDL), (MATCH_TABLE, MATCH_DDL)],
    ids=[URL_TABLE, MATCH_TABLE],
)
def test_the_migration_and_the_module_define_the_same_table(table, module_ddl, migration_tables):
    assert table in migration_tables, f"{MIGRATION.name} does not create {table}"
    assert migration_tables[table] == _tables(module_ddl)[table], (
        f"{table} differs between scripts/mysql_init.sql and the record module. "
        "Change both, or the application's ensure_table and the admin's migration "
        "will disagree about the columns."
    )


def test_the_migration_creates_the_database_the_settings_default_to(migration_tables):
    sql = MIGRATION.read_text(encoding="utf-8")
    assert f"CREATE DATABASE IF NOT EXISTS {Settings.model_fields['record_db_name'].default}" in sql


def test_the_migration_carries_no_real_password():
    """The file is committed; the password is substituted at run time."""
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "__DB_PASSWORD__" in sql
    assert "Uzi@" not in sql


def test_the_migration_scopes_the_grant_to_its_own_database():
    """`ALL PRIVILEGES` is fine; `ON *.*` is not -- dealerhistory is next door."""
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "GRANT ALL PRIVILEGES ON *.*" not in sql
    assert "GRANT ALL PRIVILEGES ON uzi_image_analysis.*" in sql


# --- the INSERT is generated, so its arity is worth asserting ----------------


@pytest.mark.parametrize(
    "insert, columns",
    [(URL_INSERT, URL_COLUMNS), (MATCH_INSERT, MATCH_COLUMNS)],
    ids=[URL_TABLE, MATCH_TABLE],
)
def test_the_insert_binds_one_placeholder_per_column(insert, columns):
    assert insert.count("%s") == len(columns)
    # Every column but the key is updated on a duplicate; the key cannot change
    # without being a different row.
    assert insert.count("= VALUES(") == len(columns) - 1
    assert f"VALUES({columns[0]})" not in insert


@pytest.mark.parametrize(
    "columns", [URL_COLUMNS, MATCH_COLUMNS], ids=[URL_TABLE, MATCH_TABLE]
)
def test_no_column_is_named_twice(columns):
    assert len(columns) == len(set(columns))


# --- the filters are built by hand, so their shape is worth asserting --------


def test_no_filter_is_no_where_clause():
    assert UrlRecordStore._where() == ("", [])
    assert MatchRecordStore._where() == ("", [])


def test_every_filter_value_is_bound_not_interpolated():
    """A status of `' OR 1=1 --` has to be a status that matches nothing."""
    injection = "' OR 1=1 --"
    where, params = UrlRecordStore._where(status=injection, image_id=injection)
    assert injection not in where
    assert where.count("%s") == len(params) == 2

    where, params = MatchRecordStore._where(
        match_id=injection, candidate_image_id=injection, verdict=injection
    )
    assert injection not in where
    assert where.count("%s") == len(params) == 3


def test_primary_only_is_a_literal_not_a_parameter():
    """It is a boolean the caller cannot supply a value for, so it needs no bind."""
    where, params = MatchRecordStore._where(primary_only=True)
    assert where == "WHERE is_primary = 1"
    assert params == []


# --- no host is a supported configuration, not a crash -----------------------


def test_a_blank_host_disables_the_record_database():
    settings = Settings(record_db_host=None)
    assert record_db_enabled(settings) is False
    with pytest.raises(RecordDatabaseError) as exc:
        RecordDatabase(settings)
    assert "RECORD_DB_HOST" in str(exc.value)


def test_the_old_csv_flags_still_switch_the_logs(monkeypatch):
    """URL_CSV_ENABLED outlived the CSV; an existing .env should keep working."""
    monkeypatch.setenv("URL_CSV_ENABLED", "false")
    monkeypatch.setenv("MATCH_CSV_ENABLED", "false")
    settings = Settings()
    assert settings.url_log_enabled is False
    assert settings.match_log_enabled is False


def test_the_new_names_win_over_the_old_ones(monkeypatch):
    monkeypatch.setenv("URL_CSV_ENABLED", "false")
    monkeypatch.setenv("URL_LOG_ENABLED", "true")
    assert Settings().url_log_enabled is True

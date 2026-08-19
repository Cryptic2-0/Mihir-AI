"""The record database's contracts that hold without a server.

The record tests proper need a database (tests/test_url_record.py,
tests/test_match_record.py, tests/test_scene_record.py). These do not, and they
cover the two things that would otherwise only fail in production:

  * the table definitions are written down twice -- in
    `scripts/postgres_init.sql`, which an admin runs, and in each record module,
    which the application applies through `ensure_table`. Nothing but this test
    keeps them equal, and a column added to one and not the other is a write
    that fails at 3am;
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
from app.core.match_record import TABLE as MATCH_TABLE
from app.core.match_record import _INSERT_SQL as MATCH_INSERT
from app.core.match_record import MatchRecordStore
from app.core.record_db import RecordDatabase, RecordDatabaseError, record_db_enabled
from app.core.scene_record import CREATE_TABLE_SQL as SCENE_DDL
from app.core.scene_record import SCENE_COLUMNS
from app.core.scene_record import TABLE as SCENE_TABLE
from app.core.scene_record import _INSERT_SQL as SCENE_INSERT
from app.core.url_record import CREATE_TABLE_SQL as URL_DDL
from app.core.url_record import TABLE as URL_TABLE
from app.core.url_record import URL_COLUMNS
from app.core.url_record import _INSERT_SQL as URL_INSERT
from app.core.url_record import UrlRecordStore

MIGRATION = Path(__file__).resolve().parent.parent / "scripts" / "postgres_init.sql"


def _tables(sql: str):
    """Every CREATE TABLE in a script, by table name, whitespace-normalised.

    Comment lines are dropped first so the migration's prose does not count as
    a difference, and runs of whitespace are collapsed so indentation does not
    either. What is compared is the columns and their types.
    """
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    found = {}
    for match in re.finditer(
        r"CREATE TABLE IF NOT EXISTS\s+(\w+)\s*\((.*?)\n\)\s*;",
        body,
        re.DOTALL | re.IGNORECASE,
    ):
        name, columns = match.groups()
        found[name] = re.sub(r"\s+", " ", columns).strip()
    return found


def _indexes(sql: str):
    """Every CREATE INDEX in a script, by table name."""
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    found = {}
    for match in re.finditer(
        r"CREATE INDEX IF NOT EXISTS\s+(\w+)\s+ON\s+(\w+)\s*\((.*?)\)\s*;",
        body,
        re.IGNORECASE,
    ):
        name, table, columns = match.groups()
        found.setdefault(table, set()).add((name, re.sub(r"\s+", " ", columns).strip()))
    return found


@pytest.fixture(scope="module")
def migration_sql():
    assert MIGRATION.exists(), f"{MIGRATION} is missing"
    return MIGRATION.read_text(encoding="utf-8")


# --- the schema is written down twice, and has to agree ----------------------


@pytest.mark.parametrize(
    "table, module_ddl",
    [(URL_TABLE, URL_DDL), (MATCH_TABLE, MATCH_DDL), (SCENE_TABLE, SCENE_DDL)],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE],
)
def test_the_migration_and_the_module_define_the_same_table(table, module_ddl, migration_sql):
    migration_tables = _tables(migration_sql)
    assert table in migration_tables, f"{MIGRATION.name} does not create {table}"
    assert migration_tables[table] == _tables(module_ddl)[table], (
        f"{table} differs between {MIGRATION.name} and the record module. "
        "Change both, or the application's ensure_table and the admin's migration "
        "will disagree about the columns."
    )


@pytest.mark.parametrize(
    "table, module_ddl",
    [(URL_TABLE, URL_DDL), (MATCH_TABLE, MATCH_DDL), (SCENE_TABLE, SCENE_DDL)],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE],
)
def test_the_migration_and_the_module_declare_the_same_indexes(table, module_ddl, migration_sql):
    """PostgreSQL declares them outside the table, so they drift separately."""
    assert _indexes(migration_sql).get(table) == _indexes(module_ddl).get(table)


def test_every_index_name_carries_its_table(migration_sql):
    """An index name is schema-global, so two tables cannot both own `idx_x`."""
    for table, indexes in _indexes(migration_sql).items():
        for name, _columns in indexes:
            assert name.startswith(f"{table}_"), f"{name} does not name its table"


def test_the_migration_creates_the_database_the_settings_default_to(migration_sql):
    assert f"CREATE DATABASE {Settings.model_fields['record_db_name'].default}" in migration_sql


def test_the_migration_carries_no_real_password(migration_sql):
    """The file is committed; the password is substituted at run time."""
    assert "__DB_PASSWORD__" in migration_sql
    assert "Uzi@" not in migration_sql


def test_the_migration_does_not_make_the_role_a_superuser(migration_sql):
    """It owns its own database and needs nothing else -- dealerhistory is next door."""
    assert "SUPERUSER" not in migration_sql
    assert "CREATEDB" not in migration_sql
    assert "CREATE ROLE uzi_image_ana WITH LOGIN" in migration_sql


# --- the INSERT is generated, so its arity is worth asserting ----------------


@pytest.mark.parametrize(
    "insert, columns",
    [
        (URL_INSERT, URL_COLUMNS),
        (MATCH_INSERT, MATCH_COLUMNS),
        (SCENE_INSERT, SCENE_COLUMNS),
    ],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE],
)
def test_the_insert_binds_one_placeholder_per_column(insert, columns):
    assert insert.count("%s") == len(columns)
    # Every column but the key is updated on a conflict; the key cannot change
    # without being a different row.
    assert insert.count("= EXCLUDED.") == len(columns) - 1
    assert f"{columns[0]} = EXCLUDED.{columns[0]}" not in insert
    assert f"ON CONFLICT ({columns[0]}) DO UPDATE SET" in insert


@pytest.mark.parametrize(
    "columns",
    [URL_COLUMNS, MATCH_COLUMNS, SCENE_COLUMNS],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE],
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


# --- the pool, driven with a fake driver --------------------------------------
#
# The pool is PostgreSQL-only: LocalRecordDatabase keeps one connection per
# thread and has no queue, so the SQLite suite proves nothing about it. Rather
# than require a server, these replace `_connect` and assert the accounting --
# which is where every one of its bugs lives, because a leaked slot only shows
# up as a hang, hours later, in production.


class _FakeConnection:
    def __init__(self):
        self.closed = False

    def execute(self, _sql, _params=None):
        if self.closed:
            raise RuntimeError("connection is closed")
        return self

    def close(self):
        self.closed = True


def _pooled(monkeypatch, size=2, connect=None):
    settings = Settings(
        record_db_host="db.example.com", record_db_pool_size=size,
        record_db_connect_timeout=1,
    )
    database = RecordDatabase(settings)
    monkeypatch.setattr(database, "_connect", connect or _FakeConnection)
    return database


def test_a_borrowed_connection_is_returned_to_the_pool(monkeypatch):
    database = _pooled(monkeypatch)
    with database.connection() as first:
        pass
    with database.connection() as second:
        assert second is first, "the pool should hand back the connection it already had"


def test_a_failed_statement_discards_the_connection_and_frees_its_slot(monkeypatch):
    """The slot matters more than the socket: a discarded connection that did
    not give its slot back is capacity the pool can never lend again."""
    database = _pooled(monkeypatch, size=1)
    with pytest.raises(ValueError):
        with database.connection() as connection:
            raise ValueError("statement blew up")
    assert connection.closed
    # The single slot has to be available again, or this blocks and then raises.
    with database.connection() as second:
        assert second is not connection


def test_a_keyboard_interrupt_still_gives_the_slot_back(monkeypatch):
    """`except Exception` would miss this and leak the slot permanently."""
    database = _pooled(monkeypatch, size=1)
    with pytest.raises(KeyboardInterrupt):
        with database.connection():
            raise KeyboardInterrupt
    with database.connection() as second:
        assert second is not None


def test_a_reconnect_that_fails_does_not_burn_the_slot(monkeypatch):
    """The server being down must not cost a slot per attempt -- that is a pool
    that stays dead after the server comes back."""
    database = _pooled(monkeypatch, size=1)
    boom = RecordDatabaseError("server is down")

    def refuse():
        raise boom

    monkeypatch.setattr(database, "_connect", refuse)
    for _ in range(3):
        with pytest.raises(RecordDatabaseError):
            with database.connection():
                pass

    # The server comes back. The pool must lend again.
    monkeypatch.setattr(database, "_connect", _FakeConnection)
    with database.connection() as connection:
        assert connection is not None


def test_a_dead_pooled_connection_is_rebuilt_on_borrow(monkeypatch):
    """The probe. A socket the server dropped is replaced, not handed out."""
    database = _pooled(monkeypatch, size=1)
    with database.connection() as first:
        pass
    first.close()  # the server went away while it sat idle
    with database.connection() as second:
        assert second is not first
        assert not second.closed


def test_a_dead_connection_whose_replacement_also_fails_frees_its_slot(monkeypatch):
    """The overnight-restart path, and the one that wedged the pool permanently.

    A pooled connection fails its probe, is closed, and the reconnect fails too
    because the server is still coming up. The slot the dead connection held has
    to come back, or `_borrow` can never open another one and every later call
    parks on the queue forever -- long after the database is healthy again.
    """
    database = _pooled(monkeypatch, size=1)
    with database.connection() as first:
        pass
    first.close()  # the server restarted while it sat idle

    monkeypatch.setattr(database, "_connect", lambda: (_ for _ in ()).throw(
        RecordDatabaseError("server is still starting")
    ))
    with pytest.raises(RecordDatabaseError):
        with database.connection():
            pass

    # Server is back. Without the slot being freed above, this blocks out.
    monkeypatch.setattr(database, "_connect", _FakeConnection)
    with database.connection() as recovered:
        assert recovered is not first
        assert not recovered.closed


def test_an_exhausted_pool_raises_rather_than_blocking_forever(monkeypatch):
    """An untimed wait parks a threadpool worker for the life of the process."""
    import threading

    database = _pooled(monkeypatch, size=1)
    released = threading.Event()

    with database.connection():
        def second_borrow():
            try:
                with database.connection():
                    pass
            except RecordDatabaseError:
                released.set()

        thread = threading.Thread(target=second_borrow, daemon=True)
        thread.start()
        thread.join(timeout=10)

    assert not thread.is_alive(), "the second borrow never returned -- the pool can hang"
    assert released.is_set(), "an exhausted pool should raise, not block"


# --- which backend actually ran ----------------------------------------------


def test_a_configured_server_is_the_one_the_suite_used(record_db):
    """Guard against a green run that proved nothing.

    `record_db` falls back to SQLite whenever the server cannot be reached, and
    that fallback is deliberate -- it is what keeps the log tests running on a
    laptop. But it means a run with `TEST_RECORD_DB_HOST` set, a typo in the
    password and every PostgreSQL statement unexecuted still reports 532 passed.
    A silent fallback is worse than a failure, so when a server is configured,
    using it is not optional.
    """
    # Resolved exactly as `_test_settings` resolves it -- including out of
    # `.env` -- or this would skip in precisely the configuration it exists to
    # police: a server set up the normal way and a bare `pytest`.
    from tests.conftest import _test_settings

    if _test_settings() is None:
        pytest.skip("No server configured, so the local SQLite backend is the correct one here.")
    assert isinstance(record_db, RecordDatabase), (
        "A record database host is configured, but the suite fell back to the "
        "local SQLite backend -- so none of the PostgreSQL statements under test "
        "were ever sent to a server. Check the credentials and the database name."
    )


# --- no host is a supported configuration, not a crash -----------------------


def test_a_blank_host_falls_back_to_the_local_file():
    """A blank host is no longer "no log": it is the local SQLite one.

    `uzi_image_analysis` may be hosted nowhere yet, and a check that ran,
    answered and was then forgotten is the one outcome the match log exists to
    prevent. The server class still refuses a blank host -- it is a PostgreSQL
    connection and there is nothing to connect to -- but `record_db_enabled`
    counts the path.
    """
    settings = Settings(record_db_host=None, record_db_path="image_data/records.sqlite3")
    assert record_db_enabled(settings) is True
    with pytest.raises(RecordDatabaseError) as exc:
        RecordDatabase(settings)
    assert "RECORD_DB_HOST" in str(exc.value)


def test_blanking_both_is_what_disables_the_logs():
    """The escape hatch is still there; it just takes saying so twice."""
    settings = Settings(record_db_host=None, record_db_path=None)
    assert record_db_enabled(settings) is False

    from app.core.record_db_local import LocalRecordDatabase

    with pytest.raises(RecordDatabaseError) as exc:
        LocalRecordDatabase(settings)
    assert "RECORD_DB_PATH" in str(exc.value)


def test_a_configured_host_wins_over_the_local_file():
    """Setting RECORD_DB_HOST moves the logs to PostgreSQL with no other change."""
    settings = Settings(
        record_db_host="db.example.com",
        record_db_path="image_data/records.sqlite3",
    )
    assert record_db_enabled(settings) is True
    # Constructed, not connected: the class only opens a socket on first use, so
    # this asserts which backend was chosen without needing a server.
    assert isinstance(RecordDatabase(settings), RecordDatabase)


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

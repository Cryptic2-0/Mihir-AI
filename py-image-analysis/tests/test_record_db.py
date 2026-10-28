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
from app.core.comparison_record import COMPARISON_COLUMNS
from app.core.comparison_record import CREATE_TABLE_SQL as COMPARISON_DDL
from app.core.comparison_record import TABLE as COMPARISON_TABLE
from app.core.comparison_record import _INSERT_SQL as COMPARISON_INSERT
from app.core.ingest_queue import CREATE_TABLE_SQL as QUEUE_DDL
from app.core.ingest_queue import QUEUE_COLUMNS
from app.core.ingest_queue import TABLE as QUEUE_TABLE
from app.core.ingest_queue import _INSERT_SQL as QUEUE_INSERT
from app.core.job_store import CREATE_TABLE_SQL as JOB_DDL
from app.core.decoy_crm import CREATE_TABLE_SQL as DECOY_CRM_DDL
from app.core.decoy_crm import TABLE as DECOY_CRM_TABLE
from app.core.decoy_presets import CREATE_EMPLOYEES_SQL as DECOY_EMPLOYEES_DDL
from app.core.decoy_presets import CREATE_IHBS_SQL as DECOY_IHBS_DDL
from app.core.decoy_presets import EMPLOYEE_TABLE as DECOY_EMPLOYEES_TABLE
from app.core.decoy_presets import IHB_TABLE as DECOY_IHBS_TABLE
from app.core.job_store import TABLE as JOB_TABLE
from app.core.feeder import CREATE_TABLE_SQL as FEED_DDL
from app.core.feeder import FEED_TABLE
from app.core.feeder import SWITCH_TABLE as FEED_SWITCH_TABLE
from app.core.feeder import SWITCH_TABLE_SQL as FEED_SWITCH_DDL
from app.core.queue_lease import CREATE_TABLE_SQL as LEASE_DDL
from app.core.queue_lease import TABLE as LEASE_TABLE
from app.core.image_project import CREATE_TABLE_SQL as IMAGE_PROJECT_DDL
from app.core.image_project import TABLE as IMAGE_PROJECT_TABLE
from app.core.print_record import CREATE_TABLE_SQL as PRINT_DDL
from app.core.print_record import TABLE as PRINT_TABLE
from app.core.stage_draft import CREATE_DEFINITIONS_SQL as STAGE_DRAFT_DEFS_DDL
from app.core.stage_draft import CREATE_TABLE_SQL as STAGE_DRAFT_DDL
from app.core.stage_draft import DEFINITIONS_TABLE as STAGE_DRAFT_DEFS_TABLE
from app.core.stage_draft import TABLE as STAGE_DRAFT_TABLE
from app.core.stage_ladder import CREATE_TABLE_SQL as STAGE_REGISTRY_DDL
from app.core.stage_ladder import TABLE as STAGE_REGISTRY_TABLE
from app.core.stage_prompt import CREATE_TABLE_SQL as STAGE_PROMPT_DDL
from app.core.stage_prompt import TABLE as STAGE_PROMPT_TABLE
from app.core.intake_challenge import CREATE_TABLE_SQL as CHALLENGE_DDL
from app.core.intake_challenge import TABLE as CHALLENGE_TABLE
from app.core.intake_photo import CREATE_TABLE_SQL as PHOTO_DDL
from app.core.intake_photo import TABLE as PHOTO_TABLE
from app.core.intake_record import CREATE_TABLE_SQL as INTAKE_DDL
from app.core.intake_record import INTAKE_COLUMNS
from app.core.intake_record import TABLE as INTAKE_TABLE
from app.core.intake_record import _INSERT_SQL as INTAKE_INSERT
from app.core.match_record import CREATE_TABLE_SQL as MATCH_DDL
from app.core.match_record import MATCH_COLUMNS
from app.core.match_record import TABLE as MATCH_TABLE
from app.core.match_record import _INSERT_SQL as MATCH_INSERT
from app.core.match_record import MatchRecordStore
from app.core.pipeline_record import CREATE_TABLE_SQL as PIPELINE_DDL
from app.core.pipeline_record import TABLE as PIPELINE_TABLE
from app.core.record_db import RecordDatabase, RecordDatabaseError, record_db_enabled
from app.core.review_record import CREATE_TABLE_SQL as REVIEW_DDL
from app.core.review_record import TABLE as REVIEW_TABLE
from app.core.scene_record import CREATE_TABLE_SQL as SCENE_DDL
from app.core.workflow_record import CREATE_TABLE_SQL as WORKFLOW_DDL
from app.core.workflow_record import TABLE as WORKFLOW_TABLE
from app.core.scene_record import SCENE_COLUMNS
from app.core.scene_record import TABLE as SCENE_TABLE
from app.core.scene_record import _INSERT_SQL as SCENE_INSERT
from app.core.url_record import CREATE_TABLE_SQL as URL_DDL
from app.core.url_record import TABLE as URL_TABLE
from app.core.url_record import URL_COLUMNS
from app.core.url_record import _INSERT_SQL as URL_INSERT
from app.core.url_record import UrlRecordStore
from app.core.vector_store_pg import CREATE_TABLE_SQL as VECTOR_DDL
from app.core.vector_store_pg import TABLE as VECTOR_TABLE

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
    [
        (URL_TABLE, URL_DDL),
        (MATCH_TABLE, MATCH_DDL),
        (SCENE_TABLE, SCENE_DDL),
        (VECTOR_TABLE, VECTOR_DDL),
        (COMPARISON_TABLE, COMPARISON_DDL),
        (INTAKE_TABLE, INTAKE_DDL),
        (CHALLENGE_TABLE, CHALLENGE_DDL),
        # Registered late, and its absence was a real bug rather than an
        # oversight of coverage: the migration created `image_intake_thumbs`
        # -- a table nothing has read since `intake_thumb.py` became
        # `intake_photo.py` -- while the application created and used
        # `image_intake_photos`. A fresh admin install got both, and one was
        # dead. This entry is what stops that happening twice.
        (PHOTO_TABLE, PHOTO_DDL),
        (QUEUE_TABLE, QUEUE_DDL),
        # The Decoy screen's two lists, registered the day they were written.
        (DECOY_IHBS_TABLE, DECOY_IHBS_DDL),
        (DECOY_EMPLOYEES_TABLE, DECOY_EMPLOYEES_DDL),
        # And the decoys it files into the CRM itself.
        (DECOY_CRM_TABLE, DECOY_CRM_DDL),
        # Gate 4's queue and the cursor over the whole pipeline. Registered here
        # the day they were written rather than the day they first drifted: both
        # are created by `ensure_table` on first access from the application AND
        # by the admin running `scripts/postgres_init.sql`, and nothing but this
        # test keeps the two copies equal. `image_pipeline` is the worse of the
        # two to get wrong, because it is the one table the application UPDATEs
        # -- a column present in one copy and absent in the other is a write that
        # fails at 3am, and this row is a cursor nobody would notice had stopped
        # moving.
        (REVIEW_TABLE, REVIEW_DDL),
        (PIPELINE_TABLE, PIPELINE_DDL),
        # The published stage definitions. Imported here since the day the table
        # was written and parametrized only later, which meant the one table
        # whose whole purpose is to keep history had its two DDL copies
        # unchecked. A column present in one and absent in the other is a
        # published version that a fresh admin install cannot store.
        (STAGE_PROMPT_TABLE, STAGE_PROMPT_DDL),
        (STAGE_DRAFT_TABLE, STAGE_DRAFT_DDL),
        # The stage registry. Every published ladder cites its ids, so a column
        # one copy has and the other lacks is a stage edit a fresh install
        # cannot store.
        (STAGE_REGISTRY_TABLE, STAGE_REGISTRY_DDL),
        # What a draft proposes, per stage: the relation between a saved draft and
        # the stage rows.
        (STAGE_DRAFT_DEFS_TABLE, STAGE_DRAFT_DEFS_DDL),
        # Which CRM site each photograph is of. Three indexes, and the
        # `basis` one is load-bearing: a screen that wants only the
        # ground-matched mappings filters on it.
        (IMAGE_PROJECT_TABLE, IMAGE_PROJECT_DDL),
        # The near-copy check's hash and thumbnail per photograph.
        (PRINT_TABLE, PRINT_DDL),
        # The step queues' work list.
        (JOB_TABLE, JOB_DDL),
        # The feeder's place in each source.
        (FEED_TABLE, FEED_DDL),
        # Whether the feeder reads at all: the console's Start and Stop.
        (FEED_SWITCH_TABLE, FEED_SWITCH_DDL),
        # Which process works the step queues.
        (LEASE_TABLE, LEASE_DDL),
    ],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE, VECTOR_TABLE, COMPARISON_TABLE,
         INTAKE_TABLE, CHALLENGE_TABLE, PHOTO_TABLE, QUEUE_TABLE, DECOY_IHBS_TABLE, DECOY_EMPLOYEES_TABLE, DECOY_CRM_TABLE, REVIEW_TABLE,
         PIPELINE_TABLE, STAGE_PROMPT_TABLE, STAGE_DRAFT_TABLE, STAGE_REGISTRY_TABLE,
         STAGE_DRAFT_DEFS_TABLE, IMAGE_PROJECT_TABLE, PRINT_TABLE, JOB_TABLE, FEED_TABLE,
         FEED_SWITCH_TABLE, LEASE_TABLE],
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
    [
        (URL_TABLE, URL_DDL),
        (MATCH_TABLE, MATCH_DDL),
        (SCENE_TABLE, SCENE_DDL),
        (VECTOR_TABLE, VECTOR_DDL),
        (COMPARISON_TABLE, COMPARISON_DDL),
        (INTAKE_TABLE, INTAKE_DDL),
        (WORKFLOW_TABLE, WORKFLOW_DDL),
        (CHALLENGE_TABLE, CHALLENGE_DDL),
        # Registered late, and its absence was a real bug rather than an
        # oversight of coverage: the migration created `image_intake_thumbs`
        # -- a table nothing has read since `intake_thumb.py` became
        # `intake_photo.py` -- while the application created and used
        # `image_intake_photos`. A fresh admin install got both, and one was
        # dead. This entry is what stops that happening twice.
        (PHOTO_TABLE, PHOTO_DDL),
        (QUEUE_TABLE, QUEUE_DDL),
        # The Decoy screen's two lists, registered the day they were written.
        (DECOY_IHBS_TABLE, DECOY_IHBS_DDL),
        (DECOY_EMPLOYEES_TABLE, DECOY_EMPLOYEES_DDL),
        # And the decoys it files into the CRM itself.
        (DECOY_CRM_TABLE, DECOY_CRM_DDL),
        # Three indexes each, and each set is the three ways its table is read:
        # for `image_reviews` the open queue in its wait order, the log
        # newest-first, and the join back from a verdict screen; for
        # `image_pipeline` the funnel and the stuck filter, the dealer, and the
        # plain log order. An index declared in one copy and not the other is a
        # sequential scan nobody has noticed yet, on the two tables every new
        # screen reads on every page load.
        (REVIEW_TABLE, REVIEW_DDL),
        (PIPELINE_TABLE, PIPELINE_DDL),
        # One index, on `active`, and it is the one every photograph read goes
        # through: `active_body()` runs on the prompt path.
        (STAGE_PROMPT_TABLE, STAGE_PROMPT_DDL),
        (STAGE_DRAFT_TABLE, STAGE_DRAFT_DDL),
        # Which CRM site each photograph is of. Three indexes, and the
        # `basis` one is load-bearing: a screen that wants only the
        # ground-matched mappings filters on it.
        (IMAGE_PROJECT_TABLE, IMAGE_PROJECT_DDL),
        # None beyond the key, in both copies: see the migration's note on why.
        (PRINT_TABLE, PRINT_DDL),
        # The claim index; the partial unique index is compared on its own below,
        # because `_indexes` reads plain CREATE INDEX statements only.
        (JOB_TABLE, JOB_DDL),
    ],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE, VECTOR_TABLE, COMPARISON_TABLE,
         INTAKE_TABLE, WORKFLOW_TABLE, CHALLENGE_TABLE, PHOTO_TABLE, QUEUE_TABLE, DECOY_IHBS_TABLE, DECOY_EMPLOYEES_TABLE, DECOY_CRM_TABLE,
         REVIEW_TABLE, PIPELINE_TABLE, STAGE_PROMPT_TABLE, STAGE_DRAFT_TABLE, IMAGE_PROJECT_TABLE,
         PRINT_TABLE, JOB_TABLE],
)
def test_the_migration_and_the_module_declare_the_same_indexes(table, module_ddl, migration_sql):
    """PostgreSQL declares them outside the table, so they drift separately."""
    assert _indexes(migration_sql).get(table) == _indexes(module_ddl).get(table)


def test_the_pending_job_index_is_the_same_in_both_copies(migration_sql):
    """The partial unique index is what makes adding a pending visit a no-op."""

    def pending(sql):
        found = re.search(
            r"CREATE UNIQUE INDEX IF NOT EXISTS\s+pipeline_jobs_pending\s+ON[^;]*;", sql
        )
        assert found, "pipeline_jobs_pending is missing"
        return re.sub(r"\s+", " ", found.group(0))

    assert pending(migration_sql) == pending(JOB_DDL)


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


def test_the_comparison_insert_binds_one_placeholder_per_column():
    """Its own test, because it is the one log with TWO columns left out of the
    update: `comparison_id` cannot change without being a different row, and
    `first_saved_at` is deliberately not overwritten so a pair re-checked in
    August still shows when somebody first looked at it in June."""
    assert COMPARISON_INSERT.count("%s") == len(COMPARISON_COLUMNS)
    assert COMPARISON_INSERT.count("= EXCLUDED.") == len(COMPARISON_COLUMNS) - 2
    for held in ("comparison_id", "first_saved_at"):
        assert f"{held} = EXCLUDED.{held}" not in COMPARISON_INSERT
    assert "ON CONFLICT (comparison_id) DO UPDATE SET" in COMPARISON_INSERT


def test_the_intake_insert_binds_one_placeholder_per_column():
    """Its own test, because it is the one log that never updates.

    The intake log is append-only: a photograph checked twice is two rows,
    because the fact worth keeping is that it was checked twice. So the conflict
    clause is DO NOTHING and there is no update list to count -- a collision is
    the identical check at the identical instant, which is a double submission
    rather than a new event.
    """
    assert INTAKE_INSERT.count("%s") == len(INTAKE_COLUMNS)
    assert "ON CONFLICT (intake_id) DO NOTHING" in INTAKE_INSERT
    assert "EXCLUDED." not in INTAKE_INSERT


def test_the_queue_insert_binds_one_placeholder_per_column():
    """Its own test, because the queue's conflict clause is a state machine.

    Every other log here upserts with a flat `column = EXCLUDED.column`, so the
    generic test above counts those and is done. `image_ingest_queue` cannot:
    its `PRIMARY KEY (image_id)` means one row per photograph for ever, so the
    upsert is the only door back into the line and its `SET` has to decline as
    often as it writes. What is asserted is therefore the arity -- a column added
    to `QUEUE_COLUMNS` without a placeholder is the same silent off-by-one this
    file exists to catch -- and then the three decisions the statement makes
    inside the database rather than in Python, each of which is a photograph
    lost or paid for twice if it is wrong:

      * every column but the key is refreshed, so a column added to the table and
        forgotten in the `SET` would be written once on the insert and then never
        again by any resubmission;
      * `image_id` is never assigned, because a row keyed on a different hash is
        a different photograph and not an update to this one;
      * the `WHERE` admits only `waiting` and `error`. That single clause is what
        stops a resubmission resetting a row a worker is mid-embed on, and what
        stops a photograph already in the corpus being re-bought at $0.002828.
        Read-then-decide-then-write in Python loses exactly that race and loses
        it in the expensive direction, so the guard has to be in the statement.
    """
    assert QUEUE_INSERT.count("%s") == len(QUEUE_COLUMNS)
    assert f"ON CONFLICT ({QUEUE_COLUMNS[0]}) DO UPDATE SET" in QUEUE_INSERT
    for column in QUEUE_COLUMNS[1:]:
        assert f"{column} = " in QUEUE_INSERT, f"a resubmission never refreshes {column}"
    assert f"{QUEUE_COLUMNS[0]} = EXCLUDED." not in QUEUE_INSERT
    assert f"WHERE {QUEUE_TABLE}.state IN ('waiting', 'error')" in QUEUE_INSERT
    # The row is read back out of the same statement, so the caller is told what
    # the database decided rather than what it asked for.
    assert QUEUE_INSERT.rstrip().endswith("RETURNING *")


def test_the_intake_table_carries_every_field_the_questionnaire_asks():
    """A field added to `intake_model.FIELDS` has to become a column here, or the
    answer behind a verdict stops being recoverable and the rules stop being
    re-fittable."""
    from app.core.intake_model import FIELDS

    missing = [spec["name"] for spec in FIELDS if spec["name"] not in INTAKE_COLUMNS]
    assert not missing, f"image_intake has no column for {missing}"


def test_the_comparison_table_carries_every_layer_three_field():
    """A field added to `verdict_model.FIELDS` has to become a column here.

    The columns are generated from that list, so this asserts the generation ran
    rather than the list being right -- which is what would break if somebody
    ever wrote `COMPARISON_COLUMNS` out by hand again.
    """
    from app.core.verdict_model import VERDICT_FIELDS

    missing = [name for name in VERDICT_FIELDS if name not in COMPARISON_COLUMNS]
    assert not missing, f"{missing} is answered by layer three and stored nowhere"


def test_the_layer_three_names_never_collide_with_the_questionnaire():
    """"What the picture showed" and "what we concluded" must stay distinct.

    Both readings travel together -- both go into the dossier, both end up on a
    row -- and one shared name is how `construction_stage` (observed) gets
    confused for `stage` (decided) in a report nobody can then unpick.
    """
    from app.core.image_fields import MODEL_FIELDS
    from app.core.verdict_model import VERDICT_FIELDS

    assert not set(MODEL_FIELDS) & set(VERDICT_FIELDS)


@pytest.mark.parametrize(
    "columns",
    [URL_COLUMNS, MATCH_COLUMNS, SCENE_COLUMNS, COMPARISON_COLUMNS],
    ids=[URL_TABLE, MATCH_TABLE, SCENE_TABLE, COMPARISON_TABLE],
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
# These replace `_connect` rather than requiring a server, and assert the
# accounting -- which is where every one of the pool's bugs lives, because a
# leaked slot only shows up as a hang, hours later, in production.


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


class _SlowSlots:
    """The pool's semaphore, with a wait of `seconds` on a fake clock per acquire."""

    def __init__(self, real, now, seconds):
        self.real, self.now, self.seconds = real, now, seconds

    def acquire(self, timeout=None):
        self.now[0] += self.seconds
        return self.real.acquire(timeout=timeout)

    def release(self):
        self.real.release()


def test_a_long_wait_for_a_pooled_connection_is_logged(monkeypatch, caplog):
    """Nothing recorded a stall: a borrow that waited over a second says the pool is short."""
    import logging

    database = _pooled(monkeypatch, size=1)
    now = [100.0]
    database._clock = lambda: now[0]
    database._slots = _SlowSlots(database._slots, now, 1.5)

    with caplog.at_level(logging.WARNING, logger="app.core.record_db"):
        with database.connection():
            pass

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "1.5" in warnings[0]


def test_slow_borrows_are_logged_at_most_once_a_minute(monkeypatch, caplog):
    import logging

    database = _pooled(monkeypatch, size=1)
    now = [100.0]
    database._clock = lambda: now[0]
    database._slots = _SlowSlots(database._slots, now, 1.5)

    with caplog.at_level(logging.WARNING, logger="app.core.record_db"):
        for _ in range(3):     # 1.5 s apart: one line, two held back
            with database.connection():
                pass
        now[0] += 60
        with database.connection():
            pass

    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 2
    assert "2 more" in lines[1]


def test_a_quick_borrow_is_not_logged(monkeypatch, caplog):
    import logging

    database = _pooled(monkeypatch, size=1)
    now = [100.0]
    database._clock = lambda: now[0]
    database._slots = _SlowSlots(database._slots, now, 0.2)

    with caplog.at_level(logging.WARNING, logger="app.core.record_db"):
        with database.connection():
            pass

    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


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

    A run with `TEST_RECORD_DB_HOST` set, a typo in the password and every
    PostgreSQL statement unexecuted must not report 532 passed: `record_db`
    yields None when the server cannot be reached, and the log tests then skip
    rather than assert against nothing. When a server IS configured, actually
    using it is not optional.
    """
    # Resolved exactly as `_test_settings` resolves it -- including out of
    # `.env` -- or this would skip in precisely the configuration it exists to
    # police: a server set up the normal way and a bare `pytest`.
    from tests.conftest import _test_settings

    if _test_settings() is None:
        pytest.skip("No record database server configured.")
    assert isinstance(record_db, RecordDatabase), (
        "A record database host is configured, but the suite did not connect to "
        "it -- so none of the PostgreSQL statements under test were ever sent to "
        "a server. Check the credentials and the database name."
    )


# --- a blank host raises rather than eating writes ---------------------------


def _settings(**overrides):
    """`Settings` with the record host forced to whatever a test needs.

    `model_copy` rather than the constructor, because `Settings` refuses a blank
    `RECORD_DB_HOST` outright now that the vectors live in that database -- and
    the tests below are about what `app/core/record_db.py` does when it is
    handed one anyway, not about the validator. That validator has its own test,
    in tests/test_vector_store_pg.py.
    """
    return Settings(_env_file=None, gemini_api_key="k", record_db_host="db.example.com").model_copy(
        update=overrides
    )


def test_a_blank_host_is_refused_rather_than_answered():
    """PostgreSQL or nothing. There is no local file behind a blank host.

    The SQLite fallback that used to answer here is gone: a second SQL dialect
    is a second schema to keep in step. This module is the last line rather than
    the first -- `Settings` now refuses a blank host at startup, because the
    vectors live here too -- and it still has to raise rather than hand back a
    store that accepts writes and drops them.
    """
    settings = _settings(record_db_host=None)
    assert record_db_enabled(settings) is False
    with pytest.raises(RecordDatabaseError) as exc:
        RecordDatabase(settings)
    assert "RECORD_DB_HOST" in str(exc.value)


def test_the_suite_never_reaches_the_configured_database(record_db):
    """`.env` names the live stage database, and on 26 October a verdict test wrote a
    row into its `submission_verdicts` and re-keyed its `image_reviews` through the
    global accessor. Under pytest that accessor is the test schema, always."""
    from app.core.record_db import get_record_db

    if record_db is None:
        with pytest.raises(RecordDatabaseError):
            get_record_db().select("SELECT 1", ())
        return
    settings = get_record_db().settings
    assert settings.record_db_schema.endswith("_test") or settings.record_db_name.endswith("_test")


def test_get_record_db_refuses_a_blank_host(monkeypatch):
    """And the accessor raises rather than handing back a store that eats writes."""
    from app.core import record_db as record_db_module

    monkeypatch.setattr(
        record_db_module, "get_settings", lambda: _settings(record_db_host=None)
    )
    record_db_module.reset_record_db()
    try:
        with pytest.raises(RecordDatabaseError) as exc:
            record_db_module.get_record_db()
        assert "RECORD_DB_HOST" in str(exc.value)
    finally:
        record_db_module.reset_record_db()


def test_a_configured_host_is_a_postgresql_store():
    """Setting RECORD_DB_HOST is the whole of turning the logs on."""
    settings = _settings()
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


# --- schema work that needs more than IF NOT EXISTS, once per process ---------


def test_setup_run_once_is_not_run_again_and_its_answer_is_kept(monkeypatch):
    """Every /compare builds a vector store, and the pgvector column check takes the
    table's strongest lock even when the column is there: once per process."""
    database = _pooled(monkeypatch)
    calls = []

    def setup():
        calls.append(1)
        return None   # "no pgvector here" is an answer too

    assert database.ensure_once("probe", setup) is None
    assert database.ensure_once("probe", setup) is None
    assert len(calls) == 1


def test_setup_that_raised_is_tried_again(monkeypatch):
    """A dropped connection must not leave the process scanning until it restarts."""
    from app.core.record_db import RecordDatabaseError

    database = _pooled(monkeypatch)

    def gone():
        raise RecordDatabaseError("the server went away")

    with pytest.raises(RecordDatabaseError):
        database.ensure_once("probe", gone)
    assert database.ensure_once("probe", lambda: "public") == "public"


def test_forgetting_the_schema_runs_setup_again(monkeypatch):
    """A test that drops a table forgets it; what was set up on it goes too."""
    database = _pooled(monkeypatch)
    calls = []
    database.ensure_once("probe", lambda: calls.append(1))
    database.forget_schema()
    database.ensure_once("probe", lambda: calls.append(1))
    assert len(calls) == 2


# --- a schema keeps the suite out of the live tables -------------------------


def test_a_schema_setting_puts_tables_in_that_schema(record_db):
    """`record_db_schema` is a search_path on the connection, nothing more.

    The free suite empties every table it touches, so it runs in `uzi_test`
    inside the real database. If the option were ignored, `CREATE TABLE` would
    land in `public` beside the live tables -- which is what this pins.
    """
    if record_db is None:
        pytest.skip("No record database server configured.")
    # The suite's own test schema, never `public`: no statement here touches it.
    schema = record_db.settings.record_db_schema
    if not schema:
        pytest.skip("The suite runs in a `_test` database, not a `_test` schema.")
    table = "schema_probe_test"
    probe_ddl = f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY)"
    # A fresh handle: the suite's own is already pointed at the test schema, and
    # this has to show the setting alone is what decides.
    database = RecordDatabase(record_db.settings.model_copy(update={"record_db_schema": schema}))
    try:
        database.ensure_table(table, probe_ddl)
        found = [
            row["table_schema"]
            for row in database.select(
                "SELECT table_schema FROM information_schema.tables WHERE table_name = %s", (table,)
            )
        ]
        # Had the setting been ignored, the table would be in `public` and listed here.
        assert found == [schema]
    finally:
        database.execute(f"DROP TABLE IF EXISTS {schema}.{table}")
        database.close()

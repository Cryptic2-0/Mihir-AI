"""The record schema as a JSON description, and the schema the old code built.

    python scripts/schema_snapshot.py --describe record   # read-only, the configured schema
    python scripts/schema_snapshot.py --describe stage    # the stage database's, if separate
    python scripts/schema_snapshot.py --capture           # (re)write the two fixtures below

**`--describe`** prints, for every table in the configured schema, its columns
(name, type, nullability, default), its indexes (`pg_indexes.indexdef`) and its
constraints (primary key included), as sorted JSON. It opens a bare connection
with `default_transaction_read_only=on` and runs SELECTs on `pg_catalog` only, so
it creates nothing and can be pointed at the live schema to compare it with the
baseline migration: describe live, describe a schema built by
`migrations/record/0001_baseline.sql`, and diff the two.

**`--capture`** built a throwaway `_test` schema the way the code before numbered
migrations did -- every store's `db` property, every `ensure_table` path -- and
wrote two fixtures:

* `tests/fixtures/schema_before_migrations.json`, the description of that schema,
  which `tests/test_migrations.py` holds the baseline migration to;
* `tests/fixtures/schema_before_migrations.sql`, every DDL statement the old code
  ran, in order, so the tests can build "a schema at today's shape" (`build_old_way`)
  after the code that ran them is gone.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
SNAPSHOT_JSON = FIXTURES / "schema_before_migrations.json"
SNAPSHOT_SQL = FIXTURES / "schema_before_migrations.sql"

# The migration runner's own table: not part of the schema being compared.
IGNORED_TABLES = ("schema_migrations",)

_COLUMNS_SQL = """
SELECT c.relname AS table_name, a.attname AS column_name,
       format_type(a.atttypid, a.atttypmod) AS data_type,
       NOT a.attnotnull AS nullable,
       pg_get_expr(d.adbin, d.adrelid) AS column_default
  FROM pg_catalog.pg_class c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
  LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
 WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
"""

_INDEXES_SQL = """
SELECT tablename AS table_name, indexname AS index_name, indexdef
  FROM pg_catalog.pg_indexes WHERE schemaname = %s
"""

# NOT NULL constraints (contype 'n', listed since PostgreSQL 18) are left out:
# nullability is in the columns, and their generated names differ by history.
_CONSTRAINTS_SQL = """
SELECT c.relname AS table_name, k.conname AS constraint_name, k.contype AS kind,
       pg_catalog.pg_get_constraintdef(k.oid) AS definition
  FROM pg_catalog.pg_constraint k
  JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = %s AND k.contype IN ('p', 'u', 'f', 'c', 'x')
"""


def _unqualified(text: Any, schema: str) -> Any:
    """Drop the schema's own name from a definition, so two schemas compare."""
    if not isinstance(text, str):
        return text
    return text.replace(f"{schema}.", "").replace(f'"{schema}".', "")


def describe(connection, schema: str) -> Dict[str, Any]:
    """Every table in `schema`: columns, indexes and constraints. SELECTs only.

    `connection` is a psycopg connection with dict rows. Its search path is set to
    the schema and then `public` for the duration, so a type or a default prints
    the same way whichever schema it was read from.
    """
    tables: Dict[str, Dict[str, Any]] = {}

    def table(name: str) -> Dict[str, Any]:
        return tables.setdefault(name, {"columns": {}, "indexes": {}, "constraints": {},
                                        "primary_key": None})

    previous = connection.execute("SELECT current_setting('search_path') AS path").fetchone()["path"]
    connection.execute("SELECT set_config('search_path', %s, false)",
                       (f'"{schema}", public' if schema != "public" else "public",))
    try:
        for row in connection.execute(_COLUMNS_SQL, (schema,)).fetchall():
            if row["table_name"] in IGNORED_TABLES:
                continue
            table(row["table_name"])["columns"][row["column_name"]] = {
                "type": _unqualified(row["data_type"], schema),
                "nullable": bool(row["nullable"]),
                "default": _unqualified(row["column_default"], schema),
            }
        for row in connection.execute(_INDEXES_SQL, (schema,)).fetchall():
            if row["table_name"] in IGNORED_TABLES:
                continue
            table(row["table_name"])["indexes"][row["index_name"]] = _unqualified(row["indexdef"], schema)
        for row in connection.execute(_CONSTRAINTS_SQL, (schema,)).fetchall():
            if row["table_name"] in IGNORED_TABLES:
                continue
            definition = _unqualified(row["definition"], schema)
            entry = table(row["table_name"])
            entry["constraints"][row["constraint_name"]] = definition
            if row["kind"] == "p":
                entry["primary_key"] = definition
    finally:
        connection.execute("SELECT set_config('search_path', %s, false)", (previous,))
    return {"tables": {name: tables[name] for name in sorted(tables)}}


def diff(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    """Every difference between two descriptions, one line each. Empty when equal."""
    lines: List[str] = []
    old, new = before.get("tables", {}), after.get("tables", {})
    for name in sorted(set(old) | set(new)):
        if name not in new:
            lines.append(f"table {name}: missing")
            continue
        if name not in old:
            lines.append(f"table {name}: extra")
            continue
        for part in ("columns", "indexes", "constraints"):
            a, b = old[name].get(part) or {}, new[name].get(part) or {}
            for key in sorted(set(a) | set(b)):
                if a.get(key) != b.get(key):
                    lines.append(f"{name}.{part}.{key}: {a.get(key)!r} -> {b.get(key)!r}")
        if old[name].get("primary_key") != new[name].get("primary_key"):
            lines.append(f"{name}.primary_key: {old[name].get('primary_key')!r} -> "
                         f"{new[name].get('primary_key')!r}")
    return lines


def dumps(description: Dict[str, Any]) -> str:
    return json.dumps(description, indent=2, sort_keys=True) + "\n"


# --- a schema at today's shape ----------------------------------------------


def old_way_statements() -> List[str]:
    """The DDL the code before numbered migrations ran on an empty schema, in order."""
    text = SNAPSHOT_SQL.read_text(encoding="utf-8")
    return [chunk.strip() for chunk in text.split("\n;\n") if chunk.strip()
            and not all(line.startswith("--") for line in chunk.strip().splitlines())]


def build_old_way(db) -> None:
    """Build a schema the way the old code did, by replaying what it ran."""
    with db.connection() as connection:
        for statement in old_way_statements():
            connection.execute(statement)


# --- --describe ---------------------------------------------------------------


def _connect(which: str):
    """A read-only bare connection to the configured record or stage database."""
    import psycopg
    from psycopg.rows import dict_row

    sys.path.insert(0, str(ROOT))
    from app.config import get_settings

    settings = get_settings()
    prefix = "record_db" if which == "record" else "stage_db"
    host = getattr(settings, f"{prefix}_host")
    if not host:
        raise SystemExit(f"{prefix.upper()}_HOST is not set")
    extra = {}
    sslmode = (settings.record_db_sslmode or "").strip()
    if sslmode:
        extra["sslmode"] = sslmode
    connection = psycopg.connect(
        host=host, port=int(getattr(settings, f"{prefix}_port")),
        user=getattr(settings, f"{prefix}_user"), password=getattr(settings, f"{prefix}_password"),
        dbname=getattr(settings, f"{prefix}_name"),
        connect_timeout=int(settings.record_db_connect_timeout),
        options="-c default_transaction_read_only=on -c statement_timeout=60000",
        row_factory=dict_row, autocommit=True, **extra)
    schema = (getattr(settings, f"{prefix}_schema") or "").strip()
    if not schema:
        schema = connection.execute("SELECT current_schema() AS s").fetchone()["s"] or "public"
    return connection, schema


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--describe", choices=("record", "stage"),
                       help="print the configured schema as JSON; read-only")
    group.add_argument("--capture", action="store_true",
                       help="build a _test schema the old way and rewrite the fixtures")
    parser.add_argument("--schema", help="describe this schema instead of the configured one")
    args = parser.parse_args(argv)
    if args.capture:
        return _capture()
    connection, schema = _connect(args.describe)
    try:
        sys.stdout.write(dumps(describe(connection, args.schema or schema)))
    finally:
        connection.close()
    return 0


# --- --capture (needs the code from before numbered migrations) --------------


def _capture() -> int:  # pragma: no cover - run once, by hand, before the ensure paths went
    os.environ["UZI_TEST_SUITE"] = "1"      # db_guard: `_test` targets only
    os.environ["CONFIG_FROM_ENV"] = "true"
    sys.path.insert(0, str(ROOT))
    import psycopg
    import psycopg.sql

    from app.config import get_settings
    from app.core.record_db import RecordDatabase
    from app.core.stage_db import StageDatabase

    schema = os.environ.get("SNAPSHOT_SCHEMA", "uzi_snapshot_test")
    assert schema.endswith("_test"), schema
    settings = get_settings().model_copy(update={
        "record_db_schema": schema, "stage_db_schema": schema,
        "stage_db_host": get_settings().record_db_host,
        "stage_db_name": get_settings().record_db_name, "record_db_pool_size": 2})
    bare = psycopg.connect(host=settings.record_db_host, port=int(settings.record_db_port),
                           user=settings.record_db_user, password=settings.record_db_password,
                           dbname=settings.record_db_name, autocommit=True)
    name = psycopg.sql.Identifier(schema)
    bare.execute(psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(name))
    bare.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(name))
    db, stage = RecordDatabase(settings), StageDatabase(settings)
    ran: List[str] = []
    _record_ddl(db, ran)
    _record_ddl(stage, ran)
    try:
        _build_today(db, stage)
        from psycopg.rows import dict_row

        with psycopg.connect(host=settings.record_db_host, port=int(settings.record_db_port),
                             user=settings.record_db_user, password=settings.record_db_password,
                             dbname=settings.record_db_name, autocommit=True,
                             row_factory=dict_row) as reader:
            description = describe(reader, schema)
    finally:
        db.close()
        stage.close()
        bare.execute(psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(name))
        bare.close()
    FIXTURES.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_JSON.write_text(dumps(description), encoding="utf-8", newline="\n")
    header = ("-- Every DDL statement the code before numbered migrations ran on an empty\n"
              "-- schema, in order. Written by `scripts/schema_snapshot.py --capture`;\n"
              "-- replayed by `build_old_way` to make a schema at today's shape.\n")
    SNAPSHOT_SQL.write_text(header + "".join(f"{statement.strip()}\n;\n" for statement in ran),
                            encoding="utf-8", newline="\n")
    print(f"{len(description['tables'])} tables, {len(ran)} statements")
    return 0


def _is_ddl(sql: str) -> bool:
    head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
    return head in ("CREATE", "ALTER", "DROP", "COMMENT")


def _record_ddl(database, ran: List[str]) -> None:
    """Note every DDL statement `database` runs, through `execute` or a transaction."""
    from contextlib import contextmanager

    execute, transaction = database.execute, database.transaction

    def noting_execute(sql, params=()):
        if _is_ddl(sql):
            assert not params, sql
            ran.append(sql)
        return execute(sql, params)

    class _Noting:
        def __init__(self, cursor):
            self._cursor = cursor

        def execute(self, sql, params=None):
            if _is_ddl(sql):
                assert not params, sql
                ran.append(sql)
            return self._cursor.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._cursor, name)

    @contextmanager
    def noting_transaction():
        with transaction() as cursor:
            yield _Noting(cursor)

    database.execute = noting_execute
    database.transaction = noting_transaction


def _build_today(db, stage) -> None:
    """Every store's `db` property and every other `ensure_table` path, as the old code ran them."""
    from app.config import get_settings
    from app.core import stage_ladder
    from app.core.approval_record import ApprovalRecordStore
    from app.core.auto_watch_record import AutoRunRecordStore
    from app.core.comparison_record import ComparisonRecordStore
    from app.core.crm_directory import CrmDirectory
    from app.core.decoy_crm import DecoyCrmStore
    from app.core.decoy_db import DecoyStore
    from app.core.decoy_presets import DecoyEmployeeStore, DecoyIhbStore
    from app.core.feeder import FeedStore
    from app.core.floor_stage_record import FloorReadingStore, ProjectFloorStore
    from app.core.image_project import ImageProjectStore
    from app.core.ingest_queue import IngestQueueStore
    from app.core.intake_challenge import IntakeChallengeStore
    from app.core.intake_photo import IntakePhotoStore
    from app.core.intake_record import IntakeRecordStore
    from app.core.job_store import JobStore
    from app.core.match_record import MatchRecordStore
    from app.core.pipeline_record import PipelineStore
    from app.core.print_record import PrintRecordStore
    from app.core.queue_lease import QueueLease
    from app.core.review_record import ReviewStore
    from app.core.scene_record import SceneRecordStore
    from app.core.stage_draft import StageDraftStore
    from app.core.stage_prompt import StagePromptStore
    from app.core.submission_verdict import SubmissionVerdictStore
    from app.core.tamper_record import TamperRecordStore
    from app.core.url_record import UrlRecordStore
    from app.core.vector_store_pg import PgVectorStore
    from app.core.verdict_record import VerdictRecordStore
    from app.core.verdict_rule_store import VerdictRuleStore
    from app.core.visit_index import VisitIndex
    from app.core.workflow_record import WorkflowStore

    for store in (
        UrlRecordStore(db), MatchRecordStore(db), SceneRecordStore(db), IntakeRecordStore(db),
        PgVectorStore(namespace="", database=db, settings=get_settings()),
        ComparisonRecordStore(db), ApprovalRecordStore(db), AutoRunRecordStore(db),
        IntakeChallengeStore(db), IntakePhotoStore(db), IngestQueueStore(db),
        DecoyStore(db), DecoyIhbStore(db), DecoyEmployeeStore(db), DecoyCrmStore(db=db),
        ReviewStore(db), PipelineStore(db), SubmissionVerdictStore(db), VerdictRecordStore(db),
        VerdictRuleStore(db), StagePromptStore(db), StageDraftStore(db), ImageProjectStore(db),
        PrintRecordStore(db), TamperRecordStore(db), WorkflowStore(db), JobStore(db),
        FeedStore(db), QueueLease(db=db), VisitIndex(db=db), CrmDirectory(db=db),
        FloorReadingStore(stage), ProjectFloorStore(stage),
    ):
        store.db  # noqa: B018 -- the property is what created the table
    # The stage registry is ensured by three module functions, not a store.
    db.ensure_table(stage_ladder.TABLE, stage_ladder.CREATE_TABLE_SQL)


if __name__ == "__main__":
    raise SystemExit(main())

"""The record schema as a JSON description, and the schema the old code built.

    python scripts/schema_snapshot.py --describe record > live.json   # read-only
    python scripts/schema_snapshot.py --describe stage > stage.json   # if it has its own database
    python scripts/schema_snapshot.py --diff tests/fixtures/schema_before_migrations.json live.json

**`--describe`** prints, for every table in the configured schema, its columns
(name, type, nullability, default), its indexes (`pg_indexes.indexdef`) and its
constraints (primary key included), as sorted JSON. It opens a bare connection
with `default_transaction_read_only=on` and runs SELECTs on `pg_catalog` only, so
it creates nothing and can be pointed at the live schema. `--schema` names
another schema than the configured one.

**`--diff A B`** prints every difference between two descriptions, one per line,
and exits 1 if there is any. `schema_before_migrations.json` is exactly what
`migrations/record/0001_baseline.sql` builds on an empty schema
(tests/test_migrations.py), so diffing it (first) against the live description
(second) shows what the baseline would do there:

* `table X: missing`, or `X.columns.c: {...} -> None`, or `X.indexes.i: '...' ->
  None` -- the baseline makes it on first start. A missing index on a large table
  is a real build under a SHARE lock (writers wait); build it by hand first if so.
* `table X: extra`, or `... : None -> ...` -- live has it and the baseline does not
  make it. Harmless: the baseline never drops.
* `... : 'a' -> 'b'` -- both have it, shaped differently. The baseline leaves it
  as it is (it never retypes or re-keys, except the one-column key moves of
  `image_reviews` and `floor_readings`).

The two fixtures were written once, by a `--capture` mode that built a throwaway
`_test` schema the way the code before numbered migrations did -- every store's
`db` property, every `ensure_table` path -- before that code was deleted (see
this file at commit "test(db): snapshot the schema today's ensure paths build"):

* `tests/fixtures/schema_before_migrations.json`, the description of that schema,
  which `tests/test_migrations.py` holds the baseline migration to;
* `tests/fixtures/schema_before_migrations.sql`, every DDL statement the old code
  ran, in order, so the tests can build "a schema at today's shape" (`build_old_way`)
  after the code that ran them is gone.
"""
from __future__ import annotations

import argparse
import json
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
    text = SNAPSHOT_SQL.read_text(encoding="utf-8").replace("\r\n", "\n")
    return [chunk.strip() for chunk in text.split("\n;\n") if chunk.strip()
            and not all(line.startswith("--") for line in chunk.strip().splitlines())]


def has_pgvector(connection) -> bool:
    return bool(connection.execute(
        "SELECT count(*) AS n FROM pg_extension WHERE extname = 'vector'").fetchone()["n"])


def build_old_way(db) -> None:
    """Build a schema the way the old code did, by replaying what it ran.

    The pgvector column and index were made only where the extension is
    installed, so without it they are left out here too.
    """
    with db.connection() as connection:
        vector = has_pgvector(connection)
        for statement in old_way_statements():
            if not vector and "vector" in statement and "embedding_v" in statement:
                continue
            connection.execute(statement)


# --- --describe ---------------------------------------------------------------


def _connect(which: str, schema: str = ""):
    """A read-only bare connection to the configured record or stage database,
    and the schema to describe: `schema`, else the configured one, else the
    connection's own (`public` on the live server)."""
    import psycopg
    from psycopg.rows import dict_row

    sys.path.insert(0, str(ROOT))
    from app.config import get_settings
    from app.core.db_guard import live_target_refusal

    settings = get_settings()
    prefix = "record_db" if which == "record" else "stage_db"
    host = getattr(settings, f"{prefix}_host")
    if not host:
        raise SystemExit(f"{prefix.upper()}_HOST is not set")
    name = getattr(settings, f"{prefix}_name")
    schema = (schema or getattr(settings, f"{prefix}_schema") or "").strip()
    refusal = live_target_refusal(name, schema)
    if refusal:  # only under pytest: the suite never reads a live schema, even read-only
        raise SystemExit(refusal)
    extra = {}
    sslmode = (settings.record_db_sslmode or "").strip()
    if sslmode:
        extra["sslmode"] = sslmode
    connection = psycopg.connect(
        host=host, port=int(getattr(settings, f"{prefix}_port")),
        user=getattr(settings, f"{prefix}_user"), password=getattr(settings, f"{prefix}_password"),
        dbname=name, connect_timeout=int(settings.record_db_connect_timeout),
        options="-c default_transaction_read_only=on -c statement_timeout=60000",
        row_factory=dict_row, autocommit=True, **extra)
    if not schema:
        schema = connection.execute("SELECT current_schema() AS s").fetchone()["s"] or "public"
    return connection, schema


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--describe", choices=("record", "stage"),
                       help="print the configured schema as JSON; read-only")
    group.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"),
                       help="print the differences between two descriptions")
    parser.add_argument("--schema", help="describe this schema instead of the configured one")
    args = parser.parse_args(argv)
    if args.diff:
        before, after = (json.loads(Path(name).read_text(encoding="utf-8")) for name in args.diff)
        lines = diff(before, after)
        for line in lines:
            print(line)
        return 1 if lines else 0
    connection, schema = _connect(args.describe, args.schema or "")
    try:
        sys.stdout.write(dumps(describe(connection, schema)))
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

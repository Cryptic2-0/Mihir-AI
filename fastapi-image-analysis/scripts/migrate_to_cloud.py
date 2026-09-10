"""Copy the record database out of the container and into a managed cloud one.

    python scripts/migrate_to_cloud.py --target "postgresql://user:pass@host/db?sslmode=require"
    python scripts/migrate_to_cloud.py --target "..." --dry-run     # look, copy nothing

The connection string is the one the provider hands you -- Neon, Supabase, RDS
and the rest all give a `postgresql://` URL with `sslmode=require` already on it.
Paste it in quotes; it contains characters a shell will otherwise eat.

**Python and not pg_dump, deliberately.** `scripts/migrate_to_docker.ps1` shells
out to pg_dump, which is correct when both ends are PostgreSQL 18 on one machine.
It is the wrong tool here: pg_dump refuses to read a server newer than itself, a
managed instance is whatever major version the provider is on this quarter, and
the failure is a version error at the end of a long copy. `COPY ... TO STDOUT` in
text format is stable across majors and is what this uses instead.

**The schema is created by the application, not by a dump.** Every store here
already knows how to build its own table -- `RecordDatabase.ensure_table` plus the
`_ensure_columns` pass that adds anything an older table predates -- and
`scripts/postgres_init.sql` cannot be run against a managed instance anyway: it
opens with `CREATE DATABASE` and `CREATE ROLE`, and a provider hands you one of
each already made. So this points the application's own settings at the target
for a moment and lets it build the schema it expects. Nothing can drift, because
nothing is copied.

**Nothing is written to the source.** It is a read, a create, a copy and a
comparison. The container is left running and intact and is what to fall back to
if the counts disagree -- which is why the last thing printed is the .env change
rather than this script making it.
"""
from __future__ import annotations

import argparse
import io
import os
import sys
from typing import Dict, List, Optional
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The six tables this service owns, in the order they have to be created and
# filled. Named explicitly rather than copying every table in the database, so
# anything else living there -- a scratch copy, somebody else's table -- is left
# behind rather than quietly carried across.
#
# Being explicit costs a table when one is added and nobody edits this list: a
# migration then reports every table it knows about as matching and says nothing
# at all about the one it never looked at. `auto_watcher_runs` was missed exactly
# that way. Anything added to scripts/postgres_init.sql belongs here too.
TABLES = (
    "image_urls",
    "image_matches",
    "image_scenes",
    "image_vectors",
    "image_comparisons",
    # Last, because it is the account of a run whose verdicts are the rows in
    # image_comparisons -- copied after the thing it describes.
    "auto_watcher_runs",
)


def _stores():
    """Every store, so that touching each one builds its table on the target.

    Returned as (table, callable) rather than as instances: each has to be
    constructed *after* the settings are pointed at the target, or it caches a
    handle to the source.
    """
    from app.core.auto_watch_record import TABLE as AUTO_RUN_TABLE
    from app.core.auto_watch_record import AutoRunRecordStore
    from app.core.comparison_record import ComparisonRecordStore
    from app.core.comparison_record import TABLE as COMPARISON_TABLE
    from app.core.match_record import TABLE as MATCH_TABLE
    from app.core.match_record import MatchRecordStore
    from app.core.scene_record import TABLE as SCENE_TABLE
    from app.core.scene_record import SceneRecordStore
    from app.core.url_record import TABLE as URL_TABLE
    from app.core.url_record import UrlRecordStore
    from app.core.vector_store_pg import CREATE_TABLE_SQL as VECTOR_DDL
    from app.core.vector_store_pg import TABLE as VECTOR_TABLE

    return [
        (URL_TABLE, lambda db: UrlRecordStore(db).db),
        (MATCH_TABLE, lambda db: MatchRecordStore(db).db),
        (SCENE_TABLE, lambda db: SceneRecordStore(db).db),
        (VECTOR_TABLE, lambda db: db.ensure_table(VECTOR_TABLE, VECTOR_DDL)),
        (COMPARISON_TABLE, lambda db: ComparisonRecordStore(db).db),
        (AUTO_RUN_TABLE, lambda db: AutoRunRecordStore(db).db),
    ]


def parse_dsn(dsn: str) -> Dict[str, object]:
    """A `postgresql://` URL as the settings this service is configured with.

    Providers hand out a URL and this project's `.env` takes five separate keys,
    so the last thing printed has to be those five and not the URL -- otherwise
    the migration works and the application still points at the container.
    """
    parsed = urlparse(dsn)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise SystemExit(
            f"--target must be a postgresql:// connection string; got {parsed.scheme or dsn!r}"
        )
    if not parsed.hostname:
        raise SystemExit("--target has no host in it")
    database = (parsed.path or "").lstrip("/")
    if not database:
        raise SystemExit("--target names no database (nothing after the last /)")

    # `sslmode` is taken off the query string when it is there and defaulted to
    # `require` when it is not. Never left blank for a cloud target: libpq's own
    # default falls back to plaintext without saying so, and this connection
    # carries a password and every S3 link the corpus holds.
    sslmode = "require"
    for clause in (parsed.query or "").split("&"):
        key, _, value = clause.partition("=")
        if key.strip().lower() == "sslmode" and value.strip():
            sslmode = value.strip()

    from urllib.parse import unquote

    return {
        "record_db_host": parsed.hostname,
        "record_db_port": int(parsed.port or 5432),
        "record_db_user": unquote(parsed.username or ""),
        "record_db_password": unquote(parsed.password or ""),
        "record_db_name": database,
        "record_db_sslmode": sslmode,
    }


def open_db(overrides: Optional[Dict[str, object]] = None):
    """A `RecordDatabase` against the current settings, or against overrides."""
    from app.config import get_settings
    from app.core.record_db import RecordDatabase

    settings = get_settings()
    if overrides:
        settings = settings.model_copy(update=overrides)
    return RecordDatabase(settings)


def counts(db, tables=TABLES) -> Dict[str, int]:
    """How many rows in each table, with -1 for a table that is not there.

    -1 and not 0, because they are different states and only one of them is a
    problem: a target with no table yet is expected, and a source with no table
    means this is pointed at the wrong database.
    """
    found: Dict[str, int] = {}
    for table in tables:
        try:
            found[table] = int(db.scalar(f"SELECT COUNT(*) FROM {table}", (), 0))
        except Exception:
            found[table] = -1
    return found


def show(label: str, tally: Dict[str, int]) -> None:
    print(f"\n{label}")
    for table, n in tally.items():
        print(f"  {table:<20} {'(no table)' if n < 0 else f'{n:>8,}'}")


def columns_of(db, table: str) -> List[str]:
    rows = db.select(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = %s ORDER BY ordinal_position",
        (table,),
    )
    return [row["column_name"] for row in rows]


def copy_table(source, target, table: str, drop_obsolete: bool = False) -> None:
    """Stream one table across with COPY, naming the columns explicitly.

    The column list is what makes this safe against the two ends being different
    shapes. A bare `COPY table TO/FROM STDIN` is positional, so a target whose
    schema is one column ahead -- which is exactly what happens when the
    application creates it fresh and the source predates a migration -- silently
    puts every value in the wrong field. Intersecting the two lists and naming
    them fixes that: a column the target has and the source has not arrives at
    its default.

    The other direction is a judgement, so it is not made here by default. A
    column on the *source* that the target lacks is one the current application
    no longer defines -- a leftover from a feature that was removed -- and
    copying cannot carry it, because there is nowhere to put it. Measured on this
    corpus: `image_scenes` still has `scene_vector_id`, `scene_indexed` and
    `scene_embed_tokens` from when the scene description was embedded as a second
    vector, a call that was removed because it doubled the `embedContent` spend
    against a 1,000-a-day ceiling to produce a cosine between two pieces of one
    model's prose.

    Those are dead to the application and they are still data. So the default is
    to refuse and name them, and `--drop-obsolete` is how somebody says out loud
    that they are not worth carrying.
    """
    theirs = columns_of(source, table)
    ours = columns_of(target, table)
    shared = [name for name in theirs if name in ours]
    obsolete = [name for name in theirs if name not in ours]
    if obsolete and not drop_obsolete:
        raise SystemExit(
            f"\n{table}: the source has {len(obsolete)} column(s) the current schema does "
            f"not define:\n"
            f"    {', '.join(obsolete)}\n"
            f"Nothing in the application reads them -- they are left over from a removed "
            f"feature -- but copying cannot carry them, because the target has nowhere to "
            f"put them. Re-run with --drop-obsolete to leave them behind, or add them back "
            f"to the schema first if they are still wanted.\n"
            f"The source is untouched either way."
        )
    if obsolete:
        print(f"    {table}: leaving behind {', '.join(obsolete)}")
    added = [name for name in ours if name not in theirs]
    if added:
        print(f"    {table}: {len(added)} new column(s) will take their default: {', '.join(added)}")

    names = ", ".join(shared)
    moved = 0
    with source.connection() as src, target.connection() as tgt:
        with src.cursor() as read, tgt.cursor() as write:
            with read.copy(f"COPY (SELECT {names} FROM {table}) TO STDOUT") as out:
                with write.copy(f"COPY {table} ({names}) FROM STDIN") as into:
                    for block in out:
                        into.write(block)
                        moved += len(block)
    print(f"    {table}: {moved / 1024 / 1024:.2f} MB copied")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target", required=True,
        help='the cloud connection string, quoted: "postgresql://user:pass@host/db?sslmode=require"',
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="connect to both ends, create the schema, count, copy nothing",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="empty the target tables first. Needed for a second run: the restore is a "
             "COPY, so rows already there are a duplicate-key error, not an upsert.",
    )
    parser.add_argument(
        "--drop-obsolete", action="store_true",
        help="leave behind any source column the current schema no longer defines. "
             "Without it the copy stops and names them.",
    )
    args = parser.parse_args()

    overrides = parse_dsn(args.target)
    print(
        f"target  {overrides['record_db_user']}@{overrides['record_db_host']}:"
        f"{overrides['record_db_port']}/{overrides['record_db_name']} "
        f"(sslmode={overrides['record_db_sslmode']})"
    )

    from app.config import get_settings

    source_settings = get_settings()
    if not source_settings.record_db_host:
        raise SystemExit("RECORD_DB_HOST is not set, so there is no source to copy from.")
    print(
        f"source  {source_settings.record_db_user}@{source_settings.record_db_host}:"
        f"{source_settings.record_db_port}/{source_settings.record_db_name}"
    )

    source = open_db()
    before = counts(source)
    show("source holds", before)
    missing = [t for t, n in before.items() if n < 0]
    if missing:
        raise SystemExit(
            f"\nthe source has no {', '.join(missing)}. This is pointed at the wrong database."
        )

    # --- the schema, built by the application itself -------------------------
    target = open_db(overrides)
    try:
        target.scalar("SELECT 1", (), 0)
    except Exception as exc:
        raise SystemExit(
            f"\ncould not reach the target: {exc}\n"
            "Check the host, that your IP is allowed, and that sslmode is right."
        ) from None

    print("\ncreating the schema on the target (the application's own DDL)")
    for table, build in _stores():
        build(target)
        print(f"  {table}")

    after_schema = counts(target)
    show("target holds", after_schema)

    occupied = {t: n for t, n in after_schema.items() if n > 0}
    if occupied and not args.force and not args.dry_run:
        raise SystemExit(
            f"\ntarget already holds rows ({occupied}). Re-run with --force to empty "
            f"those tables first, or point at an empty database."
        )

    if args.dry_run:
        print("\ndry run -- the schema exists on the target and nothing was copied.")
        return 0

    # --- the rows ------------------------------------------------------------
    if occupied:
        print(f"\nemptying {', '.join(TABLES)} on the target")
        target.execute(f"TRUNCATE {', '.join(TABLES)}")

    print("\ncopying")
    for table in TABLES:
        copy_table(source, target, table, drop_obsolete=args.drop_obsolete)

    # --- verify --------------------------------------------------------------
    final = counts(target)
    print(f"\n{'table':<20} {'source':>10} {'target':>10}")
    bad = []
    for table in TABLES:
        ok = before[table] == final[table]
        if not ok:
            bad.append(table)
        print(f"{table:<20} {before[table]:>10,} {final[table]:>10,}{'' if ok else '   MISMATCH'}")

    if bad:
        raise SystemExit(
            f"\nrow counts disagree on {', '.join(bad)}. The container is unchanged -- "
            f"keep using it."
        )

    print("\nOK. Put these in .env to point the application at the cloud:\n")
    print(f"RECORD_DB_HOST={overrides['record_db_host']}")
    print(f"RECORD_DB_PORT={overrides['record_db_port']}")
    print(f"RECORD_DB_USER={overrides['record_db_user']}")
    print("RECORD_DB_PASSWORD=<the password from the connection string>")
    print(f"RECORD_DB_NAME={overrides['record_db_name']}")
    print(f"RECORD_DB_SSLMODE={overrides['record_db_sslmode']}")
    print(
        "\nThe container on "
        f"{source_settings.record_db_host}:{source_settings.record_db_port} still holds the "
        "same rows. Leave it up until the application has run against the cloud."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

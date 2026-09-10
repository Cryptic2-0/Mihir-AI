"""Move the three logs into PostgreSQL from wherever they were actually kept.

The logs were written before `uzi_image_analysis` had a host, so they are spread
across two places the server knows nothing about:

* `image_data/records.sqlite3` -- the local SQLite fallback the service used to
  carry, holding `image_matches` and `image_urls`. This is where every check
  made while `RECORD_DB_HOST` was unset went. **That backend has since been
  deleted from the application**, and on 2026-09-09 the file itself was deleted
  too -- once every one of its 1,008 `image_urls` keys and 1,284 `image_matches`
  ids had been found in `image_data/record_db_20260821-140724.sql`, with the
  sqlite column sets matching that dump's COPY headers exactly (30 and 15,
  nothing only in sqlite).
* `image_data/scenes.csv` and `image_data/urls.csv` -- the CSV logs from before
  the fallback existed. There is no `matches.csv`: the match log was already a
  database by the time it was first written, which is why the `\\copy` for it in
  `scripts/postgres_init.sql` was never run. Those two went on 2026-09-09 as
  well, under the same containment proof: 0 of 1,504 scene ids and 0 of 496 url
  ids missing from the dump.

**SO THIS SCRIPT HAS NO INPUTS LEFT ON DISK.** All three paths are gone and a
run now finds nothing to read. It is kept as the record of how the carry-over
was done -- the coercion read off the target's `information_schema`, the
`ON CONFLICT (pk) DO NOTHING` that makes a second run a no-op -- and as the
shape to copy if another legacy store turns up. To restore the pre-2026-08-27
rows, restore `image_data/record_db_20260821-140724.sql` with `psql` instead: it
is a data-only `pg_dump` of the same tables and needs none of this machinery.

Setting `RECORD_DB_HOST` moved every read to the server (`get_record_db` in
`app/core/record_db.py` -- the host wins unconditionally), which is why the
screens went empty while the rows were still on disk. This carries them over.

**Nothing is overwritten.** Every insert is `ON CONFLICT (pk) DO NOTHING`, so a
row already on the server wins and the script can be run twice with no effect
the second time.

**The coercion is read off the target.** SQLite keeps everything as text and a
CSV has nothing else to offer, so `''` arrives where PostgreSQL wants a NUMERIC
or a TIMESTAMP. Rather than hard-code which columns those are, the target's own
`information_schema` is asked, and each value is cast to what the column
actually is -- `''` becoming NULL where the column allows it and the type's zero
where it does not. `scenes.csv` additionally spells its 23 presence flags
`true`/`false` against a SMALLINT, which is the same coercion.

Usage:

    venv/Scripts/python.exe scripts/migrate_to_postgres.py [--dry-run]

Reads the connection from the same settings the service does, so it goes
wherever `RECORD_DB_*` points.
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Hard-coded rather than read from settings: `RECORD_DB_PATH` is gone along with
# the backend that wrote this file, and the path was never configurable in
# practice -- it is where the fallback put its rows, and this script exists to
# empty it.
LEGACY_SQLITE_PATH = "image_data/records.sqlite3"

import psycopg  # noqa: E402

from app.config import get_settings  # noqa: E402

# csv.field_size_limit defaults below what a scene description can reach.
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

TRUE_WORDS = {"true", "t", "yes", "y"}
FALSE_WORDS = {"false", "f", "no", "n"}

INT_TYPES = {"smallint", "integer", "bigint"}
NUM_TYPES = {"numeric", "real", "double precision"}
TS_TYPES = {"timestamp without time zone", "timestamp with time zone", "date"}


# --- coercion -----------------------------------------------------------------


class Column:
    """One target column, and how a string becomes what it holds."""

    def __init__(self, name: str, data_type: str, nullable: bool) -> None:
        self.name = name
        self.data_type = data_type
        self.nullable = nullable

    def cast(self, value: Any) -> Any:
        if value is None:
            return None if self.nullable else self._zero()
        if not isinstance(value, str):
            # SQLite handed back a real int/float; only the empty-string case
            # needs work.
            return value
        text = value.strip()
        if self.data_type in TS_TYPES:
            # Every timestamp column in all three tables is nullable, so a blank
            # is genuinely "not recorded" rather than the epoch.
            return text or None
        if self.data_type in INT_TYPES:
            return self._int(text)
        if self.data_type in NUM_TYPES:
            return self._float(text)
        # text/varchar/char: NOT NULL columns default to '', so a blank is fine.
        return value

    def _zero(self) -> Any:
        if self.data_type in INT_TYPES:
            return 0
        if self.data_type in NUM_TYPES:
            return 0
        if self.data_type in TS_TYPES:
            return None
        return ""

    def _int(self, text: str) -> Optional[int]:
        if not text:
            return None if self.nullable else 0
        low = text.lower()
        if low in TRUE_WORDS:
            return 1
        if low in FALSE_WORDS:
            return 0
        try:
            return int(float(text))
        except ValueError:
            return None if self.nullable else 0

    def _float(self, text: str) -> Optional[float]:
        if not text:
            return None if self.nullable else 0
        try:
            return float(text)
        except ValueError:
            return None if self.nullable else 0


def target_columns(conn: psycopg.Connection, table: str) -> Dict[str, Column]:
    rows = conn.execute(
        "SELECT column_name, data_type, is_nullable "
        "FROM information_schema.columns WHERE table_name = %s",
        (table,),
    ).fetchall()
    return {r[0]: Column(r[0], r[1], r[2] == "YES") for r in rows}


# --- sources ------------------------------------------------------------------


def from_sqlite(path: Path, table: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Every row of one SQLite table, or nothing when the table is not there."""
    if not path.exists():
        return [], []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        names = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        if not names:
            return [], []
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
        return names, rows
    finally:
        conn.close()


def from_csv(path: Path) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Every row of one CSV log. The last row for a key wins, as it always did."""
    if not path.exists():
        return [], []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        names = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
    return names, rows


# --- loading ------------------------------------------------------------------


def dedupe(rows: Sequence[Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
    """One row per key, the last one seen. The CSVs are append logs."""
    kept: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        value = (row.get(key) or "").strip() if isinstance(row.get(key), str) else row.get(key)
        if not value:
            continue
        kept[str(value)] = row
    return list(kept.values())


def load(
    conn: psycopg.Connection,
    table: str,
    pk: str,
    source: str,
    names: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    dry_run: bool,
) -> None:
    if not rows:
        print(f"  {source:<28} -> {table:<14} nothing to carry")
        return

    columns = target_columns(conn, table)
    usable = [n for n in names if n in columns]
    dropped = [n for n in names if n not in columns]
    missing = [n for n in columns if n not in names]

    rows = dedupe(rows, pk)
    before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    if dry_run:
        print(f"  {source:<28} -> {table:<14} {len(rows):>5} rows ready (table holds {before})")
        if dropped:
            print(f"      not in the target, skipped: {dropped}")
        if missing:
            print(f"      not in the source, defaulted: {missing}")
        return

    placeholders = ", ".join(["%s"] * len(usable))
    sql = (
        f"INSERT INTO {table} ({', '.join(usable)}) VALUES ({placeholders}) "
        f"ON CONFLICT ({pk}) DO NOTHING"
    )
    values = [tuple(columns[n].cast(row.get(n)) for n in usable) for row in rows]

    with conn.cursor() as cur:
        cur.executemany(sql, values)
    conn.commit()

    after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    print(
        f"  {source:<28} -> {table:<14} {after - before:>5} inserted, "
        f"{len(rows) - (after - before):>4} already there, {after} total"
    )
    if dropped:
        print(f"      not in the target, skipped: {dropped}")
    if missing:
        print(f"      not in the source, defaulted: {missing}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="Count what would be carried, write nothing."
    )
    args = parser.parse_args()

    settings = get_settings()
    if not settings.record_db_host:
        print("RECORD_DB_HOST is not set -- there is no server to migrate to.", file=sys.stderr)
        return 1

    sqlite_path = ROOT / LEGACY_SQLITE_PATH
    data = ROOT / "image_data"

    print(
        f"To  {settings.record_db_user}@{settings.record_db_host}:{settings.record_db_port}"
        f"/{settings.record_db_name}"
    )
    print(f"From {sqlite_path.name} and the CSV logs in {data.name}/")
    if args.dry_run:
        print("Dry run -- nothing will be written.")
    print()

    conn = psycopg.connect(
        host=settings.record_db_host,
        port=settings.record_db_port,
        user=settings.record_db_user,
        password=settings.record_db_password,
        dbname=settings.record_db_name,
        connect_timeout=settings.record_db_connect_timeout,
    )
    try:
        # The match log lives only in SQLite -- there was never a matches.csv.
        names, rows = from_sqlite(sqlite_path, "image_matches")
        load(conn, "image_matches", "match_row_id", "records.sqlite3", names, rows, args.dry_run)

        # The URL log is in both. SQLite is the newer and larger of the two, so
        # it goes first and the CSV only adds what it does not already hold.
        names, rows = from_sqlite(sqlite_path, "image_urls")
        load(conn, "image_urls", "url_sha256", "records.sqlite3", names, rows, args.dry_run)

        names, rows = from_csv(data / "urls.csv")
        load(conn, "image_urls", "url_sha256", "urls.csv", names, rows, args.dry_run)

        # Scenes were never written to SQLite -- the CSV is the whole log.
        names, rows = from_csv(data / "scenes.csv")
        load(conn, "image_scenes", "image_id", "scenes.csv", names, rows, args.dry_run)
    finally:
        conn.close()

    print("\nDone." if not args.dry_run else "\nDry run complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

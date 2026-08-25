"""Poll `dealerhistory` for new rows and mirror them into a local SQLite file.

`dh_id` is the table's own primary key, indexed and increasing with insert
order (see `VisitDatabase.new_since`). Polling `WHERE dh_id > watermark` is a
range scan off that index -- cheap, unlike the ~4s unindexed scans the rest of
this codebase has to pay against `selfieimage_s3` -- so this can run every few
seconds without loading the CRM's production MySQL.

Detection is therefore as fast as the poll interval, not instant: there is no
trigger on a table this service only has SELECT on, so "immediately" means
"within one --interval", not push-based.

Usage:
    python scripts/watch_new_uploads.py
    python scripts/watch_new_uploads.py --interval 5 --db-path ./data/new_uploads.sqlite3
    python scripts/watch_new_uploads.py --from-start   # mirror the whole table, not just new rows
"""
import argparse
import logging
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.visit_db import VisitDatabaseError, get_visit_db  # noqa: E402

logger = logging.getLogger("watch_new_uploads")

SCHEMA = """
CREATE TABLE IF NOT EXISTS new_uploads (
    dh_id INTEGER PRIMARY KEY,
    dealer_id TEXT,
    post_user TEXT,
    selfie_url TEXT,
    visit_date TEXT,
    entry_timestamp TEXT,
    latitude REAL,
    longitude REAL,
    location TEXT,
    visit_call TEXT,
    selfie_status INTEGER,
    detected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watch_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_dh_id INTEGER NOT NULL
);
"""


def _open(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _watermark(conn: sqlite3.Connection) -> Optional[int]:
    row = conn.execute("SELECT last_dh_id FROM watch_state WHERE id = 1").fetchone()
    return row[0] if row else None


def _set_watermark(conn: sqlite3.Connection, dh_id: int) -> None:
    conn.execute(
        "INSERT INTO watch_state (id, last_dh_id) VALUES (1, ?) "
        "ON CONFLICT(id) DO UPDATE SET last_dh_id = excluded.last_dh_id",
        (dh_id,),
    )
    conn.commit()


def run(interval: float, db_path: str, from_start: bool, batch: int) -> int:
    conn = _open(db_path)
    db = get_visit_db()

    watermark = _watermark(conn)
    if watermark is None:
        # First run: start from 0 (capture everything) or from the current
        # max (only rows that arrive from here on). Either way the watermark
        # is persisted immediately, so a restart never re-picks this branch.
        watermark = 0 if from_start else (db.latest_dh_id() or 0)
        _set_watermark(conn, watermark)
        logger.info(
            "Starting from dh_id %d (%s)",
            watermark, "full history" if from_start else "now",
        )

    print(f"Watching dealerhistory for dh_id > {watermark}, every {interval}s. Ctrl-C to stop.")
    try:
        while True:
            try:
                rows = db.new_since(watermark, limit=batch)
            except VisitDatabaseError as exc:
                logger.error("Poll failed: %s", exc)
                time.sleep(interval)
                continue

            for visit in rows:
                conn.execute(
                    "INSERT OR IGNORE INTO new_uploads "
                    "(dh_id, dealer_id, post_user, selfie_url, visit_date, "
                    " entry_timestamp, latitude, longitude, location, "
                    " visit_call, selfie_status, detected_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))",
                    (
                        visit.dh_id, visit.dealer_id, visit.post_user, visit.source_url,
                        visit.visit_date, visit.entry_timestamp, visit.latitude,
                        visit.longitude, visit.location, visit.visit_call, visit.selfie_status,
                    ),
                )
                watermark = visit.dh_id
                print(
                    f"  new upload  dh_id={visit.dh_id}  dealer={visit.dealer_id}  "
                    f"user={visit.post_user}  url={visit.source_url}"
                )

            if rows:
                conn.commit()
                _set_watermark(conn, watermark)

            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    finally:
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--interval", type=float, default=5.0,
                         help="Seconds between polls (default 5)")
    parser.add_argument("--db-path", default="./data/new_uploads.sqlite3",
                         help="Local SQLite file to write detected rows to")
    parser.add_argument("--from-start", action="store_true",
                         help="Mirror the whole table instead of only rows from now on")
    parser.add_argument("--batch", type=int, default=500,
                         help="Max rows to pull per poll (default 500)")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    return run(args.interval, args.db_path, args.from_start, args.batch)


if __name__ == "__main__":
    raise SystemExit(main())

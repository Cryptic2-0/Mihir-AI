"""Durable verdicts per filing, independent of content-addressed photo assets."""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Dict
from app.core.record_db import get_record_db

TABLE = "submission_verdicts"
CREATE_TABLE_SQL = """CREATE TABLE IF NOT EXISTS submission_verdicts (
  image_id VARCHAR(128) NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  fraud TEXT NOT NULL DEFAULT '',
  verdict TEXT NOT NULL DEFAULT '',
  source_url TEXT NOT NULL DEFAULT '',
  dealer_id TEXT NOT NULL DEFAULT '',
  dh_id BIGINT NULL,
  visit_date TEXT NOT NULL DEFAULT '',
  comparison_id CHAR(64) NOT NULL DEFAULT '',
  judged_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (image_id, subject)
);
CREATE INDEX IF NOT EXISTS submission_verdicts_idx_state ON submission_verdicts (state, judged_at);"""

_SCOPE_LOCK = threading.RLock()


def ensure_subject_key(db, table: str, extra_columns=()) -> None:
    """Preserve historic rows under the empty scope; migrate each database once.

    DDL and the key change commit together. The advisory lock serializes separate
    worker processes; PostgreSQL's table lock protects concurrent writes.
    """
    if table not in ("image_reviews", "floor_readings"):
        raise ValueError("Unsupported scoped table")
    with _SCOPE_LOCK:
        ready = getattr(db, "_submission_scope_tables", set())
        if table in ready:
            return
        with db.transaction() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("submission-scope:" + table,))
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS subject TEXT NOT NULL DEFAULT ''")
            for name, kind in extra_columns:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {kind}")
            cursor.execute("SELECT conname, array_length(conkey, 1) AS columns FROM pg_constraint "
                           "WHERE conrelid = %s::regclass AND contype = 'p'", (table,))
            key = cursor.fetchone()
            if key and key["columns"] == 1:
                name = key["conname"].replace('"', '""')
                cursor.execute(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"')
                cursor.execute(f"ALTER TABLE {table} ADD PRIMARY KEY (image_id, subject)")
        db._submission_scope_tables = ready | {table}


class SubmissionVerdictStore:
    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        columns = ("image_id", "subject", "state", "fraud", "verdict", "source_url",
                   "dealer_id", "dh_id", "visit_date", "comparison_id", "judged_at")
        row = {name: str(record.get(name) or "").strip() for name in columns}
        row["dh_id"] = record.get("dh_id") or None
        row["judged_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not row["image_id"] or row["state"] not in ("cleared", "in_review", "closed"):
            raise ValueError("A submission verdict needs a photo and final routing state")
        sql = (f"INSERT INTO {TABLE} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))}) "
               "ON CONFLICT (image_id, subject) DO UPDATE SET " +
               ", ".join(f"{name} = EXCLUDED.{name}" for name in columns[2:]) +
               " RETURNING *")
        return self.db.select_one(sql, [row[name] for name in columns])

    def get(self, image_id: str, subject: str = ""):
        return self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s AND subject = %s",
                                  (image_id, subject))

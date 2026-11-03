"""Durable verdicts per filing, independent of content-addressed photo assets."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict
from app.core.record_db import get_record_db

TABLE = "submission_verdicts"


class SubmissionVerdictStore:
    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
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

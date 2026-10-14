"""What the tamper check said about each photograph -- an append-only log.

One row per time the question in `app/core/tamper_check.py` was asked of a
photograph, whatever came back: four levels and a sentence, or the error that
stopped an answer. Nothing here is ever edited. A re-check under a new
`prompt_version` is a new row, and `latest` is what a reader wants.

**`flags` is what reached the bar on the day, not what would reach it now.** The
four levels are the model's answer and stay true for ever; which of them raise a
review depends on `TAMPER_FLAG_LEVEL` and the per-check switches, and those can
change. The row keeps both, so "what did the model see" and "what did the
service act on" are two columns and never one inference.

**An unanswered check is a row, with `answered = 0`.** A photograph the question
failed on is not a photograph with four `no`s, and without the row the two are
indistinguishable -- the same reason `auto_watcher_runs` records its failures.
"""
import hashlib
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db
from app.core.tamper_check import (
    CHECK_KEYS,
    CHECKS,
    PROMPT_VERSION,
    SHAPE_FLAG,
    SHAPE_LABEL,
    TamperFinding,
    shape_sentence,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "LIST_SEPARATOR",
    "TABLE",
    "TAMPER_COLUMNS",
    "TamperRecordStore",
    "check_id",
    "get_tamper_record_store",
    "normalise",
    "reset_tamper_record_store",
    "to_row",
]

TABLE = "image_tamper_checks"

# The house separator for a list in one cell, as in `intake_record`.
LIST_SEPARATOR = "; "

TAMPER_COLUMNS = [
    "check_id",
    "image_id",
    "checked_at",
    "source_url",
    "model",
    "prompt_version",
    *CHECK_KEYS,
    "evidence",
    "shape",
    "flags",
    "asked",
    "answered",
    "error",
    "prompt_tokens",
    "output_tokens",
    "thought_tokens",
    "cost_usd",
]

# Kept in step with `scripts/postgres_init.sql` by hand, like every other table
# here -- that file is the authority and this copy is the safety net, applied
# through `RecordDatabase.ensure_table`.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  check_id        CHAR(64)         NOT NULL,
  image_id        VARCHAR(128)     NOT NULL DEFAULT '',
  checked_at      TIMESTAMP        NULL,
  source_url      TEXT             NOT NULL DEFAULT '',
  model           TEXT             NOT NULL DEFAULT '',
  prompt_version  TEXT             NOT NULL DEFAULT '',
  recaptured      TEXT             NOT NULL DEFAULT '',
  screenshot      TEXT             NOT NULL DEFAULT '',
  stamp_edited    TEXT             NOT NULL DEFAULT '',
  ai_made         TEXT             NOT NULL DEFAULT '',
  evidence        TEXT             NOT NULL DEFAULT '',
  shape           TEXT             NOT NULL DEFAULT '',
  flags           TEXT             NOT NULL DEFAULT '',
  asked           SMALLINT         NULL,
  answered        SMALLINT         NULL,
  error           TEXT             NOT NULL DEFAULT '',
  prompt_tokens   BIGINT           NULL,
  output_tokens   BIGINT           NULL,
  thought_tokens  BIGINT           NULL,
  cost_usd        DOUBLE PRECISION NULL,
  PRIMARY KEY (check_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image_id ON {TABLE} (image_id, checked_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_checked_at ON {TABLE} (checked_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_flags ON {TABLE} (flags);
ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS shape TEXT NOT NULL DEFAULT '';
ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS asked SMALLINT NULL;"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(TAMPER_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(TAMPER_COLUMNS))}) "
    # The identical check at the identical second is a duplicate submission and
    # not a second event.
    f"ON CONFLICT (check_id) DO NOTHING"
)

_LABELS = {**{check["key"]: check["label"] for check in CHECKS}, SHAPE_FLAG: SHAPE_LABEL}


def check_id(image_id: str, checked_at: Any, prompt_version: str = PROMPT_VERSION) -> str:
    """A stable key for one asking of one photograph."""
    raw = f"{image_id}|{_as_timestamp(checked_at) or ''}|{prompt_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = " ".join(str(value).split()).strip()
    return text.replace("T", " ")[:19] if text else None


def to_row(image_id: str, finding: TamperFinding, settings=None, source_url: str = "",
           checked_at: Any = None) -> Dict[str, Any]:
    """One finding as the row that is written for it."""
    # Local time at one-second resolution, the one clock every table here uses.
    stamp = _as_timestamp(checked_at) or _as_timestamp(datetime.now())
    row: Dict[str, Any] = {
        "check_id": check_id(image_id, stamp, finding.prompt_version),
        "image_id": str(image_id or "")[:128],
        "checked_at": stamp,
        "source_url": str(source_url or ""),
        "model": finding.model,
        "prompt_version": finding.prompt_version,
        "evidence": finding.evidence,
        # The image tool whose size the picture has the shape of, or blank.
        "shape": finding.shape,
        "flags": LIST_SEPARATOR.join(finding.flags(settings)),
        # 0 when the model was never asked and the row exists for the shape alone.
        "asked": 1 if finding.asked else 0,
        "answered": 1 if finding.answered else 0,
        "error": finding.error,
        "prompt_tokens": int(finding.prompt_tokens or 0),
        "output_tokens": int(finding.output_tokens or 0),
        "thought_tokens": int(finding.thought_tokens or 0),
        "cost_usd": round(finding.cost_usd(settings), 8),
    }
    for key in CHECK_KEYS:
        row[key] = finding.levels.get(key, "no")
    return row


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """A stored row as the rest of the service reads it."""
    flags = [part.strip() for part in str(row.get("flags") or "").split(LIST_SEPARATOR.strip())
             if part.strip()]
    shape = row.get("shape") or ""
    asked = row.get("asked")
    return {
        "check_id": row.get("check_id") or "",
        "image_id": row.get("image_id") or "",
        "checked_at": _as_timestamp(row.get("checked_at")),
        "source_url": row.get("source_url") or "",
        "model": row.get("model") or "",
        "prompt_version": row.get("prompt_version") or "",
        "levels": {key: (row.get(key) or "no") for key in CHECK_KEYS},
        # What a reviewer reads: the model's sentence, then the shape's.
        "evidence": " ".join(part for part in (
            row.get("evidence") or "", shape_sentence(shape) if SHAPE_FLAG in flags else ""
        ) if part),
        "shape": shape,
        # A row written before the column existed was a row the model answered.
        "asked": True if asked is None else bool(int(asked)),
        "flags": flags,
        "labels": [_LABELS.get(key, key) for key in flags],
        "flagged": bool(flags),
        "answered": bool(int(row.get("answered") or 0)),
        "error": row.get("error") or "",
        "prompt_tokens": int(row.get("prompt_tokens") or 0),
        "output_tokens": int(row.get("output_tokens") or 0),
        "thought_tokens": int(row.get("thought_tokens") or 0),
        "cost_usd": float(row.get("cost_usd") or 0.0),
    }


class TamperRecordStore:
    """The `image_tamper_checks` table."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- writing --------------------------------------------------------------

    def save(self, image_id: str, finding: TamperFinding, settings=None,
             source_url: str = "") -> Dict[str, Any]:
        """Log one asking. Returns the row as it reads back."""
        if not image_id:
            raise ValueError("A tamper check needs an image_id")
        row = to_row(image_id, finding, settings, source_url=source_url)
        self.db.execute(_INSERT_SQL, [row[column] for column in TAMPER_COLUMNS])
        return normalise(row)

    def clear(self) -> int:
        removed = int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0) or 0)
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ----------------------------------------------------------

    def latest(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The newest asking of one photograph, or None if it was never asked."""
        if not image_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE image_id = %s ORDER BY checked_at DESC, check_id LIMIT 1",
            (image_id,),
        )
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The newest asking of each of many photographs -- one query, not one a row."""
        wanted = [image_id for image_id in dict.fromkeys(image_ids) if image_id]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders}) "
            f"ORDER BY checked_at DESC, check_id",
            wanted,
        )
        found: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            # Newest first, so the first row seen for a photograph is the one kept.
            found.setdefault(row.get("image_id") or "", normalise(row))
        return found

    def counts(self) -> Dict[str, int]:
        """How many were asked, how many answered, how many raised a flag."""
        row = self.db.select_one(
            f"SELECT COUNT(*) AS checked, "
            f"COUNT(*) FILTER (WHERE answered = 1) AS answered, "
            f"COUNT(*) FILTER (WHERE flags <> '') AS flagged, "
            f"COALESCE(SUM(cost_usd), 0) AS cost_usd FROM {TABLE}"
        ) or {}
        return {
            "checked": int(row.get("checked") or 0),
            "answered": int(row.get("answered") or 0),
            "flagged": int(row.get("flagged") or 0),
            "cost_usd": float(row.get("cost_usd") or 0.0),
        }


_tamper_records: Optional[TamperRecordStore] = None


def get_tamper_record_store() -> TamperRecordStore:
    global _tamper_records
    if _tamper_records is None:
        _tamper_records = TamperRecordStore()
    return _tamper_records


def reset_tamper_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _tamper_records
    _tamper_records = None

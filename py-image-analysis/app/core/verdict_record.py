"""Every verdict, with the facts it was reached on and the rules that fired. Append-only.

`image_comparisons` holds a verdict as a row per PAIR, because that is what the
Verdict screen lists. This table holds it once per UPLOAD, and holds the two
things no pair row has room for: the whole set of facts the rules were read
against, and every rule that fired with its reason.

**That is what makes a rule change testable before it is live.** The facts are
the rule engine's entire input, so a different rule set can be replayed over
these rows and say exactly which verdicts would change -- with no photograph
fetched, no model asked and nothing spent. It is also what lets each rule be
counted: how often it fires, and, joined to the review decisions, how often a
person upheld it.

**A verdict the judge could not give is a row too**, with an empty `verdict`.
The facts were still gathered and the notes still fired, and "we could not
judge this one" is worth being able to count.

Writing a row never fails a verdict: `judgement.judge_upload` calls `save`
inside its own try, on the house rule that a log is never worth an answer.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "TABLE",
    "VERDICT_COLUMNS",
    "VerdictRecordStore",
    "get_verdict_record_store",
    "normalise",
    "reset_verdict_record_store",
    "to_row",
]

TABLE = "image_verdicts"

VERDICT_COLUMNS = [
    "verdict_id",
    "image_id",
    "source_url",
    "dealer_id",
    "post_user",
    "visit_date",
    "judged_at",
    # None for the starting rules in code; a number for a published version.
    "rule_version",
    # fraud, suspected, no_evidence, indeterminate -- or blank when no verdict
    # could be given at all.
    "verdict",
    # The first rule that flagged. Blank when none did.
    "top_rule",
    # JSON: every fired rule, in rule order, with its outcome and reason.
    "rules",
    # JSON: every fact in `verdict_rules.FACTS`, as the rules read it.
    "facts",
    # identity (a certain copy, no model), judge (the model answered), rules
    # (the rules alone, the judge not asked), or none (no verdict was given).
    "decided_by",
    "cost_usd",
]

# Kept in step with `scripts/postgres_init.sql` by hand, like every table here.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  verdict_id    CHAR(64)         NOT NULL,
  image_id      VARCHAR(128)     NOT NULL DEFAULT '',
  source_url    TEXT             NOT NULL DEFAULT '',
  dealer_id     TEXT             NOT NULL DEFAULT '',
  post_user     TEXT             NOT NULL DEFAULT '',
  visit_date    TEXT             NOT NULL DEFAULT '',
  judged_at     TIMESTAMP        NULL,
  rule_version  INTEGER          NULL,
  verdict       TEXT             NOT NULL DEFAULT '',
  top_rule      TEXT             NOT NULL DEFAULT '',
  rules         TEXT             NOT NULL DEFAULT '[]',
  facts         TEXT             NOT NULL DEFAULT '{{}}',
  decided_by    TEXT             NOT NULL DEFAULT '',
  cost_usd      DOUBLE PRECISION NULL,
  PRIMARY KEY (verdict_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image_id ON {TABLE} (image_id, judged_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_judged_at ON {TABLE} (judged_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_top_rule ON {TABLE} (top_rule);"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(VERDICT_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(VERDICT_COLUMNS))}) "
    f"ON CONFLICT (verdict_id) DO NOTHING"
)

_FLAGGED = ("fraud", "suspected")


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = " ".join(str(value).split()).strip()
    return text.replace("T", " ")[:19] if text else None


def _decided_by(judgement) -> str:
    if not getattr(judgement, "answered", True):
        return "none"
    if getattr(judgement, "by_identity", False):
        return "identity"
    return "rules" if (getattr(judgement, "model", "") or "rules") == "rules" else "judge"


def to_row(judgement, brief, judged_at: Any = None) -> Dict[str, Any]:
    """One verdict as the row written for it. Reads the rules, the facts and the
    rule version off the judgement itself."""
    upload = brief.upload
    # Local time at one-second resolution, the one clock every table here uses.
    stamp = _as_timestamp(judged_at) or _as_timestamp(datetime.now())
    rules = list(getattr(judgement, "rules", None) or [])
    version = getattr(judgement, "rule_version", None)
    image_id = str(upload.image_id or "")[:128]
    key = f"{image_id}|{upload.source_url or ''}|{stamp}|{version}"
    return {
        "verdict_id": hashlib.sha256(key.encode("utf-8")).hexdigest(),
        "image_id": image_id,
        "source_url": str(upload.source_url or ""),
        "dealer_id": str(upload.dealer_id or ""),
        "post_user": str(upload.post_user or ""),
        "visit_date": str(upload.visit_date or ""),
        "judged_at": stamp,
        "rule_version": version,
        "verdict": str(getattr(judgement, "fraud", None) or ""),
        "top_rule": next((one.get("id") or "" for one in rules if one.get("outcome") in _FLAGGED), ""),
        "rules": json.dumps(rules),
        "facts": json.dumps(getattr(judgement, "facts", None) or {}),
        "decided_by": _decided_by(judgement),
        "cost_usd": round(float(getattr(judgement, "cost_usd", 0.0) or 0.0), 8),
    }


def _json(value: Any, empty):
    try:
        found = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return empty
    return found if isinstance(found, type(empty)) else empty


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """A stored row as the rest of the service reads it."""
    verdict = row.get("verdict") or ""
    return {
        "verdict_id": row.get("verdict_id") or "",
        "image_id": row.get("image_id") or "",
        "source_url": row.get("source_url") or "",
        "dealer_id": row.get("dealer_id") or "",
        "post_user": row.get("post_user") or "",
        "visit_date": row.get("visit_date") or "",
        "judged_at": _as_timestamp(row.get("judged_at")),
        "rule_version": row.get("rule_version"),
        "verdict": verdict,
        "flagged": verdict in _FLAGGED,
        "top_rule": row.get("top_rule") or "",
        "rules": _json(row.get("rules"), []),
        "facts": _json(row.get("facts"), {}),
        "decided_by": row.get("decided_by") or "",
        "cost_usd": float(row.get("cost_usd") or 0.0),
    }


class VerdictRecordStore:
    """The `image_verdicts` table."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def save(self, row: Dict[str, Any]) -> None:
        """Log one verdict. `row` is `to_row`'s."""
        self.db.execute(_INSERT_SQL, [row[column] for column in VERDICT_COLUMNS])

    def latest(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The newest verdict on one photograph, or None."""
        if not image_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE image_id = %s ORDER BY judged_at DESC, verdict_id LIMIT 1",
            (image_id,),
        )
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The newest verdict on each of many photographs -- one query."""
        wanted = [image_id for image_id in dict.fromkeys(image_ids) if image_id]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders}) "
            f"ORDER BY judged_at DESC, verdict_id",
            wanted,
        )
        found: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            found.setdefault(row.get("image_id") or "", normalise(row))
        return found

    def rule_mix(self) -> List[Dict[str, Any]]:
        """Each verdict rule that fired, with how many photographs it fired on --
        on each photograph's NEWEST verdict, so a re-judged photo counts once,
        under what it says now. Most photographs first. The Verdict screen's
        fraud-type menu."""
        rows = self.db.select(
            "SELECT rule->>'id' AS id, MAX(rule->>'name') AS name, MAX(rule->>'outcome') AS outcome, "
            "COUNT(DISTINCT newest.image_id) AS photos FROM ("
            f"  SELECT DISTINCT ON (image_id) image_id, rules FROM {TABLE} "
            "  WHERE image_id <> '' ORDER BY image_id, judged_at DESC NULLS LAST, verdict_id"
            ") AS newest, jsonb_array_elements(COALESCE(NULLIF(newest.rules, ''), '[]')::jsonb) AS rule "
            "WHERE rule->>'id' IS NOT NULL GROUP BY 1 ORDER BY 4 DESC, 2"
        )
        return [{"id": row["id"], "name": row["name"] or row["id"], "outcome": row["outcome"] or "",
                 "photos": int(row["photos"] or 0)} for row in rows]

    def recent(self, limit: int = 200) -> List[Dict[str, Any]]:
        """The newest verdicts, newest first. What a replay reads."""
        rows = self.db.select(
            f"SELECT * FROM {TABLE} ORDER BY judged_at DESC, verdict_id LIMIT %s",
            (max(1, int(limit)),),
        )
        return [normalise(row) for row in rows]

    def counts(self) -> Dict[str, int]:
        """How many verdicts there are, and how they came out."""
        row = self.db.select_one(
            f"SELECT COUNT(*) AS total, "
            f"COUNT(*) FILTER (WHERE verdict = 'fraud') AS fraud, "
            f"COUNT(*) FILTER (WHERE verdict = 'suspected') AS suspected FROM {TABLE}"
        ) or {}
        total, fraud, suspected = (int(row.get(name) or 0) for name in ("total", "fraud", "suspected"))
        return {"total": total, "fraud": fraud, "suspected": suspected,
                "clear": total - fraud - suspected}


_records: Optional[VerdictRecordStore] = None


def get_verdict_record_store() -> VerdictRecordStore:
    global _records
    if _records is None:
        _records = VerdictRecordStore()
    return _records


def reset_verdict_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _records
    _records = None

"""The published verdict rule sets, one row a version, and the one in force.

`app/core/verdict_rules.py` says what a rule set may be; this is where the ones
people publish are kept. It is `stage_prompt_versions` over again, on purpose:
a version number a person can read and quote, exactly one row active, a publish
that writes the row inactive and flips it inside one transaction so there are
never two live versions or none, and a rollback that is nothing more than
making an earlier row active again.

**With no rows the starting rule set in code is in force.** A fresh install, a
test database and an install with no record database at all therefore decide
verdicts exactly as the shipped rules say, with nothing to seed.

**A verdict never fails on this table.** `active_rule_set` is what the verdict
path calls, and it cannot raise: a store that will not answer, or a stored body
that no longer validates, hands back the starting rules and one sentence saying
so, which goes into the verdict's own gaps. A stricter or looser rule quietly
swapped for the shipped one is worth telling the reviewer; a verdict lost to a
database blip is not an option.

**The live set is remembered for thirty seconds.** A verdict is one read of this
table, and a refill is thousands of verdicts. Publishing or rolling back in this
process forgets it at once; another process learns within the half minute.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled
from app.core.verdict_rules import STARTING_RULE_SET, validate

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "TABLE",
    "VERSION_COLUMNS",
    "VerdictRuleStore",
    "active_rule_set",
    "forget_rule_set",
    "get_verdict_rule_store",
    "normalise",
    "reset_verdict_rule_store",
]

TABLE = "verdict_rule_versions"

VERSION_COLUMNS = ["version", "body", "author", "note", "active", "published_at"]

# Kept in step with `scripts/postgres_init.sql` by hand, like every table here.
# `version` is the caller's own counter and not a SERIAL, for the reason
# `stage_prompt` gives: it is shown to a person and written onto every verdict.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  version       INTEGER       NOT NULL,
  body          TEXT          NOT NULL DEFAULT '',
  author        VARCHAR(64)   NOT NULL DEFAULT '',
  note          VARCHAR(500)  NOT NULL DEFAULT '',
  active        SMALLINT      NULL,
  published_at  TIMESTAMP     NULL,
  PRIMARY KEY (version)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_active ON {TABLE} (active);"""

# `DO NOTHING`: two publishes landing together compute the same number, and the
# second must take a fresh one rather than overwrite a version already quoted.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(VERSION_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(VERSION_COLUMNS))}) "
    f"ON CONFLICT (version) DO NOTHING"
)

_PUBLISH_ATTEMPTS = 5
_REMEMBER_S = 30.0


def _text(value: Any, limit: Optional[int] = None) -> str:
    out = " ".join(str(value or "").split()).strip()
    return out[:limit] if limit is not None else out


def _first_value(row: Any) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return next(iter(row.values()), None)
    return row[0]


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value).replace("T", " ")[:19] or None


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """A stored row as the service reads it. `rule_set` is None for a body that is not JSON."""
    try:
        rule_set = json.loads(row.get("body") or "")
    except (TypeError, ValueError):
        rule_set = None
    return {
        "version": int(row.get("version") or 0),
        "rule_set": rule_set if isinstance(rule_set, dict) else None,
        "author": row.get("author") or "",
        "note": row.get("note") or "",
        "active": bool(int(row.get("active") or 0)),
        "published_at": _as_timestamp(row.get("published_at")),
    }


class VerdictRuleStore:
    """The `verdict_rule_versions` table."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- reading ----------------------------------------------------------

    def active(self) -> Optional[Dict[str, Any]]:
        """The version in force, or None when nothing was ever published."""
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE active = 1 ORDER BY version DESC LIMIT 1"
        )
        return normalise(row) if row is not None else None

    def get(self, version: int) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE version = %s", (int(version),))
        return normalise(row) if row is not None else None

    def versions(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.db.select(
            f"SELECT * FROM {TABLE} ORDER BY version DESC LIMIT %s", (int(limit),)
        )
        return [normalise(row) for row in rows]

    # --- writing --------------------------------------------------------------

    def publish(self, rule_set: Dict[str, Any], author: str = "", note: str = "") -> Dict[str, Any]:
        """Store a rule set as the next version and make it the one in force.

        Raises `ValueError` carrying every problem `validate` found, and writes
        nothing: a rule set is never live unless it was checked whole first.
        """
        problems = validate(rule_set)
        if problems:
            raise ValueError(" ".join(problems))
        row = {
            "version": 0,
            "body": json.dumps(rule_set, sort_keys=True),
            "author": _text(author, 64),
            "note": _text(note, 500),
            # Written inactive and switched on below, so a half-applied publish
            # cannot leave two active rows or none.
            "active": 0,
            "published_at": _as_timestamp(datetime.now()),
        }
        db = self.db  # `ensure_table` before the transaction opens, not inside it.
        with db.transaction() as cursor:
            for _ in range(_PUBLISH_ATTEMPTS):
                cursor.execute(f"SELECT COALESCE(MAX(version), 0) + 1 AS next FROM {TABLE}")
                row["version"] = int(_first_value(cursor.fetchone()) or 1)
                cursor.execute(_INSERT_SQL, [row[column] for column in VERSION_COLUMNS])
                if cursor.rowcount:
                    break
            else:
                raise RecordDatabaseError(
                    f"Could not find a free version number in {_PUBLISH_ATTEMPTS} attempts. "
                    f"Nothing was published and the rules in force are unchanged."
                )
            cursor.execute(f"UPDATE {TABLE} SET active = 0 WHERE active = 1")
            cursor.execute(f"UPDATE {TABLE} SET active = 1 WHERE version = %s", (row["version"],))
        row["active"] = 1
        logger.info("Published verdict rules v%d by %r", row["version"], row["author"] or "unknown")
        forget_rule_set()
        return normalise(row)

    def activate(self, version: int) -> Optional[Dict[str, Any]]:
        """Make an earlier version live again. The rollback."""
        if self.get(version) is None:
            return None
        self.db.execute(f"UPDATE {TABLE} SET active = 0 WHERE active = 1")
        self.db.execute(f"UPDATE {TABLE} SET active = 1 WHERE version = %s", (int(version),))
        logger.info("Activated verdict rules v%d", version)
        forget_rule_set()
        return self.get(version)


_store: Optional[VerdictRuleStore] = None


def get_verdict_rule_store() -> VerdictRuleStore:
    global _store
    if _store is None:
        _store = VerdictRuleStore()
    return _store


def reset_verdict_rule_store() -> None:
    """Drop the cached store and the remembered rule set. Used by tests."""
    global _store
    _store = None
    forget_rule_set()


# --- what a verdict reads --------------------------------------------------------

_remembered: Optional[Tuple[float, Tuple[Dict[str, Any], Optional[int], str]]] = None


def forget_rule_set() -> None:
    """Read the live rule set afresh on the next verdict."""
    global _remembered
    _remembered = None


def active_rule_set(settings=None) -> Tuple[Dict[str, Any], Optional[int], str]:
    """The rule set in force, its version, and a sentence for the verdict's gaps.

    The version is None for the starting rules. The sentence is empty unless the
    stored rules could not be used. Never raises.
    """
    global _remembered
    now = time.monotonic()
    if _remembered is not None and _remembered[0] > now:
        return _remembered[1]

    starting = (STARTING_RULE_SET, None, "")
    try:
        if not record_db_enabled(settings):
            return starting
        live = get_verdict_rule_store().active()
    except Exception as exc:  # noqa: BLE001 -- a verdict must not fail on this table
        logger.warning("Could not read the verdict rules: %s", exc)
        # Not remembered: the next verdict tries again.
        return (STARTING_RULE_SET, None,
                "the stored verdict rules could not be read, so the starting rules were used")

    if live is None:
        found = starting
    else:
        problems = ["its body is not a rule set"] if live["rule_set"] is None else validate(live["rule_set"])
        if problems:
            logger.warning("Verdict rules v%d are not usable: %s", live["version"], problems[0])
            found = (STARTING_RULE_SET, None,
                     f"verdict rules version {live['version']} could not be used, so the "
                     f"starting rules were used")
        else:
            found = (live["rule_set"], live["version"], "")
    _remembered = (now + _REMEMBER_S, found)
    return found

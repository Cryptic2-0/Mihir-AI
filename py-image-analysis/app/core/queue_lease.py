"""Which API process works the step queues: the newest, and only that one.

A rolling deploy starts the new task before it stops the old one, and the old one
runs on through its drain -- about five minutes on stage -- with its queue workers
still claiming. On 2026-10-26 that ran two verdicts at once, put the old code back
on jobs queued after the deploy, and left the job the old task was stopped in the
middle of `running` until the fifteen-minute sweep ran it, and paid for it, again.

So one row says which process may claim. A process takes it the first time its
workers ask -- the newest start wins -- and renews it each time it asks after
that. One that finds the row renewed by another within `LEASE_S` stands by. A
holder that stops renewing (it died, or it was a laptop pointed at stage and then
closed) is taken over by the next process that asks.

The clock is the database's `now()`, never a process's: two hosts compare times
the same way.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Optional

logger = logging.getLogger(__name__)

__all__ = ["TABLE", "CREATE_TABLE_SQL", "QueueLease", "get_queue_lease", "reset_queue_lease"]

TABLE = "queue_lease"
NAME = "queues"
# How long a holder may go without renewing before another process takes over.
LEASE_S = 60
# How often a process asks: every worker tick would be a write every second.
RECHECK_S = 10.0

CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  name        TEXT        NOT NULL,
  holder      TEXT        NOT NULL,
  started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  renewed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (name)
);"""

_TAKE_SQL = (
    f"INSERT INTO {TABLE} (name, holder, started_at, renewed_at) VALUES (%s, %s, now(), now()) "
    "ON CONFLICT (name) DO UPDATE SET holder = EXCLUDED.holder, started_at = now(), "
    "renewed_at = now()"
)
# A row that is not there is anybody's: the table was emptied or rebuilt under a
# running process (stage, 2026-10-26), which must not then stand by for ever.
_RESTORE_SQL = (
    f"INSERT INTO {TABLE} (name, holder, started_at, renewed_at) VALUES (%s, %s, now(), now()) "
    "ON CONFLICT (name) DO NOTHING"
)
_RENEW_SQL = (
    f"UPDATE {TABLE} SET holder = %s, renewed_at = now() WHERE name = %s "
    "AND (holder = %s OR renewed_at < now() - make_interval(secs => %s)) RETURNING holder"
)


class QueueLease:
    """One process's claim on the queues. `db` and `holder` are injected by the tests."""

    def __init__(self, db=None, holder: Optional[str] = None, lease_s: int = LEASE_S,
                 recheck_s: float = RECHECK_S):
        self._db = db
        self.holder = holder or uuid.uuid4().hex
        self.lease_s = int(lease_s)
        self.recheck_s = float(recheck_s)
        self._lock = threading.Lock()
        self._taken = False
        self._known: Optional[bool] = None
        self._asked_at = float("-inf")

    @property
    def db(self):
        if self._db is None:
            from app.core.record_db import get_record_db

            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def holds(self) -> bool:
        """Whether this process may claim now. Synchronous: call it off the loop.

        The first ask takes the queues; later asks renew them, or take over from a
        holder gone quiet for `lease_s`. Re-asked at most every `recheck_s`. If the
        database cannot be asked, the last answer stands (a claim would fail anyway).
        """
        with self._lock:
            if self._known is not None and time.monotonic() - self._asked_at < self.recheck_s:
                return self._known
        try:
            if not self._taken:
                self.db.execute(_TAKE_SQL, (NAME, self.holder))
                self._taken = True
            else:
                self.db.execute(_RESTORE_SQL, (NAME, self.holder))
            known = bool(self.db.select(_RENEW_SQL, (self.holder, NAME, self.holder, self.lease_s)))
        except Exception as exc:  # noqa: BLE001 -- a lease read reports, never raises
            logger.warning("Could not ask the queue lease: %s", exc)
            with self._lock:
                return bool(self._known)
        with self._lock:
            if self._known is not None and known != self._known:
                logger.warning("This process %s the step queues",
                               "now works" if known else "has stopped working")
            self._known, self._asked_at = known, time.monotonic()
        return known


_lease: Optional[QueueLease] = None


def get_queue_lease() -> QueueLease:
    """This process's lease, one per process."""
    global _lease
    if _lease is None:
        _lease = QueueLease()
    return _lease


def reset_queue_lease() -> None:
    global _lease
    _lease = None

"""The feeder: how CRM visits enter the pipeline.

It only ADDS `intake` jobs -- a CRM read and a row, no Gemini -- so the queue
switches do not stop it. Switching intake off stops the spending, not the
noticing: the visits wait in the queue, and none is skipped across a restart.

**Its own switch, in `pipeline_feed_switch`.** The loop starts with the service
but reads nothing until someone presses Start on the console, and goes quiet
again within one poll of Stop. No row is off, so a fresh install or a new deploy
never starts reading the CRM by itself. The row is in the record database rather
than config-manager because the console sets it, and every process reads the
same row, so a press reaches both tasks in a rolling deploy. Start resumes from
where the feeder stopped unless it is started "from now" (`skip_to_now`), which
moves every source's place to its newest visit first.

It keeps its place in `pipeline_feed`, one row per source (`crm`, `decoy`): the
newest `dh_id` it has dealt with. On its first run for a source it starts from
`latest_dh_id()` -- "from now", or 0 when the table is empty -- and adds nothing.
After that it reads
`new_since(position)` in batches, and per visit, in `dh_id` order: adds the job,
then moves the position. A visit of another account type, or without a link,
moves the position without a job. When an add fails the batch stops there and the
position stays, so the visit is tried again on the next poll.

**A photograph can arrive after its visit.** The CRM files the visit row first
(`history_version_v7_1`) and puts the photograph on it afterwards
(`createFollowUp_v4`). A read that passes the row in between moves on without a
job, so every poll first re-reads the last `AUTO_WATCHER_LOOKBACK` ids behind the
position (`filed_between`) and queues any visit that now has a photograph and has
never had an intake job, or whose photograph has changed since its job (a second
filing that day keeps the `dh_id` and puts the new photograph on the same row). It never looks behind its floor,
`lookback_floor` in `pipeline_feed`: set on the first read of a source, and moved
to the current place by Start (either kind) and by clearing the intake queue, so
the look-back never re-queues what those skipped or deleted. The floor is a row,
so it holds across a restart and across processes. When the account lookup fails
the look-back waits for the next poll instead of keeping every kind of account,
which is what the forward read does.

**The Retail CRM app can get there first.** It tells the API when a visit's
photograph is saved (`POST /api/v1/intake/visit/{dh_id}`), which queues and checks
it at once; the forward read then passes that visit without a second job, as the
look-back does.

A batch that came back full is followed at once; otherwise the loop sleeps the
poll interval. A source that fails is logged and recorded in `status()` and does
not stop the other source: only cancellation ends the loop.
"""
import asyncio
import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from app.core.job_store import get_job_store, visit_subject
from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

__all__ = ["CREATE_TABLE_SQL", "FEED_TABLE", "FeedStore", "Feeder", "SWITCH_TABLE",
           "SWITCH_TABLE_SQL", "account_kind", "get_feeder", "queue_visit", "reset_feeder",
           "visits_of_kind"]

FEED_TABLE = "pipeline_feed"

CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {FEED_TABLE} (
  source          TEXT      NOT NULL,
  position        BIGINT    NULL,
  updated_at      TIMESTAMP NULL,
  lookback_floor  BIGINT    NULL,
  PRIMARY KEY (source)
);"""

SWITCH_TABLE = "pipeline_feed_switch"
# The one row this table holds.
SWITCH_NAME = "feeder"

SWITCH_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {SWITCH_TABLE} (
  name        TEXT      NOT NULL,
  enabled     BOOLEAN   NOT NULL DEFAULT FALSE,
  changed_by  TEXT      NOT NULL DEFAULT '',
  changed_at  TIMESTAMP NULL,
  PRIMARY KEY (name)
);"""


def _now() -> str:
    """This machine's clock as a local string. Never UTC: see `job_store._now`."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def visits_of_kind(db, rows: List[Any], account_type_id: int) -> Tuple[Set[int], int]:
    """Which of these uploads are on an account this check looks at.

    Returns the `dh_id`s to process and how many were dropped. One indexed
    lookup for the whole poll rather than one per upload -- see
    `VisitDatabase.dealers_of_kind`. Synchronous: call it from a thread.

    **A lookup that fails keeps everything.** The alternative is a filter that
    silently stops the intake whenever `dealer_master` is briefly unreachable,
    which from the outside is indistinguishable from a quiet table. Better to
    check a photograph that was not this check's business than to stop checking.
    """
    every = {row.dh_id for row in rows}
    if account_type_id <= 0 or not rows:
        return every, 0
    try:
        allowed = db.dealers_of_kind(
            [row.dealer_id for row in rows if row.dealer_id], account_type_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not read the accounts behind this poll, so nothing was filtered: %s", exc)
        return every, 0
    keep = {row.dh_id for row in rows if row.dealer_id and row.dealer_id in allowed}
    return keep, len(every) - len(keep)


def account_kind(settings) -> int:
    """The account type the CRM visits are read for (IHB OWNER)."""
    override = int(getattr(settings, "auto_watcher_account_type_id", 0) or 0)
    if override > 0:
        return override
    return int(getattr(settings, "account_type_id", 0) or 0)


def queue_visit(jobs, source: str, v) -> Dict[str, Any]:
    """Queue one visit's photograph for intake: the feeder's add, and the app's."""
    return jobs.add(
        "intake",
        subject=visit_subject(v.dh_id, v.source_url),
        dh_id=v.dh_id,
        source_url=v.source_url,
        dealer_id=v.dealer_id or "",
        post_user=v.post_user or "",
        meta={"visit_date": v.visit_date, "latitude": v.latitude,
              "longitude": v.longitude, "location": v.location,
              "source": source},
    )


def _queued_already(jobs, rows) -> Set[int]:
    """The visits whose photograph, as the CRM has it now, already had an intake
    job: the newest job's link says which of the visit's photographs was queued."""
    queued = jobs.latest_links("intake", [visit_subject(v.dh_id, v.source_url) for v in rows])
    return {v.dh_id for v in rows
            if (queued.get(visit_subject(v.dh_id, v.source_url)) or "").strip()
            == (v.source_url or "").strip()}


class FeedStore:
    """The `pipeline_feed` table: the place the feeder has reached, per source.

    Also its on/off row in `pipeline_feed_switch`.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(FEED_TABLE, CREATE_TABLE_SQL)
        self._ensure_floor_column(self._db)
        self._db.ensure_table(SWITCH_TABLE, SWITCH_TABLE_SQL)
        return self._db

    @staticmethod
    def _ensure_floor_column(db) -> None:
        """Add `lookback_floor` to a table that predates it. Probed first, once per process."""
        if getattr(db, "_pipeline_feed_floor_ensured", False):
            return
        try:
            db.select(f"SELECT lookback_floor FROM {FEED_TABLE} LIMIT 0")
        except RecordDatabaseError:
            try:
                db.execute(f"ALTER TABLE {FEED_TABLE} ADD COLUMN IF NOT EXISTS lookback_floor BIGINT NULL")
                logger.info("Added %s.lookback_floor to an older table", FEED_TABLE)
            except RecordDatabaseError as exc:
                logger.warning("Could not add %s.lookback_floor: %s", FEED_TABLE, exc)
                return
        db._pipeline_feed_floor_ensured = True

    def switch(self) -> Dict[str, Any]:
        """`enabled`, and who last pressed Start or Stop and when. No row is off."""
        row = self.db.select_one(
            f"SELECT enabled, changed_by, changed_at FROM {SWITCH_TABLE} WHERE name = %s",
            (SWITCH_NAME,))
        if not row:
            return {"enabled": False, "changed_by": "", "changed_at": None}
        at = row.get("changed_at")
        return {
            "enabled": bool(row.get("enabled")),
            "changed_by": row.get("changed_by") or "",
            "changed_at": at.strftime("%Y-%m-%d %H:%M:%S") if isinstance(at, datetime)
            else (str(at) if at else None),
        }

    def set_switch(self, enabled: bool, changed_by: str = "") -> Dict[str, Any]:
        self.db.execute(
            f"INSERT INTO {SWITCH_TABLE} (name, enabled, changed_by, changed_at) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (name) DO UPDATE SET "
            "enabled = EXCLUDED.enabled, changed_by = EXCLUDED.changed_by, "
            "changed_at = EXCLUDED.changed_at",
            (SWITCH_NAME, bool(enabled), (changed_by or "").strip()[:200], _now()),
        )
        return self.switch()

    def position(self, source: str) -> Optional[int]:
        value = self.db.scalar(
            f"SELECT position FROM {FEED_TABLE} WHERE source = %s", (source,), None)
        return None if value is None else int(value)

    def floor(self, source: str) -> Optional[int]:
        """The furthest back the look-back may read for this source, or None."""
        value = self.db.scalar(
            f"SELECT lookback_floor FROM {FEED_TABLE} WHERE source = %s", (source,), None)
        return None if value is None else int(value)

    def set_floor(self, source: str, dh_id: int) -> None:
        self.db.execute(
            f"UPDATE {FEED_TABLE} SET lookback_floor = %s WHERE source = %s", (int(dh_id), source))

    def pin_floors(self) -> None:
        """Move every source's floor to its place: what Start and Clear do."""
        self.db.execute(
            f"UPDATE {FEED_TABLE} SET lookback_floor = position WHERE position IS NOT NULL")

    def advance(self, source: str, dh_id: int) -> None:
        """Move the place forward. Never back: a slower feeder, as in a deploy
        overlap, must not undo a faster one's progress."""
        self.db.execute(
            f"INSERT INTO {FEED_TABLE} (source, position, updated_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (source) DO UPDATE SET "
            f"position = GREATEST({FEED_TABLE}.position, EXCLUDED.position), "
            "updated_at = EXCLUDED.updated_at",
            (source, int(dh_id), _now()),
        )


def _default_sources() -> Dict[str, Callable[[], Any]]:
    from app.core.decoy_db import get_decoy_store
    from app.core.visit_db import get_visit_db

    return {"crm": get_visit_db, "decoy": get_decoy_store}


class Feeder:
    def __init__(self, *, store: Optional[FeedStore] = None, jobs=None, settings=None,
                 sources: Optional[Dict[str, Callable[[], Any]]] = None, lease=None):
        self._store = store
        self._lease = lease
        # None until the lease is first asked: not asked is not the same as held.
        self._standby: Optional[bool] = None
        self._jobs = jobs
        self._settings = settings
        self._sources = sources
        self._tasks: List[asyncio.Task] = []
        self._sleep = asyncio.sleep
        self._last_batch: Dict[str, int] = {}
        self._status: Dict[str, Dict[str, Any]] = {}

    # --- collaborators, resolved late so import costs nothing -----------------

    @property
    def store(self) -> FeedStore:
        if self._store is None:
            self._store = FeedStore()
        return self._store

    @property
    def jobs(self):
        if self._jobs is None:
            self._jobs = get_job_store()
        return self._jobs

    @property
    def settings(self):
        if self._settings is None:
            from app.config import get_settings

            self._settings = get_settings()
        return self._settings

    @property
    def sources(self) -> Dict[str, Callable[[], Any]]:
        if self._sources is None:
            self._sources = _default_sources()
        return self._sources

    @property
    def lease(self):
        """The queue lease the workers use, so one process holds both."""
        if self._lease is None:
            from app.core.queue_lease import get_queue_lease

            self._lease = get_queue_lease()
        return self._lease

    def _lease_holds(self) -> bool:
        self._standby = not self.lease.holds()
        return not self._standby

    def _account_kind(self) -> int:
        return account_kind(self.settings)

    def _entry(self, source: str) -> Dict[str, Any]:
        return self._status.setdefault(source, {
            "position": None, "last_poll_at": None, "last_added": 0, "last_error": None})

    # --- one poll -------------------------------------------------------------

    async def poll_once(self, source: str) -> int:
        """Read one batch of `source` and queue its visits. Returns jobs added.

        Raises when the source cannot be read or a job cannot be added; the
        position is then exactly where the last finished visit left it.
        """
        entry = self._entry(source)
        self._last_batch[source] = 0
        try:
            added = await asyncio.to_thread(self._poll_sync, source, entry)
        except Exception as exc:  # noqa: BLE001 -- recorded, then re-raised to the loop
            entry["last_error"] = str(exc) or type(exc).__name__
            raise
        finally:
            entry["last_poll_at"] = _now()
        entry["last_error"] = None
        entry["last_added"] = added
        return added

    def _poll_sync(self, source: str, entry: Dict[str, Any]) -> int:
        db = self.sources[source]()
        position = self.store.position(source)
        if position is None:
            # "From now": the top id, or 0 for an empty table -- so the first row
            # filed into an empty table is fed rather than taken for "now".
            latest = db.latest_dh_id()
            start = 0 if latest is None else int(latest)
            self.store.advance(source, start)
            self.store.set_floor(source, start)
            entry["position"] = start
            return 0
        entry["position"] = position
        floor = self.store.floor(source)
        if floor is None:
            # A place kept from before the floor existed: the look-back starts here.
            floor = int(position)
            self.store.set_floor(source, floor)
        added = self._late_photos(source, db, int(position), floor)
        batch = max(1, int(getattr(self.settings, "auto_watcher_batch", 10) or 10))
        rows = db.new_since(position, batch)
        self._last_batch[source] = len(rows)
        if not rows:
            return added
        # The Retail CRM app's call may have checked a visit before this read.
        keep = self._of_kind(source, db, rows) - _queued_already(self.jobs, rows)
        for v in rows:
            if v.dh_id in keep and (v.source_url or "").strip():
                self._add(source, v)
                added += 1
            self.store.advance(source, v.dh_id)
            entry["position"] = v.dh_id
        return added

    def _late_photos(self, source: str, db, position: int, floor: int) -> int:
        """Queue the visits behind `position` whose photograph came after the read.

        Only ones whose photograph never had an intake job: the subject is the
        visit, so the newest job's link says which of its photographs was queued.
        """
        lookback = max(0, int(getattr(self.settings, "auto_watcher_lookback", 0) or 0))
        low = max(floor, position - lookback)
        if lookback == 0 or low >= position:
            return 0
        rows = db.filed_between(low, position, lookback)
        queued = _queued_already(self.jobs, rows)
        late = [v for v in rows if v.dh_id not in queued]
        if not late:
            return 0
        if source == "decoy":
            keep = {v.dh_id for v in late}
        else:
            # Not `visits_of_kind`, which keeps everything when the lookup fails:
            # here that would queue every kind of account in the window at once.
            kind = self._account_kind()
            try:
                allowed = (db.dealers_of_kind([v.dealer_id for v in late if v.dealer_id], kind)
                           if kind > 0 else None)
            except Exception as exc:  # noqa: BLE001 -- the rows are still there next poll
                logger.warning("Feeder: the look-back could not read the accounts behind %d "
                               "visit(s) of %s, so it waits for the next poll: %s",
                               len(late), source, exc)
                return 0
            keep = ({v.dh_id for v in late} if allowed is None
                    else {v.dh_id for v in late if v.dealer_id and v.dealer_id in allowed})
        added = 0
        for v in late:
            if v.dh_id in keep and (v.source_url or "").strip():
                self._add(source, v)
                added += 1
        return added

    def _of_kind(self, source: str, db, rows) -> Set[int]:
        # The decoy table is never filtered by account type: a row there was filed
        # by hand, on purpose, on whatever account the person chose.
        if source == "decoy":
            return {row.dh_id for row in rows}
        keep, _dropped = visits_of_kind(db, rows, self._account_kind())
        return keep

    def _add(self, source: str, v) -> None:
        queue_visit(self.jobs, source, v)

    def skip_to_now(self) -> Dict[str, Optional[int]]:
        """Move every source's place to its newest visit, for a Start "from now".

        Never backwards. Raises when a source cannot be read, before the switch is
        touched. Synchronous: call it from a thread.
        """
        moved: Dict[str, Optional[int]] = {}
        for name, source in self.sources.items():
            latest = source().latest_dh_id()
            position = self.store.position(name)
            if latest is None:
                moved[name] = position
                continue
            target = max(int(latest), position or 0)
            self.store.advance(name, target)
            self.store.set_floor(name, target)
            self._entry(name)["position"] = target
            moved[name] = target
        return moved

    # --- the loop -------------------------------------------------------------

    def _switched_on(self) -> bool:
        return bool(self.store.switch()["enabled"])

    async def _poll_source(self, source: str) -> None:
        while True:
            full = False
            try:
                # Not the lease holder (a deploy overlap): no read, no move.
                # Off: our own one-row read, and nothing at all of the source.
                if (await asyncio.to_thread(self._lease_holds)
                        and await asyncio.to_thread(self._switched_on)):
                    await self.poll_once(source)
                    full = self._last_batch.get(source, 0) >= max(
                        1, int(getattr(self.settings, "auto_watcher_batch", 10) or 10))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- a loop that dies is worse than one that logs
                logger.exception("Feeder: polling %s failed; trying again", source)
                full = False
            if not full:
                await self._sleep(float(
                    getattr(self.settings, "auto_watcher_poll_interval_s", 5.0) or 5.0))

    def start(self) -> None:
        if any(not t.done() for t in self._tasks):
            return
        loop = asyncio.get_running_loop()
        self._tasks = [loop.create_task(self._poll_source(name), name=f"feeder-{name}")
                       for name in self.sources]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def status(self) -> Dict[str, Any]:
        return {name: {**self._entry(name), "standby": self._standby} for name in self.sources}


_feeder: Optional[Feeder] = None


def get_feeder() -> Feeder:
    global _feeder
    if _feeder is None:
        _feeder = Feeder()
    return _feeder


def reset_feeder() -> None:
    global _feeder
    _feeder = None

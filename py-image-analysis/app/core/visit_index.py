"""Where every visit was filed, indexed, in our own databases.

**Why it exists.** "Which photographs were filed within 300 m of this one" is the
first thing every upload asks, and the CRM could only answer it by scanning its
whole visit table: `latitude` and `longitude` are text there and unindexed, and
the query has to cast them on every one of 3.4 million rows. Measured at 1.97 s
a search over a warm connection (2026-10-13), on somebody else's database.

This keeps our own copy of exactly the visits that search may return -- a
photograph, a position, on or after `DB_MIN_DATE`, on an account of
`ACCOUNT_TYPE_ID` -- which was 284,993 rows when it was written:

    visit_points        one row per visit, indexed on (latitude, longitude)
    visit_index_state   how far that table is complete, and for which settings
    pia:geo:visits      the same positions as a Redis geo set, for the lookup

**Postgres is the record; Redis is the accelerator.** A search asks the geo set
for the visit ids in range and reads those rows from `visit_points`. When Redis
is down, empty or behind, the same rows come from `visit_points` by its own
index -- a few milliseconds slower and otherwise identical.

**Only trusted when complete.** A search over a partial index would silently
return fewer neighbours, and a missed neighbour is a missed fraud. So the index
answers only when its state row says it covers the settings in force; otherwise
`visits_in_box` here returns None and the caller scans the CRM as before.

**Kept current by re-reading the newest visits.** A visit row is written first
and its photograph link a moment later, so a sync that only read past its
high-water mark would never see that visit. Each `sync` re-reads the newest
`VISIT_INDEX_TAIL` ids, and `build` -- run nightly -- re-reads everything.
"""
import json
import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from app.config import get_settings
from app.core.geo import haversine_m
from app.core.visit_db import VisitDetail

logger = logging.getLogger(__name__)

__all__ = [
    "VisitIndex",
    "get_visit_index",
    "reset_visit_index",
    "visits_in_box",
    "details_for_links",
    "circle_around",
    "TABLE",
    "STATE_TABLE",
    "GEO_KEY",
]

TABLE = "visit_points"
STATE_TABLE = "visit_index_state"

# Outside the `pia:<area>:` prefixes `cache.invalidate` clears, on purpose: this
# is an index, not a cached answer, and no write to a record table may drop it.
GEO_KEY = "pia:geo:visits"
GEO_STATE_KEY = "pia:geo:visits:state"

COLUMNS = [
    "dh_id", "source_url", "visit_date", "entry_timestamp", "latitude", "longitude",
    "dealer_id", "post_user", "location",
]
_ARRAY_TYPES = [
    "bigint", "text", "text", "text", "double precision", "double precision",
    "text", "text", "text",
]

# Kept in step with `scripts/postgres_init.sql` by hand; this copy is the safety
# net, applied through `RecordDatabase.ensure_table`.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  dh_id           BIGINT           NOT NULL,
  source_url      TEXT             NOT NULL DEFAULT '',
  visit_date      TEXT             NULL,
  entry_timestamp TEXT             NULL,
  latitude        DOUBLE PRECISION NOT NULL,
  longitude       DOUBLE PRECISION NOT NULL,
  dealer_id       TEXT             NOT NULL DEFAULT '',
  post_user       TEXT             NOT NULL DEFAULT '',
  location        TEXT             NULL,
  PRIMARY KEY (dh_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_lat_lon ON {TABLE} (latitude, longitude);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer ON {TABLE} (dealer_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_url ON {TABLE} (source_url);"""

CREATE_STATE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
  name            TEXT        NOT NULL,
  low_dh_id       BIGINT      NOT NULL,
  high_dh_id      BIGINT      NOT NULL,
  account_type_id INTEGER     NOT NULL DEFAULT 0,
  min_date        TEXT        NOT NULL DEFAULT '',
  row_count       BIGINT      NOT NULL DEFAULT 0,
  synced_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (name)
);"""

_STATE_NAME = "visits"

# The most ids one geo lookup may hand to Postgres. A circle holding more than
# this is not a neighbourhood, and the box query answers it as well.
_MAX_GEO_IDS = 20000


def circle_around(min_lat: float, max_lat: float, min_lon: float, max_lon: float) -> Tuple[float, float, float]:
    """`(lat, lon, radius_m)` of the circle that contains the whole box.

    The geo set is asked for a circle and the caller wants a box, so the circle
    is drawn through the box's corners and the rows are narrowed to the box
    afterwards. A superset, never a subset.
    """
    lat = (min_lat + max_lat) / 2.0
    lon = (min_lon + max_lon) / 2.0
    radius = max(
        haversine_m(lat, lon, corner_lat, corner_lon)
        for corner_lat in (min_lat, max_lat)
        for corner_lon in (min_lon, max_lon)
    )
    return lat, lon, radius * 1.001 + 1.0


class VisitIndex:
    """The index. `db`, `crm` and `redis` are injected by the tests."""

    def __init__(self, db=None, crm=None, redis=None, settings=None):
        self._db = db
        self._crm = crm
        self._redis = redis
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self._synced_at = 0.0

    # --- what it is built for --------------------------------------------------

    def signature(self) -> Dict[str, Any]:
        """The settings an index is only valid for: change either and the rows
        it holds are the wrong rows."""
        return {
            "account_type_id": int(getattr(self.settings, "account_type_id", 0) or 0),
            "min_date": str(getattr(self.settings, "db_min_date", "") or "").strip(),
        }

    @property
    def db(self):
        if self._db is None:
            from app.core.record_db import get_record_db

            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._db.ensure_table(STATE_TABLE, CREATE_STATE_SQL)
        return self._db

    @property
    def crm(self):
        if self._crm is None:
            from app.core.visit_db import get_visit_db

            self._crm = get_visit_db()
        return self._crm

    # --- the Postgres touch points (replaced in tests) ---------------------------

    def _load_state(self) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(f"SELECT * FROM {STATE_TABLE} WHERE name = %s", (_STATE_NAME,))
        if row is None:
            return None
        return {
            "low": int(row["low_dh_id"]),
            "high": int(row["high_dh_id"]),
            "account_type_id": int(row["account_type_id"]),
            "min_date": str(row["min_date"] or ""),
            "rows": int(row["row_count"] or 0),
        }

    def _save_state(self, state: Dict[str, Any]) -> None:
        self.db.execute(
            f"INSERT INTO {STATE_TABLE} (name, low_dh_id, high_dh_id, account_type_id, min_date, "
            f"row_count, synced_at) VALUES (%s, %s, %s, %s, %s, %s, now()) "
            f"ON CONFLICT (name) DO UPDATE SET low_dh_id = EXCLUDED.low_dh_id, "
            f"high_dh_id = EXCLUDED.high_dh_id, account_type_id = EXCLUDED.account_type_id, "
            f"min_date = EXCLUDED.min_date, row_count = EXCLUDED.row_count, synced_at = now()",
            (_STATE_NAME, state["low"], state["high"], state["account_type_id"],
             state["min_date"], state["rows"]),
        )

    def _ids_between(self, after: int, upto: int) -> List[int]:
        rows = self.db.select(
            f"SELECT dh_id FROM {TABLE} WHERE dh_id > %s AND dh_id <= %s", (after, upto)
        )
        return [int(row["dh_id"]) for row in rows]

    def _replace_range(self, after: int, upto: int, visits: List[VisitDetail]) -> None:
        """Make the table hold exactly `visits` for `after < dh_id <= upto`.

        Delete-then-insert in one transaction, so a visit that stopped being
        eligible leaves with the chunk that no longer returns it. The insert is
        one statement over arrays: a row at a time took 2 ms each against stage,
        which is ten minutes for a build.
        """
        with self.db.transaction() as cursor:
            cursor.execute(f"DELETE FROM {TABLE} WHERE dh_id > %s AND dh_id <= %s", (after, upto))
            if visits:
                arrays = [
                    [one.dh_id for one in visits],
                    [one.source_url or "" for one in visits],
                    [one.visit_date for one in visits],
                    [one.entry_timestamp for one in visits],
                    [float(one.latitude) for one in visits],
                    [float(one.longitude) for one in visits],
                    [one.dealer_id or "" for one in visits],
                    [one.post_user or "" for one in visits],
                    [one.location for one in visits],
                ]
                unnest = ", ".join(f"%s::{kind}[]" for kind in _ARRAY_TYPES)
                cursor.execute(
                    f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) SELECT * FROM unnest({unnest})",
                    arrays,
                )

    def _drop_upto(self, dh_id: int) -> None:
        self.db.execute(f"DELETE FROM {TABLE} WHERE dh_id <= %s", (dh_id,))

    def _count(self) -> int:
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", default=0) or 0)

    def _box_rows(self, min_lat, max_lat, min_lon, max_lon, limit, ids=None) -> List[VisitDetail]:
        where = "latitude BETWEEN %s AND %s AND longitude BETWEEN %s AND %s"
        params: List[Any] = [min_lat, max_lat, min_lon, max_lon]
        floor = self.signature()["min_date"]
        if floor:
            # Rows a build under the filing-time floor let in stay in the table
            # until the next build; a search never hands them to the circle.
            where += " AND visit_date >= %s"
            params.append(floor)
        if ids is not None:
            where = "dh_id = ANY(%s) AND " + where
            params.insert(0, list(ids))
        sql = (
            f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE {where} "
            f"ORDER BY entry_timestamp DESC NULLS LAST, dh_id DESC"
        )
        if limit and int(limit) > 0:
            sql += " LIMIT %s"
            params.append(int(limit))
        return [_as_visit(row) for row in self.db.select(sql, params)]

    def _rows_for_links(self, links: List[str]) -> List[VisitDetail]:
        rows = self.db.select(
            f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE source_url = ANY(%s) ORDER BY dh_id",
            (list(links),),
        )
        return [_as_visit(row) for row in rows]

    def _points_after(self, after: int, limit: int) -> List[Tuple[int, float, float]]:
        rows = self.db.select(
            f"SELECT dh_id, latitude, longitude FROM {TABLE} WHERE dh_id > %s "
            f"ORDER BY dh_id LIMIT %s", (after, limit),
        )
        return [(int(row["dh_id"]), float(row["latitude"]), float(row["longitude"])) for row in rows]

    # --- whether it may answer ------------------------------------------------

    def state(self) -> Optional[Dict[str, Any]]:
        return self._load_state()

    def _covers(self, state: Optional[Dict[str, Any]]) -> bool:
        if not state:
            return False
        want = self.signature()
        return (
            state["account_type_id"] == want["account_type_id"]
            and state["min_date"] == want["min_date"]
        )

    def usable(self) -> bool:
        """Whether the index is complete for the settings in force."""
        return self._covers(self.state())

    # --- the visit behind a link ---------------------------------------------

    def details_for_urls(self, links: Iterable[str]) -> Dict[str, VisitDetail]:
        """The visit behind each link this index holds, keyed by the link.

        What `VisitDatabase.details_for_urls` answers by scanning all 3.3M rows of
        the CRM's visit table, because its link column has no index -- about four
        seconds a lookup, and more than two minutes when that server struggles.
        Here it is one indexed query. A link not held here is simply absent from
        the answer, and the caller scans the CRM for it as before; so unlike the
        circle, this needs no completeness check -- a visit row never changes,
        and a partial index answers fewer links, never wrong ones.
        """
        wanted = [link for link in dict.fromkeys(str(one or "").strip() for one in links) if link]
        if not wanted:
            return {}
        found: Dict[str, VisitDetail] = {}
        for visit in self._rows_for_links(wanted):
            # The lowest dh_id for a link filed twice, so the answer does not
            # depend on the order the server returned.
            found.setdefault(visit.source_url, visit)
        return found

    # --- filling it -------------------------------------------------------------

    def _chunk(self) -> int:
        return max(1, int(getattr(self.settings, "visit_index_chunk", 20000) or 20000))

    def _copy(self, after: int, upto: int, progress: Optional[Callable[[int, int, int], None]] = None) -> int:
        """Bring `after < dh_id <= upto` in line with the CRM. Returns rows held."""
        copied = 0
        size = self._chunk()
        start = after
        while start < upto:
            end = min(start + size, upto)
            visits = self.crm.eligible_between(start, end)
            before = set(self._ids_between(start, end))
            self._replace_range(start, end, visits)
            self._mirror_apply(before - {one.dh_id for one in visits}, visits)
            copied += len(visits)
            if progress is not None:
                progress(end, upto, copied)
            start = end
        return copied

    def build(self, progress: Optional[Callable[[int, int, int], None]] = None) -> Optional[Dict[str, Any]]:
        """Read every eligible visit from the CRM. The nightly reconcile, and the
        first fill. Returns the state it left, or None when there is nothing."""
        with self._lock:
            first, newest = self.crm.eligible_bounds()
            if first is None or newest is None:
                logger.warning("The visit index has nothing to build from: no eligible visit.")
                return None
            low = int(first) - 1
            # The mirror is not to be trusted while the table is being rewritten.
            self._mirror_forget_state()
            self._drop_upto(low)
            self._copy(low, int(newest), progress)
            state = {**self.signature(), "low": low, "high": int(newest), "rows": self._count()}
            self._save_state(state)
            self._synced_at = time.monotonic()
            self._mirror_rebuild(state)
            return state

    def sync(self) -> Optional[Dict[str, Any]]:
        """Pick up what was filed since, re-reading the newest ids. None when the
        index was never built for these settings -- that takes a `build`."""
        with self._lock:
            state = self.state()
            if not self._covers(state):
                return None
            tail = max(0, int(getattr(self.settings, "visit_index_tail", 2000) or 0))
            newest = self.crm.newest_dh_id()
            upto = max(state["high"], int(newest) if newest is not None else state["high"])
            start = max(state["low"], state["high"] - tail)
            mirrored = self._mirror_matches(state)
            self._mirror_forget_state()
            self._copy(start, upto)
            state = {**state, "high": upto, "rows": self._count()}
            self._save_state(state)
            self._synced_at = time.monotonic()
            if mirrored:
                self._mirror_save_state(state)
            return state

    def sync_if_stale(self, max_age_s: Optional[float] = None) -> None:
        """Sync when the last one in this process was longer ago than `max_age_s`."""
        age = float(max_age_s if max_age_s is not None
                    else getattr(self.settings, "visit_index_sync_every_s", 30.0))
        if time.monotonic() - self._synced_at >= age:
            try:
                self.sync()
            except Exception as exc:  # noqa: BLE001 -- a search must not fail on a sync
                logger.warning("The visit index could not be synced: %s", exc)

    # --- the search ---------------------------------------------------------------

    def visits_in_box(self, min_lat: float, max_lat: float, min_lon: float, max_lon: float,
                      limit: int = 0) -> Optional[List[VisitDetail]]:
        """Every indexed visit inside the box, newest first; None when the index
        may not answer and the caller has to ask the CRM."""
        state = self.state()
        if not self._covers(state):
            return None
        ids = self._geo_ids(state, min_lat, max_lat, min_lon, max_lon)
        return self._box_rows(min_lat, max_lat, min_lon, max_lon, limit, ids=ids)

    # --- the Redis mirror ---------------------------------------------------------

    def _client(self):
        if self._redis is not None:
            return self._redis
        if not bool(getattr(self.settings, "visit_index_redis", True)):
            return None
        from app.core import cache

        return cache._usable()

    def _mirror_failed(self, exc: Exception) -> None:
        if self._redis is None:
            from app.core import cache

            cache._failed(exc)
        else:
            logger.debug("Visit index mirror unavailable: %s", exc)

    @staticmethod
    def _mirror_stamp(state: Dict[str, Any]) -> str:
        return json.dumps({key: state[key] for key in
                           ("low", "high", "rows", "account_type_id", "min_date")}, sort_keys=True)

    def _mirror_matches(self, state: Optional[Dict[str, Any]]) -> bool:
        """Whether the geo set holds exactly what `visit_points` holds."""
        client = self._client()
        if client is None or not state:
            return False
        try:
            if client.get(GEO_STATE_KEY) != self._mirror_stamp(state):
                return False
            return int(client.zcard(GEO_KEY) or 0) == int(state["rows"])
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)
            return False

    def mirror_ready(self) -> bool:
        return self._mirror_matches(self.state())

    def _mirror_forget_state(self) -> None:
        client = self._client()
        if client is None:
            return
        try:
            client.delete(GEO_STATE_KEY)
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)

    def _mirror_save_state(self, state: Dict[str, Any]) -> None:
        client = self._client()
        if client is None:
            return
        try:
            client.set(GEO_STATE_KEY, self._mirror_stamp(state))
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)

    def _mirror_apply(self, removed: Iterable[int], added: List[VisitDetail]) -> None:
        """Carry one chunk's change into the geo set. A failure leaves the
        mirror's stamp cleared, so it is not used until `heal_mirror` rebuilds it."""
        client = self._client()
        if client is None:
            return
        try:
            removed = [str(one) for one in removed]
            for start in range(0, len(removed), 1000):
                client.zrem(GEO_KEY, *removed[start:start + 1000])
            for start in range(0, len(added), 1000):
                values: List[Any] = []
                for one in added[start:start + 1000]:
                    values.extend((float(one.longitude), float(one.latitude), str(one.dh_id)))
                client.geoadd(GEO_KEY, values)
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)

    def _mirror_rebuild(self, state: Dict[str, Any]) -> bool:
        """Fill the geo set from `visit_points` from nothing. About two seconds
        for 285,000 visits."""
        client = self._client()
        if client is None:
            return False
        try:
            client.delete(GEO_STATE_KEY)
            client.delete(GEO_KEY)
            after = state["low"]
            while True:
                points = self._points_after(after, 5000)
                if not points:
                    break
                values: List[Any] = []
                for dh_id, lat, lon in points:
                    values.extend((lon, lat, str(dh_id)))
                client.geoadd(GEO_KEY, values)
                after = points[-1][0]
            client.set(GEO_STATE_KEY, self._mirror_stamp(state))
            return True
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)
            return False

    def heal_mirror(self) -> bool:
        """Rebuild the geo set if it no longer matches. For the background loop."""
        state = self.state()
        if not self._covers(state) or self._mirror_matches(state):
            return False
        with self._lock:
            return self._mirror_rebuild(state)

    def _geo_ids(self, state, min_lat, max_lat, min_lon, max_lon) -> Optional[List[int]]:
        """The ids the geo set holds around the box, or None to use the table's
        own index -- when Redis is off, down, behind, or the circle is huge."""
        if not self._mirror_matches(state):
            return None
        lat, lon, radius = circle_around(min_lat, max_lat, min_lon, max_lon)
        try:
            members = self._client().geosearch(
                GEO_KEY, longitude=lon, latitude=lat, radius=radius, unit="m",
                count=_MAX_GEO_IDS + 1,
            )
        except Exception as exc:  # noqa: BLE001
            self._mirror_failed(exc)
            return None
        if len(members) > _MAX_GEO_IDS:
            return None
        return [int(member) for member in members]


def _as_visit(row: Dict[str, Any]) -> VisitDetail:
    return VisitDetail(
        source_url=row.get("source_url") or "",
        visit_date=row.get("visit_date"),
        entry_timestamp=row.get("entry_timestamp"),
        latitude=row.get("latitude"),
        longitude=row.get("longitude"),
        dealer_id=row.get("dealer_id") or None,
        post_user=row.get("post_user") or None,
        location=row.get("location"),
        dh_id=row.get("dh_id"),
    )


_index: Optional[VisitIndex] = None


def get_visit_index() -> Optional[VisitIndex]:
    """The index, or None when it is switched off or there is nowhere to keep it."""
    global _index
    settings = get_settings()
    if not bool(getattr(settings, "visit_index_enabled", True)):
        return None
    from app.core.record_db import record_db_enabled

    if not record_db_enabled(settings):
        return None
    if _index is None:
        _index = VisitIndex()
    return _index


def reset_visit_index() -> None:
    global _index
    _index = None


def details_for_links(links: Iterable[str]) -> Dict[str, VisitDetail]:
    """The visits this index holds for these links; {} when it cannot answer. Never raises."""
    try:
        index = get_visit_index()
        if index is None:
            return {}
        return index.details_for_urls(links)
    except Exception as exc:  # noqa: BLE001 -- the CRM scan is slower, never wrong
        logger.warning("The visit index could not look up links, scanning the CRM instead: %s", exc)
        return {}


def visits_in_box(crm, min_lat: float, max_lat: float, min_lon: float, max_lon: float,
                  limit: int = 0) -> List[VisitDetail]:
    """The location search's one door: the index when it can answer, the CRM's
    scan when it cannot. The answer is the same rows either way."""
    try:
        index = get_visit_index()
        if index is not None:
            index.sync_if_stale()
            found = index.visits_in_box(min_lat, max_lat, min_lon, max_lon, limit)
            if found is not None:
                return found
    except Exception as exc:  # noqa: BLE001 -- the scan is slower, never wrong
        logger.warning("The visit index could not answer, scanning the CRM instead: %s", exc)
    return crm.visits_in_box(min_lat, max_lat, min_lon, max_lon, limit=limit)

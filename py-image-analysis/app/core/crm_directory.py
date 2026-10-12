"""Our own copy of what the screens need from the CRM: dealers, employees, projects.

**Why it exists.** Our rows store ids -- `dealer_id`, `post_user`, `project_id` --
and the screens show names, states, places and sites. Those lived only in the
CRM's MySQL, so every page load asked the CRM, several times, over a fresh
connection each time; and a dealer-name search scanned 566,934 rows (37 s). The
CRM panel is fast partly because its screens read only its own tables. This is
that, for us: three small tables in our Postgres, and the screens read them.

    crm_dealers   dealer_id  -> the `dealer_master` profile (name, type, state,
                                address parts, registered fix) + newest project
    crm_users     emp_id     -> employee name
    crm_projects  project_id -> project name and site fields

**How they are filled.** Every lookup on the CRM side is a primary-key `IN (...)`
-- a lookup, never a scan:

- `remember(...)` fetches only the ids not already present, one batched query
  per kind, and stores them. Reads that meet an unknown id queue it (`enqueue`),
  and the background loop drains the queue (`drain_pending`) within seconds.
- `refresh_all()` re-reads every row once a day, so a rename reaches the screens.
- `scripts/backfill_crm_directory.py` covers every id already in our tables.

An id the CRM has no row for is stored with `found = false`, so it is not asked
again on every read; reads treat it as unknown. A screen shows a bare id for
anything not (yet) here -- what it showed before when the CRM could not answer.
"""
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db, record_db_enabled

logger = logging.getLogger(__name__)

__all__ = [
    "CrmDirectory",
    "get_crm_directory",
    "reset_crm_directory",
    "enqueue",
    "drain_pending",
    "DEALERS",
    "USERS",
    "PROJECTS",
]

DEALERS = "crm_dealers"
USERS = "crm_users"
PROJECTS = "crm_projects"

DEALER_COLUMNS = [
    "dealer_id", "dealer_name", "dealer_code", "account_type_id", "account_title",
    "dealer_type", "latitude", "longitude", "location", "area", "city", "pin_no",
    "state_id", "region", "other_brand", "steel_req", "d_status",
    "project_id", "project_count", "found", "refreshed_at",
]
USER_COLUMNS = ["emp_id", "name", "found", "refreshed_at"]
PROJECT_COLUMNS = [
    "project_id", "name", "area_sqft", "floors_estimated", "total_floor_raw",
    "crm_steel_kg", "found", "refreshed_at",
]

KEYS = {DEALERS: "dealer_id", USERS: "emp_id", PROJECTS: "project_id"}
COLUMNS = {DEALERS: DEALER_COLUMNS, USERS: USER_COLUMNS, PROJECTS: PROJECT_COLUMNS}

# Kept in step with `scripts/postgres_init.sql` by hand; this copy is the safety
# net, applied through `RecordDatabase.ensure_table`. Ids are TEXT on all three:
# they arrive as text from our own rows, and a numeric key would make every
# read cast.
CREATE_SQL = {
    DEALERS: f"""\
CREATE TABLE IF NOT EXISTS {DEALERS} (
  dealer_id       TEXT             NOT NULL,
  dealer_name     TEXT             NULL,
  dealer_code     TEXT             NULL,
  account_type_id INTEGER          NULL,
  account_title   TEXT             NULL,
  dealer_type     TEXT             NULL,
  latitude        DOUBLE PRECISION NULL,
  longitude       DOUBLE PRECISION NULL,
  location        TEXT             NULL,
  area            TEXT             NULL,
  city            TEXT             NULL,
  pin_no          TEXT             NULL,
  state_id        INTEGER          NULL,
  region          INTEGER          NULL,
  other_brand     TEXT             NULL,
  steel_req       TEXT             NULL,
  d_status        INTEGER          NULL,
  project_id      TEXT             NULL,
  project_count   INTEGER          NULL,
  found           BOOLEAN          NOT NULL DEFAULT TRUE,
  refreshed_at    TIMESTAMPTZ      NOT NULL DEFAULT now(),
  PRIMARY KEY (dealer_id)
);
CREATE INDEX IF NOT EXISTS {DEALERS}_idx_state ON {DEALERS} (state_id);""",
    USERS: f"""\
CREATE TABLE IF NOT EXISTS {USERS} (
  emp_id       TEXT        NOT NULL,
  name         TEXT        NULL,
  found        BOOLEAN     NOT NULL DEFAULT TRUE,
  refreshed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (emp_id)
);""",
    PROJECTS: f"""\
CREATE TABLE IF NOT EXISTS {PROJECTS} (
  project_id       TEXT             NOT NULL,
  name             TEXT             NULL,
  area_sqft        DOUBLE PRECISION NULL,
  floors_estimated INTEGER          NULL,
  total_floor_raw  INTEGER          NULL,
  crm_steel_kg     DOUBLE PRECISION NULL,
  found            BOOLEAN          NOT NULL DEFAULT TRUE,
  refreshed_at     TIMESTAMPTZ      NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id)
);""",
}

# How many ids go to the CRM in one `IN (...)`.
BATCH = 500


def _ids(values: Iterable[Any]) -> List[str]:
    """Distinct, stripped, non-empty ids as text, in first-seen order. A
    numeric id that arrives as `12.0` or `12` is the same id."""
    seen, out = set(), []
    for value in values or ():
        if value is None:
            continue
        text = str(value).strip()
        if text.endswith(".0") and text[:-2].isdigit():
            text = text[:-2]
        if not text or text in ("0", "None") or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _batches(ids: List[str], size: int = BATCH):
    for start in range(0, len(ids), size):
        yield ids[start:start + size]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- the queue of ids a read met and nobody has fetched yet ----------------------

_pending_lock = threading.Lock()
_pending: Dict[str, set] = {DEALERS: set(), USERS: set(), PROJECTS: set()}


def enqueue(dealers: Iterable[Any] = (), users: Iterable[Any] = (), projects: Iterable[Any] = ()) -> None:
    """Note ids to fetch. Cheap and never raises; the background loop fetches."""
    with _pending_lock:
        _pending[DEALERS].update(_ids(dealers))
        _pending[USERS].update(_ids(users))
        _pending[PROJECTS].update(_ids(projects))


def pending() -> Dict[str, int]:
    with _pending_lock:
        return {table: len(ids) for table, ids in _pending.items()}


def drain_pending(limit: int = BATCH) -> Dict[str, int]:
    """Fetch up to `limit` queued ids of each kind. For the background loop."""
    with _pending_lock:
        taken = {}
        for table, ids in _pending.items():
            chosen = list(ids)[:limit]
            ids.difference_update(chosen)
            taken[table] = chosen
    if not any(taken.values()):
        return {DEALERS: 0, USERS: 0, PROJECTS: 0}
    try:
        return get_crm_directory().remember(
            dealers=taken[DEALERS], users=taken[USERS], projects=taken[PROJECTS]
        )
    except Exception as exc:  # noqa: BLE001 -- put them back for the next round
        logger.warning("Could not fill the CRM directory: %s", exc)
        enqueue(taken[DEALERS], taken[USERS], taken[PROJECTS])
        return {DEALERS: 0, USERS: 0, PROJECTS: 0}


# --- the store ---------------------------------------------------------------------


class CrmDirectory:
    """The three tables. Reads are Postgres only; `remember` and `refresh_all`
    are the only methods that ask the CRM."""

    def __init__(self, db=None, visit_db=None):
        self._db = db
        self._visit_db = visit_db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        for table, sql in CREATE_SQL.items():
            self._db.ensure_table(table, sql)
        return self._db

    @property
    def visit_db(self):
        if self._visit_db is None:
            from app.core.visit_db import get_visit_db

            self._visit_db = get_visit_db()
        return self._visit_db

    # --- the three ways this touches Postgres (replaced in tests) -------------

    def _select_rows(self, table: str, ids: List[str]) -> List[Dict[str, Any]]:
        if not ids:
            return []
        return self.db.select(
            f"SELECT * FROM {table} WHERE {KEYS[table]} = ANY(%s)", (list(ids),)
        )

    def _present(self, table: str, ids: List[str]) -> set:
        if not ids:
            return set()
        key = KEYS[table]
        rows = self.db.select(f"SELECT {key} FROM {table} WHERE {key} = ANY(%s)", (list(ids),))
        return {str(row[key]) for row in rows}

    def _upsert(self, table: str, rows: List[Dict[str, Any]]) -> int:
        if not rows:
            return 0
        columns = COLUMNS[table]
        key = KEYS[table]
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * len(columns))}) "
            f"ON CONFLICT ({key}) DO UPDATE SET "
            + ", ".join(f"{column} = EXCLUDED.{column}" for column in columns if column != key)
        )
        return self.db.execute_many(sql, [[row.get(column) for column in columns] for row in rows])

    def _all_keys(self, table: str) -> List[str]:
        key = KEYS[table]
        return [str(row[key]) for row in self.db.select(f"SELECT {key} FROM {table} ORDER BY {key}")]

    # --- reads ------------------------------------------------------------------

    def _found(self, table: str, ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """Rows the CRM had, by id. Unknown ids are queued for the background
        fill; ids the CRM had no row for are simply absent."""
        wanted = _ids(ids)
        if not wanted:
            return {}
        rows = {str(row[KEYS[table]]): row for row in self._select_rows(table, wanted)}
        missing = [one for one in wanted if one not in rows]
        if missing:
            enqueue(**{_KIND[table]: missing})
        return {key: row for key, row in rows.items() if row.get("found")}

    def dealers(self, dealer_ids: Iterable[Any]):
        """`{dealer_id: DealerProfile}` -- the shape `VisitDatabase.dealer_profiles` returns."""
        from app.core.visit_db import DealerProfile

        fields = DealerProfile.__dataclass_fields__
        return {
            key: DealerProfile(**{name: row.get(name) for name in fields if name in row})
            for key, row in self._found(DEALERS, dealer_ids).items()
        }

    def dealer_names(self, dealer_ids: Iterable[Any]) -> Dict[str, str]:
        return {
            key: row["dealer_name"]
            for key, row in self._found(DEALERS, dealer_ids).items()
            if row.get("dealer_name")
        }

    def user_names(self, emp_ids: Iterable[Any]) -> Dict[str, str]:
        return {
            key: row["name"] for key, row in self._found(USERS, emp_ids).items() if row.get("name")
        }

    def project_names(self, project_ids: Iterable[Any]) -> Dict[str, str]:
        return {
            key: row["name"] for key, row in self._found(PROJECTS, project_ids).items() if row.get("name")
        }

    def project_sites(self, project_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """The shape `VisitDatabase.project_sites` returns."""
        sites = {}
        for key, row in self._found(PROJECTS, project_ids).items():
            sites[key] = {
                "project_id": int(key) if key.isdigit() else key,
                "name": row.get("name") or "",
                "area_sqft": row.get("area_sqft"),
                "floors_estimated": row.get("floors_estimated"),
                "total_floor_raw": row.get("total_floor_raw"),
                "crm_steel_kg": row.get("crm_steel_kg"),
            }
        return sites

    def projects_of_dealers(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """The shape `VisitDatabase.projects_of_dealers` returns: each account's
        newest project, its name, and how many it has."""
        found = {
            key: row for key, row in self._found(DEALERS, dealer_ids).items() if row.get("project_id")
        }
        names = self.project_names([row["project_id"] for row in found.values()])
        return {
            key: {
                "project_id": int(row["project_id"]) if str(row["project_id"]).isdigit() else row["project_id"],
                "name": names.get(str(row["project_id"])) or "",
                "projects": int(row.get("project_count") or 0),
            }
            for key, row in found.items()
        }

    def search_dealers(self, query: str, limit: int = 500) -> List[Dict[str, Any]]:
        """Dealers we have seen that `query` refers to. All digits is a number
        matched as a prefix; anything else is a name matched anywhere in it --
        never both, for the reason `dealer_search` gives."""
        text = str(query or "").strip()
        if not text:
            return []
        column, pattern = (
            ("dealer_id", f"{_escape_like(text)}%") if text.isdigit()
            else ("dealer_name", f"%{_escape_like(text)}%")
        )
        return self.db.select(
            f"SELECT dealer_id, dealer_name, account_type_id, account_title, state_id "
            f"FROM {DEALERS} WHERE found AND {column} ILIKE %s "
            f"ORDER BY dealer_name, dealer_id LIMIT %s",
            (pattern, int(limit)),
        )

    def search_users(self, query: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Employees we have seen that `query` refers to, by the same rule."""
        text = str(query or "").strip()
        if not text:
            return []
        column, pattern = (
            ("emp_id", f"{_escape_like(text)}%") if text.isdigit()
            else ("name", f"%{_escape_like(text)}%")
        )
        return self.db.select(
            f"SELECT emp_id, name FROM {USERS} WHERE found AND {column} ILIKE %s "
            f"ORDER BY name, emp_id LIMIT %s",
            (pattern, int(limit)),
        )

    def counts(self) -> Dict[str, int]:
        return {
            table: int(self.db.scalar(f"SELECT COUNT(*) FROM {table}", default=0) or 0)
            for table in (DEALERS, USERS, PROJECTS)
        }

    # --- writes: the only methods that ask the CRM --------------------------------

    def remember(self, dealers: Iterable[Any] = (), users: Iterable[Any] = (),
                 projects: Iterable[Any] = ()) -> Dict[str, int]:
        """Fetch and store the ids not already here. Returns rows written per table."""
        written = {DEALERS: 0, USERS: 0, PROJECTS: 0}
        dealer_ids = [one for one in _ids(dealers) if one not in self._present(DEALERS, _ids(dealers))]
        user_ids = [one for one in _ids(users) if one not in self._present(USERS, _ids(users))]
        project_ids = _ids(projects)
        project_ids = [one for one in project_ids if one not in self._present(PROJECTS, project_ids)]

        if dealer_ids:
            written[DEALERS], more_projects = self._fetch_dealers(dealer_ids)
            extra = [one for one in more_projects if one not in project_ids]
            project_ids += [one for one in extra if one not in self._present(PROJECTS, extra)]
        if user_ids:
            written[USERS] = self._fetch_users(user_ids)
        if project_ids:
            written[PROJECTS] = self._fetch_projects(project_ids)
        return written

    def refresh_all(self) -> Dict[str, int]:
        """Re-read every row from the CRM. Once a day, from the background loop."""
        written = {DEALERS: 0, USERS: 0, PROJECTS: 0}
        projects: List[str] = list(self._all_keys(PROJECTS))
        for chunk in _batches(self._all_keys(DEALERS)):
            count, more = self._fetch_dealers(chunk)
            written[DEALERS] += count
            projects.extend(one for one in more if one not in projects)
        for chunk in _batches(self._all_keys(USERS)):
            written[USERS] += self._fetch_users(chunk)
        for chunk in _batches(projects):
            written[PROJECTS] += self._fetch_projects(chunk)
        return written

    def _fetch_dealers(self, ids: List[str]):
        """Write the dealers' profiles and newest projects; return the project
        ids they named, so the caller can fetch those too."""
        now = _now()
        written, project_ids = 0, []
        for chunk in _batches(ids):
            profiles = self.visit_db.dealer_profiles(chunk)
            projects = self.visit_db.projects_of_dealers(chunk)
            rows = []
            for dealer_id in chunk:
                profile = profiles.get(dealer_id)
                project = projects.get(dealer_id) or {}
                row = {"dealer_id": dealer_id, "found": profile is not None, "refreshed_at": now}
                if profile is not None:
                    for column in DEALER_COLUMNS:
                        if hasattr(profile, column) and column != "dealer_id":
                            row[column] = getattr(profile, column)
                if project.get("project_id") is not None:
                    row["project_id"] = str(project["project_id"])
                    row["project_count"] = project.get("projects")
                    project_ids.append(str(project["project_id"]))
                rows.append(row)
            written += self._upsert(DEALERS, rows)
        return written, _ids(project_ids)

    def _fetch_users(self, ids: List[str]) -> int:
        now = _now()
        written = 0
        for chunk in _batches(ids):
            names = self.visit_db.user_names(chunk)
            written += self._upsert(USERS, [
                {"emp_id": one, "name": names.get(one), "found": one in names, "refreshed_at": now}
                for one in chunk
            ])
        return written

    def _fetch_projects(self, ids: List[str]) -> int:
        now = _now()
        written = 0
        for chunk in _batches(ids):
            sites = self.visit_db.project_sites(chunk)
            rows = []
            for one in chunk:
                site = sites.get(one) or {}
                rows.append({
                    "project_id": one,
                    "name": site.get("name") or None,
                    "area_sqft": site.get("area_sqft"),
                    "floors_estimated": site.get("floors_estimated"),
                    "total_floor_raw": site.get("total_floor_raw"),
                    "crm_steel_kg": site.get("crm_steel_kg"),
                    "found": one in sites,
                    "refreshed_at": now,
                })
            written += self._upsert(PROJECTS, rows)
        return written


class CrmPassThrough:
    """The same answers read straight from the CRM, for when there is no
    Postgres to keep a copy in -- which is how every screen worked before the
    directory. Also what the test suite uses, so a test's fake CRM reader
    answers the screens exactly as it always did."""

    @staticmethod
    def _crm():
        from app.core.visit_db import get_visit_db

        return get_visit_db()

    def dealers(self, dealer_ids):
        return self._crm().dealer_profiles(_ids(dealer_ids))

    def dealer_names(self, dealer_ids):
        return self._crm().dealer_names(_ids(dealer_ids))

    def user_names(self, emp_ids):
        return self._crm().user_names(_ids(emp_ids))

    def project_names(self, project_ids):
        return self._crm().project_names(_ids(project_ids))

    def project_sites(self, project_ids):
        return self._crm().project_sites(_ids(project_ids))

    def projects_of_dealers(self, dealer_ids):
        return self._crm().projects_of_dealers(_ids(dealer_ids))

    def search_dealers(self, query, limit=500):
        return [
            {"dealer_id": one.dealer_id, "dealer_name": getattr(one, "dealer_name", None)}
            for one in self._crm().dealers_matching(str(query or "").strip(), limit=limit)
        ]

    def search_users(self, query, limit=50):
        return [
            {"emp_id": str(one.emp_id), "name": getattr(one, "name", None)}
            for one in self._crm().users_matching(str(query or "").strip(), limit)
        ]

    def remember(self, dealers=(), users=(), projects=()):
        return {DEALERS: 0, USERS: 0, PROJECTS: 0}

    def refresh_all(self):
        return {DEALERS: 0, USERS: 0, PROJECTS: 0}

    def counts(self):
        return {DEALERS: 0, USERS: 0, PROJECTS: 0}


_KIND = {DEALERS: "dealers", USERS: "users", PROJECTS: "projects"}


def _escape_like(text: str) -> str:
    """A typed `%` or `_` matches itself, not everything."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_directory: Optional[CrmDirectory] = None


def get_crm_directory():
    """The directory, or the pass-through when there is no record database."""
    global _directory
    if not enabled():
        return CrmPassThrough()
    if _directory is None:
        _directory = CrmDirectory()
    return _directory


def reset_crm_directory() -> None:
    global _directory
    _directory = None
    with _pending_lock:
        for ids in _pending.values():
            ids.clear()


def enabled() -> bool:
    """Whether there is a Postgres to keep the directory in."""
    try:
        return record_db_enabled()
    except Exception:  # noqa: BLE001
        return False

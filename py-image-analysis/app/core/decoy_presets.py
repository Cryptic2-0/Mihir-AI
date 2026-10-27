"""The Decoy screen's two lists: ten decoy employees and ten decoy IHBs.

Filing a decoy the way a field user files a visit: pick the photograph, pick one
of the ten employees (who filed it), pick one of the ten IHBs (the account, and
where it is), upload. The screen sends the chosen employee and IHB as the
upload's own `post_user`, `dealer_id`, coordinates and address, which beat both
the link's visit row and the home site (app/api/v1/endpoints/decoy.py); the
feeder then queues it like any other visit.

Before these lists every forced decoy was filed at one home site under one
account, so the rules read every decoy as that dealer's own visit (same-account
rules only). Ten accounts and ten employees let a demo file the same photograph
for two accounts, or by two employees, as real reuse happens.

**Real or made up.** An IHB number may be a real IHB account -- then
`suggest_ihb` fills its place from its latest visit, and the decoy is compared
against that account's real history -- or one made up for a demonstration.
Likewise an employee.

**Shared, not per browser:** the record database, so the team sees one list.

**Or any real one, not saved.** `search_real_ihbs` and `search_real_employees`
search the whole CRM -- every IHB account in `dealer_master`, every employee --
for a decoy filed exactly as one of theirs: the real account at its own place,
by a real employee.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.record_db import get_record_db

__all__ = ["IHB_TABLE", "EMPLOYEE_TABLE", "CREATE_IHBS_SQL", "CREATE_EMPLOYEES_SQL",
           "MAX_PRESETS", "MAX_FOUND", "DecoyPresetsFull", "DecoyIhbStore", "DecoyEmployeeStore",
           "suggest_ihb", "suggest_employee", "search_real_ihbs", "search_real_employees"]

IHB_TABLE = "decoy_ihbs"
EMPLOYEE_TABLE = "decoy_employees"
MAX_PRESETS = 10
# A search box's worth of real accounts or employees.
MAX_FOUND = 50

# Kept in step with `scripts/postgres_init.sql` by hand; tests/test_record_db.py
# compares the two.
CREATE_IHBS_SQL = f"""\
CREATE TABLE IF NOT EXISTS {IHB_TABLE} (
  id          SERIAL            NOT NULL,
  dealer_id   VARCHAR(64)       NOT NULL,
  name        VARCHAR(120)      NOT NULL DEFAULT '',
  latitude    DOUBLE PRECISION  NOT NULL,
  longitude   DOUBLE PRECISION  NOT NULL,
  location    TEXT              NOT NULL DEFAULT '',
  created_at  TIMESTAMP         NULL,
  PRIMARY KEY (id)
);"""

CREATE_EMPLOYEES_SQL = f"""\
CREATE TABLE IF NOT EXISTS {EMPLOYEE_TABLE} (
  id          SERIAL        NOT NULL,
  post_user   VARCHAR(64)   NOT NULL,
  name        VARCHAR(120)  NOT NULL DEFAULT '',
  created_at  TIMESTAMP     NULL,
  PRIMARY KEY (id)
);"""


class DecoyPresetsFull(ValueError):
    """The eleventh: remove one first."""


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class _PresetStore:
    """One list of at most ten, keyed by `key` (the account, or the employee)."""

    table = ""
    create_sql = ""
    key = ""
    columns: tuple = ()

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(self.table, self.create_sql)
        return self._db

    def _row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        return {"id": int(row["id"]), **{column: row[column] for column in self.columns}}

    def all(self) -> List[Dict[str, Any]]:
        """Every saved one, in the order they were added."""
        return [self._row(row) for row in self.db.select(
            f"SELECT id, {', '.join(self.columns)} FROM {self.table} ORDER BY id", ())]

    def _insert(self, values: Dict[str, Any]) -> Dict[str, Any]:
        db = self.db
        refused = ""
        saved = None
        with db.transaction() as cursor:
            # Serialise adds: two people saving the tenth must not make eleven.
            cursor.execute(f"LOCK TABLE {self.table} IN SHARE ROW EXCLUSIVE MODE")
            cursor.execute(f"SELECT count(*) AS n FROM {self.table}")
            if int(cursor.fetchone()["n"]) >= MAX_PRESETS:
                refused = "full"
            else:
                cursor.execute(f"SELECT 1 FROM {self.table} WHERE {self.key} = %s",
                               (values[self.key],))
                if cursor.fetchone():
                    refused = "duplicate"
                else:
                    names = list(values) + ["created_at"]
                    cursor.execute(
                        f"INSERT INTO {self.table} ({', '.join(names)}) "
                        f"VALUES ({', '.join(['%s'] * len(names))}) "
                        f"RETURNING id, {', '.join(self.columns)}",
                        (*values.values(), _now()))
                    saved = self._row(cursor.fetchone())
        # Raised outside the transaction: it re-raises anything inside it as a
        # database error, and these are the caller's 400, not a 502.
        if refused == "full":
            raise DecoyPresetsFull(f"{MAX_PRESETS} are saved already; remove one to add another")
        if refused == "duplicate":
            raise ValueError(f"{values[self.key]} is saved already")
        return saved

    def remove(self, preset_id: int) -> bool:
        return bool(self.db.select(f"DELETE FROM {self.table} WHERE id = %s RETURNING id",
                                   (int(preset_id),)))


class DecoyIhbStore(_PresetStore):
    """Ten IHB accounts, each at a place: what a decoy is filed under, and where."""

    table = IHB_TABLE
    create_sql = CREATE_IHBS_SQL
    key = "dealer_id"
    columns = ("dealer_id", "name", "latitude", "longitude", "location")

    def add(self, dealer_id: Any, name: Any, latitude: Any, longitude: Any,
            location: Any = "") -> Dict[str, Any]:
        account = _text(dealer_id, 64)
        if not account:
            raise ValueError("An IHB needs its account number")
        try:
            lat, lon = float(latitude), float(longitude)
        except (TypeError, ValueError):
            raise ValueError("Latitude and longitude must be numbers") from None
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
            raise ValueError("Latitude must be within ±90 and longitude within ±180")
        return self._insert({"dealer_id": account, "name": _text(name, 120), "latitude": lat,
                             "longitude": lon, "location": str(location or "").strip()})


class DecoyEmployeeStore(_PresetStore):
    """Ten field employees: who a decoy is filed by."""

    table = EMPLOYEE_TABLE
    create_sql = CREATE_EMPLOYEES_SQL
    key = "post_user"
    columns = ("post_user", "name")

    def add(self, post_user: Any, name: Any = "") -> Dict[str, Any]:
        employee = _text(post_user, 64)
        if not employee:
            raise ValueError("An employee needs their id")
        return self._insert({"post_user": employee, "name": _text(name, 120)})


def _directory_names(kind: str, keys: List[str]) -> Dict[str, str]:
    """Names from the CRM directory, by key. Never fatal: missing ones are absent."""
    if not keys:
        return {}
    try:
        from app.core.crm_directory import get_crm_directory

        directory = get_crm_directory()
        names = directory.dealer_names(keys) if kind == "dealer" else directory.user_names(keys)
        return {str(key): str(name) for key, name in names.items() if name}
    except Exception:  # noqa: BLE001 -- a name is a courtesy
        return {}


def _directory_name(kind: str, key: str) -> str:
    """A name from the CRM directory, or "". Never fatal."""
    return _directory_names(kind, [key]).get(key, "")


def _crm():
    """The CRM's visit database. A function, so a test can hand in a fake."""
    from app.core.visit_db import get_visit_db

    return get_visit_db()


def _usable(latitude: Any, longitude: Any) -> bool:
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return False
    # 0,0 is how an account with no point is stored, not a place in the sea.
    return (lat, lon) != (0.0, 0.0) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def _places(keys: List[str], db, crm) -> Dict[str, Dict[str, Any]]:
    """Each account's place: its latest visit's (what a real upload for it
    carries), else its own point in `dealer_master`. Accounts with neither are
    absent: there is nowhere to file them."""
    places: Dict[str, Dict[str, Any]] = {}
    if not keys:
        return places
    for row in db.select(
        "SELECT DISTINCT ON (dealer_id) dealer_id, latitude, longitude, location "
        "FROM visit_points WHERE dealer_id = ANY(%s) ORDER BY dealer_id, dh_id DESC", (keys,)):
        if _usable(row["latitude"], row["longitude"]):
            places[str(row["dealer_id"])] = {"latitude": float(row["latitude"]),
                                             "longitude": float(row["longitude"]),
                                             "location": str(row["location"] or "")}
    missing = [key for key in keys if key not in places]
    for key, profile in (crm.dealer_profiles(missing) if missing else {}).items():
        if _usable(profile.latitude, profile.longitude):
            places[str(key)] = {"latitude": float(profile.latitude),
                                "longitude": float(profile.longitude),
                                "location": str(profile.location or "")}
    return places


def search_real_ihbs(query: str, limit: int = 20, *, db=None, crm=None) -> List[Dict[str, Any]]:
    """Any IHB account in the CRM the text refers to, at its place.

    All digits is an account number matched as a prefix; anything else is part of
    a name. `dealers_matching` keeps to the IHB account type, so nothing else can
    be offered. `visits` is its IHB visits since the date floor, 0 for an account
    with none.
    """
    text = _text(query, 120)
    if not text:
        return []
    db = db or get_record_db()
    crm = crm or _crm()
    found = crm.dealers_matching(text, max(1, min(int(limit), MAX_FOUND)))
    keys = [str(one.dealer_id) for one in found]
    places = _places(keys, db, crm)
    counts = {
        str(row["dealer_id"]): int(row["n"])
        for row in db.select("SELECT dealer_id, count(*) AS n FROM visit_points "
                             "WHERE dealer_id = ANY(%s) GROUP BY dealer_id", (keys,))
    } if keys else {}
    return [
        {"dealer_id": key, "name": str(one.dealer_name or ""), **places[key],
         "visits": counts.get(key, 0)}
        for key, one in zip(keys, found)
        if key in places
    ]


def search_real_employees(query: str, limit: int = 20, *, crm=None) -> List[Dict[str, Any]]:
    """Any employee in the CRM the text refers to, most active first."""
    text = _text(query, 120)
    if not text:
        return []
    crm = crm or _crm()
    return [
        {"post_user": str(one.emp_id), "name": str(one.name or ""), "visits": int(one.visits or 0)}
        for one in crm.users_matching(text, max(1, min(int(limit), MAX_FOUND)))
    ]


def suggest_ihb(dealer_id: str, *, db=None, crm=None) -> Optional[Dict[str, Any]]:
    """A real IHB's place -- its latest visit's, else its own point in the CRM --
    and its name. None when it has neither."""
    key = _text(dealer_id, 64)
    if not key:
        return None
    db = db or get_record_db()
    crm = crm or _crm()
    place = _places([key], db, crm).get(key)
    if place is None:
        return None
    return {"dealer_id": key, "name": _directory_name("dealer", key), **place}


def suggest_employee(post_user: str) -> Optional[Dict[str, Any]]:
    """A real employee's name from the CRM directory. None when it has none."""
    key = _text(post_user, 64)
    name = _directory_name("user", key) if key else ""
    return {"post_user": key, "name": name} if name else None

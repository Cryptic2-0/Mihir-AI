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

**Or a real one, not saved.** `search_real_ihbs` and `search_real_employees`
offer the accounts and field users of real IHB visits -- the visit index, so
only what a real upload could carry -- for a decoy filed exactly as one of
theirs: the real account at the place of its latest visit, by a real employee.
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
# How many directory names a name search narrows the visit index by.
_NAMED = 500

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


def _named(kind: str, text: str) -> List[str]:
    """Keys whose directory name contains `text`. The directory is our own copy,
    so this is a Postgres read, not a scan of the CRM."""
    from app.core.crm_directory import get_crm_directory

    directory = get_crm_directory()
    if kind == "dealer":
        return [str(row["dealer_id"]) for row in directory.search_dealers(text, _NAMED)]
    return [str(row["emp_id"]) for row in directory.search_users(text, _NAMED)]


def _busiest(db, column: str, text: str, limit: int) -> List[Dict[str, Any]]:
    """`column` values in the visit index the text refers to, most visits first.

    All digits is a number matched as a prefix; anything else is a name, looked
    up in the directory -- never both, for the reason `crm_directory` gives.
    """
    if text.isdigit():
        where, params = f"{column} LIKE %s", (f"{text}%",)
    else:
        keys = _named("dealer" if column == "dealer_id" else "user", text)
        if not keys:
            return []
        where, params = f"{column} = ANY(%s)", (keys,)
    return db.select(
        f"SELECT {column} AS key, count(*) AS visits FROM visit_points WHERE {where} "
        f"GROUP BY {column} ORDER BY visits DESC, {column} LIMIT %s",
        (*params, limit),
    )


def search_real_ihbs(query: str, limit: int = 20, *, db=None) -> List[Dict[str, Any]]:
    """Real IHB accounts the text refers to, each at the place of its latest visit.

    Only accounts in the visit index -- IHB visits since the date floor -- because
    those are the ones a real upload comes from, and each has a real place: the
    account's stored point, which every real upload for it carries.
    """
    db = db or get_record_db()
    text = _text(query, 120)
    if not text:
        return []
    found = _busiest(db, "dealer_id", text, max(1, min(int(limit), MAX_FOUND)))
    keys = [str(row["key"]) for row in found]
    if not keys:
        return []
    places = {
        str(row["dealer_id"]): row
        for row in db.select(
            "SELECT DISTINCT ON (dealer_id) dealer_id, latitude, longitude, location "
            "FROM visit_points WHERE dealer_id = ANY(%s) ORDER BY dealer_id, dh_id DESC",
            (keys,),
        )
    }
    names = _directory_names("dealer", keys)
    return [
        {"dealer_id": key, "name": names.get(key, ""), "latitude": float(places[key]["latitude"]),
         "longitude": float(places[key]["longitude"]),
         "location": str(places[key]["location"] or ""), "visits": int(row["visits"])}
        for key, row in zip(keys, found)
        if key in places
    ]


def search_real_employees(query: str, limit: int = 20, *, db=None) -> List[Dict[str, Any]]:
    """Real field employees the text refers to: the ones who file IHB visits."""
    db = db or get_record_db()
    text = _text(query, 120)
    if not text:
        return []
    found = _busiest(db, "post_user", text, max(1, min(int(limit), MAX_FOUND)))
    keys = [str(row["key"]) for row in found]
    names = _directory_names("user", keys)
    return [
        {"post_user": key, "name": names.get(key, ""), "visits": int(row["visits"])}
        for key, row in zip(keys, found)
    ]


def suggest_ihb(dealer_id: str, *, db=None) -> Optional[Dict[str, Any]]:
    """A real IHB's place, from its latest visit in the index, and its name. None
    when the index holds no visit of that account."""
    db = db or get_record_db()
    key = _text(dealer_id, 64)
    rows = db.select("SELECT latitude, longitude, location FROM visit_points WHERE dealer_id = %s "
                     "ORDER BY dh_id DESC LIMIT 1", (key,)) if key else []
    if not rows:
        return None
    return {"dealer_id": key, "name": _directory_name("dealer", key),
            "latitude": float(rows[0]["latitude"]), "longitude": float(rows[0]["longitude"]),
            "location": str(rows[0]["location"] or "")}


def suggest_employee(post_user: str) -> Optional[Dict[str, Any]]:
    """A real employee's name from the CRM directory. None when it has none."""
    key = _text(post_user, 64)
    name = _directory_name("user", key) if key else ""
    return {"post_user": key, "name": name} if name else None

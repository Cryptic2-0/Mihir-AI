"""Saved decoy coordinates: up to ten named places a decoy can be filed at.

A decoy filed with no place of its own is put at the one home site
(`decoy._stand_in`), so every such decoy is a visit to the same spot. That is
right for a sequence about one site and wrong for mimicking real uploads, which
come from many places. These are the places a person keeps to hand on the Decoy
screen -- "Salt Lake", "Howrah plot 4" -- and picks per upload; the screen sends
the chosen place's coordinates as the upload's own, which beat the home site.

**Shared, not per browser.** The team demonstrates from different machines, and a
place saved by one should be there for the next, so they live in the record
database rather than in browser storage.

**Ten, and only coordinates.** The dealer is still typed per upload or borrowed
from the home site; a saved place is a point on the map with a name.
"""
from datetime import datetime
from typing import Any, Dict, List

from app.core.record_db import get_record_db

__all__ = ["TABLE", "CREATE_TABLE_SQL", "MAX_SITES", "DecoySiteStore", "DecoySitesFull",
           "get_decoy_site_store"]

TABLE = "decoy_sites"
MAX_SITES = 10
MAX_NAME = 80

# Kept in step with `scripts/postgres_init.sql` by hand; tests/test_record_db.py
# compares the two.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  site_id     SERIAL            NOT NULL,
  name        VARCHAR(80)       NOT NULL,
  latitude    DOUBLE PRECISION  NOT NULL,
  longitude   DOUBLE PRECISION  NOT NULL,
  created_at  TIMESTAMP         NULL,
  PRIMARY KEY (site_id)
);"""


class DecoySitesFull(ValueError):
    """The eleventh place: remove one first."""


def _clean(name: Any, latitude: Any, longitude: Any):
    text = " ".join(str(name or "").split())[:MAX_NAME]
    if not text:
        raise ValueError("A saved place needs a name")
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        raise ValueError("Latitude and longitude must be numbers") from None
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise ValueError("Latitude must be within ±90 and longitude within ±180")
    return text, lat, lon


def _row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"site_id": int(row["site_id"]), "name": row["name"],
            "latitude": float(row["latitude"]), "longitude": float(row["longitude"])}


class DecoySiteStore:
    """The `decoy_sites` table. `db` is injected by the tests."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def all(self) -> List[Dict[str, Any]]:
        """Every saved place, in the order they were added."""
        return [_row(row) for row in self.db.select(
            f"SELECT site_id, name, latitude, longitude FROM {TABLE} ORDER BY site_id", ())]

    def add(self, name: Any, latitude: Any, longitude: Any) -> Dict[str, Any]:
        """Save a place. Raises DecoySitesFull at ten, ValueError on a bad one."""
        text, lat, lon = _clean(name, latitude, longitude)
        db = self.db
        saved = None
        with db.transaction() as cursor:
            # Serialise adds, so two people saving the tenth place cannot make eleven.
            cursor.execute(f"LOCK TABLE {TABLE} IN SHARE ROW EXCLUSIVE MODE")
            cursor.execute(f"SELECT count(*) AS n FROM {TABLE}")
            if int(cursor.fetchone()["n"]) < MAX_SITES:
                cursor.execute(
                    f"INSERT INTO {TABLE} (name, latitude, longitude, created_at) "
                    "VALUES (%s, %s, %s, %s) RETURNING site_id, name, latitude, longitude",
                    (text, lat, lon, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                saved = _row(cursor.fetchone())
        # Raised outside: the transaction re-raises anything inside it as a
        # database error, and a full list is the caller's 400, not a 502.
        if saved is None:
            raise DecoySitesFull(f"{MAX_SITES} places are saved already; remove one to add another")
        return saved

    def update(self, site_id: int, name: Any, latitude: Any, longitude: Any) -> Dict[str, Any]:
        """Rename or move a place. Raises KeyError when it is not there."""
        text, lat, lon = _clean(name, latitude, longitude)
        rows = self.db.select(
            f"UPDATE {TABLE} SET name = %s, latitude = %s, longitude = %s WHERE site_id = %s "
            "RETURNING site_id, name, latitude, longitude", (text, lat, lon, int(site_id)))
        if not rows:
            raise KeyError(site_id)
        return _row(rows[0])

    def remove(self, site_id: int) -> bool:
        """Forget a place. Decoys already filed there keep their coordinates."""
        return bool(self.db.select(f"DELETE FROM {TABLE} WHERE site_id = %s RETURNING site_id",
                                   (int(site_id),)))


def get_decoy_site_store() -> DecoySiteStore:
    return DecoySiteStore()

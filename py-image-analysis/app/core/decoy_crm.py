"""The Decoy screen, filing into the CRM itself.

A photograph uploaded on the screen becomes a real `dealerhistory` visit: the row
the Retail CRM app would have written, under a real IHB account, by a real field
employee, at the account's place. Nothing downstream knows it is a decoy -- the
feeder reads it off the CRM like any other upload, so it is checked exactly as one
is. The decoy table (`app/core/decoy_db.py`) could only imitate that.

**The photograph lives here.** A CRM row carries a link and this service cannot
write to the CRM's S3 bucket, so the bytes are kept on our row and the link is
this service's own public photo route (`PHOTO_PATH`). The CRM's screens load it
from there; the pipeline reads the same bytes straight out of the row
(`app/core/image_fetch.py`), never over HTTP to itself.

**Only what the CRM will feed.** The feeder takes IHB visits only, so the account
must be an IHB in `dealer_master`, the employee one the CRM knows, and the date at
or after the date floor. Anything else would be a row written into somebody
else's database that nothing ever checks.

**Every row it wrote, it can take back.** Our row keeps the CRM `dh_id` and the
link; removing a decoy deletes that CRM row (matched on both, so nothing else can
go), its copy in the visit index and its waiting jobs. Verdicts already reached
stay, as they do for any upload.
"""
import logging
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings
from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

__all__ = ["TABLE", "CREATE_TABLE_SQL", "PHOTO_PATH", "DecoyCrmError", "DecoyCrmStore",
           "get_decoy_crm_store", "photo_link", "upload_id_of"]

TABLE = "decoy_crm_uploads"

# Kept in step with `scripts/postgres_init.sql` by hand; tests/test_record_db.py
# compares the two.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  id          SERIAL            NOT NULL,
  crm_dh_id   BIGINT            NULL,
  dealer_id   VARCHAR(64)       NOT NULL,
  post_user   VARCHAR(64)       NOT NULL,
  visit_date  VARCHAR(10)       NOT NULL,
  latitude    DOUBLE PRECISION  NOT NULL,
  longitude   DOUBLE PRECISION  NOT NULL,
  location    TEXT              NOT NULL DEFAULT '',
  note        TEXT              NOT NULL DEFAULT '',
  photo       BYTEA             NOT NULL,
  photo_mime  VARCHAR(64)       NOT NULL DEFAULT 'image/jpeg',
  photo_url   TEXT              NOT NULL DEFAULT '',
  filed_at    TIMESTAMP         NULL,
  PRIMARY KEY (id)
);"""

PHOTO_PATH = "/api/v1/decoy/crm/{id}/photo"
_PHOTO_LINK = re.compile(r"/api/v1/decoy/crm/(\d+)/photo$")

# What the CRM's own screens show for the visit. Real remarks open the same way;
# "Decoy test" is there so a person reading the stage CRM can tell it apart.
_REMARKS = "<b>Discussion:&nbsp;</b>Others Discussion(Decoy test{note})"

_LISTED = ("id", "crm_dh_id", "dealer_id", "post_user", "visit_date", "latitude", "longitude",
           "location", "note", "photo_url", "filed_at")


class DecoyCrmError(ValueError):
    """A filing the CRM would never feed, and why."""


def photo_link(base_url: str, upload_id: int) -> str:
    """The link the CRM row carries: this service's public photo route."""
    return str(base_url or "").rstrip("/") + PHOTO_PATH.format(id=int(upload_id))


def upload_id_of(url: str) -> Optional[int]:
    """The upload behind one of our photo links, or None for any other link."""
    found = _PHOTO_LINK.search(str(url or "").strip())
    return int(found.group(1)) if found else None


def _digits(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not text.isdigit():
        raise DecoyCrmError(f"Choose the {what}: the CRM keeps it as a number.")
    return text


def _day(value: Any, floor: str) -> str:
    text = str(value or "").strip()
    try:
        day = date.fromisoformat(text) if text else date.today()
    except ValueError:
        raise DecoyCrmError(f"{text!r} is not a date (YYYY-MM-DD).") from None
    if day > date.today():
        raise DecoyCrmError("A visit cannot be dated in the future.")
    if floor and day.isoformat() < floor:
        raise DecoyCrmError(f"Visits before {floor} are below the date floor, so nothing would check it.")
    return day.isoformat()


class DecoyCrmStore:
    """Our record of each decoy filed into the CRM, with its photograph."""

    def __init__(self, db=None, crm=None, jobs=None, settings=None):
        self._db = db
        self._crm = crm
        self._jobs = jobs
        self.settings = settings or get_settings()

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    @property
    def crm(self):
        if self._crm is None:
            from app.core.visit_db import get_visit_db

            self._crm = get_visit_db()
        return self._crm

    @property
    def jobs(self):
        if self._jobs is None:
            from app.core.job_store import get_job_store

            self._jobs = get_job_store()
        return self._jobs

    # --- filing ------------------------------------------------------------------

    def check(self, dealer_id: Any, post_user: Any, visit_date: Any) -> Tuple[str, str, str]:
        """The account, employee and date, as the CRM will hold them -- or why not."""
        account = _digits(dealer_id, "IHB")
        employee = _digits(post_user, "employee")
        day = _day(visit_date, str(getattr(self.settings, "db_min_date", "") or ""))
        crm = self.crm
        if account not in crm.dealers_of_kind([account], crm.account_kind):
            raise DecoyCrmError(f"{account} is not an IHB account in the CRM. The feeder takes "
                                "IHB visits only, so it would never be checked.")
        if crm.field_user(int(employee)) is None:
            raise DecoyCrmError(f"The CRM knows no field employee {employee}.")
        return account, employee, day

    def file(self, *, photo: bytes, photo_mime: str, dealer_id: Any, post_user: Any,
             visit_date: Any = "", latitude: Optional[float] = None,
             longitude: Optional[float] = None, location: str = "", note: str = "",
             base_url: str) -> Dict[str, Any]:
        """Write the visit into the CRM and keep our record of it. Returns the record."""
        account, employee, day = self.check(dealer_id, post_user, visit_date)
        if latitude is None or longitude is None:
            from app.core.decoy_presets import suggest_ihb

            # The account's stored point, which every real upload for it carries.
            place = suggest_ihb(account, db=self.db)
            if place is None:
                raise DecoyCrmError(f"IHB {account} has no visit since the date floor to take "
                                    "its place from; send its latitude and longitude.")
            latitude, longitude = place["latitude"], place["longitude"]
            location = location or place["location"]
        lat, lon = float(latitude), float(longitude)
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
            raise DecoyCrmError("Latitude must be within ±90 and longitude within ±180.")
        text = " ".join(str(note or "").split())

        db = self.db
        upload_id = int(db.select(
            f"INSERT INTO {TABLE} (dealer_id, post_user, visit_date, latitude, longitude, location, "
            f"note, photo, photo_mime, filed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            f"RETURNING id",
            (account, employee, day, lat, lon, str(location or "").strip(), text, photo,
             photo_mime or "image/jpeg", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )[0]["id"])
        # The link is on our row BEFORE the CRM row exists: the feeder can pick the
        # visit up the moment it is written, and the photo must already resolve.
        link = photo_link(base_url, upload_id)
        db.execute(f"UPDATE {TABLE} SET photo_url = %s WHERE id = %s", (link, upload_id))
        try:
            dh_id = self.crm.insert_visit(
                dealer_id=account, post_user=employee, visit_date=day, latitude=lat,
                longitude=lon, location=str(location or "").strip(), link=link,
                remarks=_REMARKS.format(note=f": {text}" if text else "")[:1000],
            )
        except Exception:
            db.execute(f"DELETE FROM {TABLE} WHERE id = %s", (upload_id,))
            raise
        db.execute(f"UPDATE {TABLE} SET crm_dh_id = %s WHERE id = %s", (dh_id, upload_id))
        logger.info("Decoy %s filed into the CRM as visit %s (IHB %s, employee %s)",
                    upload_id, dh_id, account, employee)
        return self.get(upload_id)

    # --- reading -----------------------------------------------------------------

    def _row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = {column: row.get(column) for column in _LISTED}
        out["filed_at"] = str(out["filed_at"] or "")[:19]
        return out

    def get(self, upload_id: int) -> Optional[Dict[str, Any]]:
        rows = self.db.select(f"SELECT {', '.join(_LISTED)} FROM {TABLE} WHERE id = %s",
                              (int(upload_id),))
        return self._row(rows[0]) if rows else None

    def all(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """Newest first, without the photographs."""
        return [self._row(row) for row in self.db.select(
            f"SELECT {', '.join(_LISTED)} FROM {TABLE} ORDER BY id DESC LIMIT %s OFFSET %s",
            (int(limit), int(offset)))]

    def count(self) -> int:
        return int(self.db.select(f"SELECT count(*) AS n FROM {TABLE}", ())[0]["n"])

    def photo(self, upload_id: int) -> Tuple[Optional[bytes], str]:
        rows = self.db.select(f"SELECT photo, photo_mime FROM {TABLE} WHERE id = %s",
                              (int(upload_id),))
        if not rows:
            return None, ""
        return bytes(rows[0]["photo"]), str(rows[0]["photo_mime"] or "image/jpeg")

    def photo_for_link(self, url: str) -> Optional[Tuple[bytes, str]]:
        """The bytes behind a link this store wrote into the CRM -- the exact link,
        so a look-alike on another host is fetched like any other link."""
        upload_id = upload_id_of(url)
        if upload_id is None:
            return None
        rows = self.db.select(f"SELECT photo, photo_mime, photo_url FROM {TABLE} WHERE id = %s",
                              (upload_id,))
        if not rows or rows[0]["photo_url"] != str(url).strip():
            return None
        return bytes(rows[0]["photo"]), str(rows[0]["photo_mime"] or "image/jpeg")

    def outcomes(self, dh_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        """What the queues made of each filed visit: its latest job, and its verdict.
        A courtesy: unreadable is empty, never an error."""
        ids = [int(one) for one in dh_ids if one]
        if not ids:
            return {}
        from app.core.job_store import TABLE as JOBS
        from app.core.submission_verdict import TABLE as VERDICTS

        found: Dict[int, Dict[str, Any]] = {}
        try:
            for row in self.db.select(
                f"SELECT DISTINCT ON (dh_id) dh_id, step, state, outcome, last_error FROM {JOBS} "
                f"WHERE dh_id = ANY(%s) ORDER BY dh_id, job_id DESC", (ids,)):
                found[int(row["dh_id"])] = {"step": row["step"], "state": row["state"],
                                            "outcome": row["outcome"] or "",
                                            "error": str(row["last_error"] or "")[:300]}
            for row in self.db.select(
                f"SELECT DISTINCT ON (dh_id) dh_id, state, fraud FROM {VERDICTS} "
                f"WHERE dh_id = ANY(%s) ORDER BY dh_id, judged_at DESC", (ids,)):
                found.setdefault(int(row["dh_id"]), {}).update(
                    {"verdict_state": row["state"], "fraud": row["fraud"] or ""})
        except RecordDatabaseError as exc:
            logger.warning("Could not read what became of the CRM decoys: %s", exc)
        return found

    # --- taking one back -----------------------------------------------------------

    def remove(self, upload_id: int) -> bool:
        """Delete the CRM visit, its visit-index copy, its waiting jobs and our row."""
        row = self.get(upload_id)
        if row is None:
            return False
        dh_id = row.get("crm_dh_id")
        if dh_id:
            from app.core import visit_index
            from app.core.job_store import visit_subject

            self.crm.delete_visit(int(dh_id), row["photo_url"])
            db = self.db
            db.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
            db.execute(f"DELETE FROM {visit_index.TABLE} WHERE dh_id = %s", (int(dh_id),))
            self.jobs.drop_waiting([visit_subject(int(dh_id), row["photo_url"])])
        self.db.execute(f"DELETE FROM {TABLE} WHERE id = %s", (int(upload_id),))
        return True


_store: Optional[DecoyCrmStore] = None


def get_decoy_crm_store() -> DecoyCrmStore:
    global _store
    if _store is None:
        _store = DecoyCrmStore()
    return _store

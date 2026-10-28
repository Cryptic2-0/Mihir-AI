"""A decoy `dealerhistory`: rows filed by hand, so the watcher has work to do.

The watcher is the one part of this service nobody can demonstrate on demand. It
polls `dealerhistory` for new uploads, and `dealerhistory` belongs to the CRM --
this service holds `SELECT` on it and nothing else, so there is no way to make an
upload happen. On a quiet afternoon the screen sits on "waiting for the first
upload" and a working watcher is indistinguishable from a broken one, which is
the exact failure `newest_upload` was added to soften and cannot cure.

This is the cure. One table this service *does* own, holding rows shaped like
`dealerhistory`'s, and a route that puts a link into it. The watcher can be
pointed here instead of at the CRM, and from inside the loop the two are the same
thing: `new_since` hands back `VisitDetail`s off an indexed key, oldest first.

**Only the poll source is decoyed. Nothing else is.** The circle round the
photograph, the neighbours picked to compare it against, the visit rows read for
each of them -- all of that still goes to the real MySQL through
`app/core/visit_db.py`, because that is what makes the demonstration worth
watching. A decoy corpus would find decoy neighbours and prove nothing. So the
link you file should be a **real** `dealerhistory.selfieimage_s3` value: the
pipeline then looks it up, draws the circle where it was actually taken, and
compares it against what is actually filed nearby.

**`dh_id`s start at 900,000,000, and that is load-bearing.**
`auto_watcher_runs` is keyed on `dh_id` -- one visit row is one upload is one
row -- and a decoy numbering from 1 would collide with the CRM's own low ids and
replace a real upload's account of itself with a demonstration. The real table is
in the fourteen millions and grows by thousands a day; nine hundred million is
far enough above it to be safe for the life of this service and recognisable on
sight, so a run row nobody remembers filing can be identified as a decoy by its
id alone.

**The lookup is what fills the row in.** A link on its own is not an upload: the
watcher needs a dealer number to search around and a GPS fix to centre the circle
on, and both live on the `dealerhistory` row the link came from. So filing one
reads that row (`details_for_urls`, cached, one unindexed scan) and copies the
seven fields across. Typed values win over looked-up ones, which is what makes a
link with no row in the CRM -- or a deliberate "what if this had been taken
thirty kilometres away" -- still filable.
"""
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from app.core.record_db import get_record_db
from app.core.visit_db import VisitDetail

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "DECOY_COLUMNS",
    "DECOY_DH_ID_BASE",
    "DecoyStore",
    "TABLE",
    "PHOTO_SCHEME",
    "get_decoy_store",
    "is_decoy",
    "photo_dh_id",
    "photo_url",
    "normalise",
    "reset_decoy_store",
]

TABLE = "decoy_uploads"

# Where decoy ids begin. See the module docstring: `auto_watcher_runs` is keyed on
# `dh_id`, so a decoy that numbered from 1 would overwrite the account of a real
# upload. The CRM's own ids are in the fourteen millions.
DECOY_DH_ID_BASE = 900_000_000

MAX_URL_LENGTH = 2048

DECOY_COLUMNS: List[str] = [
    "dh_id",
    "source_url",
    "dealer_id",
    "post_user",
    "visit_date",
    "entry_timestamp",
    "latitude",
    "longitude",
    "location",
    # When it was filed here, which is what `newest_upload` reports. For the real
    # table that reading is "when the CRM last received a photograph"; for this
    # one it is "when somebody last filed a decoy", and those mean the same thing
    # to the screen asking whether the source is quiet.
    "filed_at",
    # `dealerhistory` when the seven fields above were copied off the real row,
    # `typed` when they were entered by hand. It is the difference between a
    # demonstration against a real visit and one against a made-up place, and
    # only the first proves anything.
    "filled_from",
    "note",
    # Run this upload whatever the account behind it is. The old watcher narrowed
    # every source to one kind of account before it spent, and this was the
    # per-upload way past that. The feeder never filters the decoy table, so on
    # the step queues every decoy is run whatever this says.
    "force",
    # The photograph itself, for an upload filed as a FILE rather than a link.
    # Kept here rather than in a table of its own: one decoy row is one upload is
    # at most one photograph, and a join for a column that is null on every
    # link-filed row buys nothing.
    "photo",
    "photo_mime",
]

TIMESTAMP_COLUMNS = ("filed_at",)
FLOAT_COLUMNS = ("latitude", "longitude")
BOOL_COLUMNS = ("force",)
BYTES_COLUMNS = ("photo",)

# What every read except `photo()` selects: each column but the photograph, and
# whether there is one. `SELECT *` pulled up to a few megabytes of BYTEA per row
# -- 50 rows on every open of the Decoy screen, and again on every 4 s poll --
# only for `normalise` to throw the bytes away.
_SLIM = (
    ", ".join(column for column in DECOY_COLUMNS if column not in BYTES_COLUMNS)
    + ", (photo IS NOT NULL) AS photo_present"
)

# The scheme a file-filed decoy carries instead of a link.
#
# **Not an http:// URL back at this service.** The pipeline downloads what it is
# given through `image_fetch.fetch_image`, which refuses any address that is not
# globally routable -- that guard is what stops a caller pointing this service at
# `http://169.254.169.254/`, and loosening it so a decoy could fetch itself would
# trade a real protection for a round trip we do not need. `fetch_image`
# recognises this scheme and reads the bytes straight out of the row.
#
# Everything downstream treats it as an opaque string, which is all a URL ever is
# to `image_urls`, `compare_pair` and the vector store.
PHOTO_SCHEME = "decoy"


def photo_url(dh_id: int) -> str:
    """The stand-in link for a decoy filed as a file: `decoy://900000003`."""
    return f"{PHOTO_SCHEME}://{int(dh_id)}"


def photo_dh_id(url: str) -> Optional[int]:
    """The decoy id behind a `decoy://` link, or None for anything else."""
    text = str(url or "").strip()
    prefix = f"{PHOTO_SCHEME}://"
    if not text.lower().startswith(prefix):
        return None
    try:
        return int(text[len(prefix):])
    except ValueError:
        return None


def _column_type(column: str) -> str:
    if column == "dh_id":
        return "BIGINT NOT NULL"
    if column in BOOL_COLUMNS:
        return "BOOLEAN NOT NULL DEFAULT FALSE"
    if column in BYTES_COLUMNS:
        return "BYTEA NULL"
    if column == "photo_mime":
        return "VARCHAR(64) NOT NULL DEFAULT ''"
    if column in TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in FLOAT_COLUMNS:
        return "DECIMAL(12,8) NULL"
    if column == "source_url":
        return "VARCHAR(2048) NOT NULL DEFAULT ''"
    if column in ("dealer_id", "post_user", "filled_from"):
        return "VARCHAR(64) NOT NULL DEFAULT ''"
    if column in ("visit_date", "entry_timestamp"):
        return "VARCHAR(32) NOT NULL DEFAULT ''"
    return "TEXT NOT NULL DEFAULT ''"


CREATE_TABLE_SQL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} (\n"
    + "".join(f"  {column} {_column_type(column)},\n" for column in DECOY_COLUMNS)
    + "  PRIMARY KEY (dh_id)\n"
    + ");\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_filed_at ON {TABLE} (filed_at);"
)

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(DECOY_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(DECOY_COLUMNS))}) "
    f"ON CONFLICT (dh_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in DECOY_COLUMNS if column != "dh_id")
)


def is_decoy(dh_id: Any) -> bool:
    """Whether an upload id belongs to this table rather than to the CRM's.

    A property of the number, not a lookup: any screen holding a `dh_id` can say
    which table it came from without asking either of them.
    """
    number = _as_int(dh_id)
    return number is not None and number >= DECOY_DH_ID_BASE


def _flatten(text: str) -> str:
    return " ".join(str(text).split())


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    """A coordinate as a number, or None.

    0,0 is refused for the reason `visit_db._to_float` refuses it: it is what a
    handset with no fix writes, and taken literally it puts the visit in the Gulf
    of Guinea. A decoy filed with zeroes has no fix, and the watcher records it
    as `no_circle` rather than searching an empty ocean.
    """
    if isinstance(value, Decimal):
        value = float(value)
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return None if number == 0.0 else number


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row in the shape the API hands out."""
    # Every column except the photograph. `photo` is the image itself -- up to a
    # few megabytes of BYTEA -- and this shape is what the list route serialises
    # to JSON for every row on the page. It is served by its own endpoint
    # instead, and what the row carries is whether there is one to serve.
    out: Dict[str, Any] = {
        column: row.get(column) for column in DECOY_COLUMNS if column not in BYTES_COLUMNS
    }
    out["has_photo"] = row.get("photo") is not None or bool(row.get("photo_present"))
    out["force"] = bool(row.get("force"))
    out["dh_id"] = _as_int(out.get("dh_id"))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    # '' is not a value anybody typed -- it is a column that was never filled --
    # so it is handed back as null, the same rule `comparison_record.normalise`
    # follows: a screen draws an em dash for one and a blank cell for the other,
    # and those look like different facts.
    for column in ("dealer_id", "post_user", "visit_date", "entry_timestamp", "location"):
        out[column] = (str(out.get(column) or "").strip() or None)
    for column in ("filled_from", "note", "source_url", "photo_mime"):
        out[column] = str(out.get(column) or "").strip()
    return out


def to_visit(row: Dict[str, Any]) -> VisitDetail:
    """One stored row as the `VisitDetail` the watcher expects.

    The whole point of this module: past this function nothing downstream can
    tell a decoy from a row of `dealerhistory`, because there is nothing left to
    tell them apart by.
    """
    clean = normalise(row)
    return VisitDetail(
        source_url=clean.get("source_url") or "",
        visit_date=clean.get("visit_date"),
        entry_timestamp=clean.get("entry_timestamp") or clean.get("filed_at"),
        latitude=clean.get("latitude"),
        longitude=clean.get("longitude"),
        dealer_id=clean.get("dealer_id"),
        post_user=clean.get("post_user"),
        location=clean.get("location"),
        dh_id=clean.get("dh_id"),
        visit_call="Visit",
        selfie_status=0,
    )


class DecoyStore:
    """The `decoy_uploads` table, and the four reads the watcher polls with.

    Two faces on one object, deliberately. `file`/`all`/`remove` are the screen's,
    and `new_since`/`latest_dh_id`/`newest_upload`/`dh_id_back` are exactly the
    four methods `AutoWatcher` calls on `VisitDatabase` -- same names, same
    arguments, same return shapes. That is what lets the watcher take this in
    place of the CRM's table without a branch anywhere inside its loop.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._ensure_columns(self._db)
        return self._db

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add the force and photograph columns to a table that predates them.

        `ensure_table` only creates a table that is missing; it does not reshape
        one that is already there, and this table shipped before an upload could
        be filed as a file or forced past the account filter. One pass per
        process, each probe a `LIMIT 0` -- the same shape
        `intake_photo._ensure_columns` uses.
        """
        if getattr(db, "_decoy_columns_ensured", False):
            return
        from app.core.record_db import RecordDatabaseError

        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Not memoised: `ensure_table` creates it with every
            # column and a later caller must find them rather than find this
            # having declared victory.
            return
        for column in ("force", "photo", "photo_mime"):
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(
                        f"ALTER TABLE {TABLE} ADD COLUMN {column} {_column_type(column)}"
                    )
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        db._decoy_columns_ensured = True

    # --- filing ---------------------------------------------------------------

    def next_dh_id(self) -> int:
        """The id the next filed row gets.

        `MAX + 1` off the primary key, floored at `DECOY_DH_ID_BASE`. Not a
        sequence: this table is filed into by hand, a row at a time, from one
        screen -- and a sequence would be a second thing to keep in step with the
        floor after somebody truncates the table.
        """
        top = _as_int(self.db.scalar(f"SELECT MAX(dh_id) FROM {TABLE}", (), None))
        return max(int(top or 0), DECOY_DH_ID_BASE - 1) + 1

    def file(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Put one upload into the decoy table, and hand back the row as stored.

        The id is allocated here rather than taken from the caller, so nothing
        outside this module has to know about `DECOY_DH_ID_BASE` to avoid
        colliding with a real upload.
        """
        photo = record.get("photo")
        link = _text(record.get("source_url"), MAX_URL_LENGTH)
        if not link and not photo:
            raise ValueError(
                "A decoy upload needs the link to the photograph, or the photograph itself"
            )

        dh_id = _as_int(record.get("dh_id")) or self.next_dh_id()
        # A file-filed row stands in its own link, which needs the id it has just
        # been given. `new_since` only returns rows carrying one, so a row that
        # somehow reached the table without either is invisible to the poll
        # rather than a crash inside it.
        if not link and photo:
            link = photo_url(dh_id)

        row: Dict[str, Any] = {
            "dh_id": dh_id,
            "source_url": link,
            "dealer_id": _text(record.get("dealer_id")),
            "post_user": _text(record.get("post_user")),
            "visit_date": _text(record.get("visit_date")),
            "entry_timestamp": _text(record.get("entry_timestamp")),
            "latitude": _as_float(record.get("latitude")),
            "longitude": _as_float(record.get("longitude")),
            "location": _text(record.get("location")),
            "filed_at": _as_timestamp(record.get("filed_at")) or _now(),
            "filled_from": _text(record.get("filled_from")) or "typed",
            "note": _text(record.get("note")),
            "force": bool(record.get("force")),
            "photo": photo,
            "photo_mime": _text(record.get("photo_mime"), 64),
        }
        self.db.execute(_INSERT_SQL, [row[column] for column in DECOY_COLUMNS])
        return normalise(row)

    def home(self) -> Dict[str, Any]:
        """The place forced decoys are filed at, taken from the first one filed.

        **This is what makes them a set rather than a scatter.** A forced upload
        carries no dealer and no fix of its own, so it borrows a place; borrowing
        a fresh one each time put every forced upload somewhere else, and two runs
        a day apart were compared against different neighbours and were not
        evidence of the same thing. The earliest forced row that has both a dealer
        and a fix defines the place, and every later forced upload joins it.

        Taken from the TABLE rather than held in memory on purpose: it has to
        survive a restart, and the row is already durable. `dh_id` ascends with
        filing order -- `next_dh_id` allocates from a counter -- so the lowest one
        is the first, and the answer does not move as more are filed.

        Both halves or neither. A dealer number picks the account to search and
        the fix centres the circle; one without the other draws a circle round
        nothing, which is the failure `_stand_in` exists to avoid.

        Empty when no forced upload has been filed yet, which is the ordinary
        state of a fresh install -- the caller borrows a real place instead, and
        that first filing becomes the answer here from then on.
        """
        row = self.db.select_one(
            f"SELECT dealer_id, latitude, longitude, post_user, visit_date, location, dh_id "
            f"FROM {TABLE} "
            f"WHERE force = TRUE AND dealer_id IS NOT NULL AND TRIM(dealer_id) <> '' "
            f"  AND latitude IS NOT NULL AND longitude IS NOT NULL "
            f"ORDER BY dh_id ASC LIMIT 1"
        )
        if not row:
            return {}
        clean = normalise(dict(row))
        return {
            "dealer_id": clean.get("dealer_id") or "",
            "latitude": clean.get("latitude"),
            "longitude": clean.get("longitude"),
            "post_user": clean.get("post_user") or "",
            "visit_date": clean.get("visit_date") or "",
            "location": clean.get("location") or "",
            "from_dh_id": clean.get("dh_id"),
        }

    def photo(self, dh_id: int):
        """`(bytes, mime_type)` for a file-filed decoy, or `(None, "")`.

        What `image_fetch` resolves a `decoy://` link with, and what the endpoint
        serving the picture to the screen reads. Selected by name rather than
        with `*`: this is the one read that wants the bytes, and every other read
        in this module must not carry them.
        """
        key = _as_int(dh_id)
        if key is None:
            return None, ""
        rows = self.db.select(
            f"SELECT photo, photo_mime FROM {TABLE} WHERE dh_id = %s", (key,)
        )
        if not rows or rows[0].get("photo") is None:
            return None, ""
        return bytes(rows[0]["photo"]), str(rows[0].get("photo_mime") or "")

    def forced(self, dh_id: int) -> bool:
        """Whether this upload was filed to run whatever account it is on."""
        key = _as_int(dh_id)
        if key is None:
            return False
        return bool(self.db.scalar(f"SELECT force FROM {TABLE} WHERE dh_id = %s", (key,), False))

    def remove(self, dh_id: int) -> bool:
        key = _as_int(dh_id)
        if key is None:
            return False
        return self.db.execute(f"DELETE FROM {TABLE} WHERE dh_id = %s", (key,)) > 0

    def clear(self) -> int:
        """Empty the table. The ids do NOT restart -- see `next_dh_id`.

        Deliberate: a cleared table that began numbering from the floor again
        would hand a fresh decoy the id of one whose `auto_watcher_runs` row is
        still there, and the new run would silently replace the old account.
        """
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading, for the screen ----------------------------------------------

    def get(self, dh_id: int) -> Optional[Dict[str, Any]]:
        key = _as_int(dh_id)
        if key is None:
            return None
        row = self.db.select_one(f"SELECT {_SLIM} FROM {TABLE} WHERE dh_id = %s", (key,))
        return normalise(row) if row is not None else None

    def all(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        """Newest first, because this is a worklist: the row anybody wants is the
        one they just filed."""
        sql = f"SELECT {_SLIM} FROM {TABLE} ORDER BY dh_id DESC"
        params: List[Any] = []
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def count(self) -> int:
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))

    def ids(self, limit: int = 500) -> List[int]:
        """The ids this table holds, newest first. Used to ask which have run."""
        rows = self.db.select(
            f"SELECT dh_id FROM {TABLE} ORDER BY dh_id DESC LIMIT %s", (int(limit),)
        )
        return [number for number in (_as_int(row["dh_id"]) for row in rows) if number is not None]

    # --- reading, as the watcher's source -------------------------------------
    #
    # The four below are `VisitDatabase`'s, method for method. See the class
    # docstring on why they are on the same object as the four above.

    def latest_dh_id(self) -> Optional[int]:
        return _as_int(self.db.scalar(f"SELECT MAX(dh_id) FROM {TABLE}", (), None))

    def newest_upload(self) -> Tuple[Optional[int], Optional[str]]:
        """The newest row carrying a link, as (dh_id, when it was filed).

        `filed_at` rather than the visit's own `entry_timestamp`, and the
        difference matters to the one question this answers: the screen is asking
        *has the source received anything lately*, and for a decoy that is when
        somebody last filed one -- not when the visit it was copied from
        happened, which may be months ago.
        """
        row = self.db.select_one(
            f"SELECT dh_id, filed_at FROM {TABLE} "
            f"WHERE source_url <> '' ORDER BY dh_id DESC LIMIT 1"
        )
        if not row:
            return None, None
        return _as_int(row["dh_id"]), _as_timestamp(row["filed_at"])

    def dh_id_back(self, uploads: int) -> Optional[int]:
        """A watermark `uploads` rows back from the newest one."""
        wanted = max(0, int(uploads))
        if wanted <= 0:
            return self.latest_dh_id()
        row = self.db.select_one(
            f"SELECT dh_id FROM {TABLE} WHERE source_url <> '' "
            f"ORDER BY dh_id DESC LIMIT 1 OFFSET %s",
            (wanted,),
        )
        # Fewer rows than were asked for: the whole table is the backlog, and 0
        # is the watermark that says so.
        return _as_int(row["dh_id"]) if row else 0

    def new_since(self, dh_id: int, limit: int = 500) -> List[VisitDetail]:
        """Every row filed after `dh_id`, oldest of the new ones first.

        The signature and the ordering are `VisitDatabase.new_since`'s, and so is
        the rule about what counts: only a row carrying a link is an upload.
        """
        rows = self.db.select(
            f"SELECT {_SLIM} FROM {TABLE} WHERE dh_id > %s AND source_url <> '' "
            f"ORDER BY dh_id ASC LIMIT %s",
            (int(dh_id), max(1, int(limit))),
        )
        return [to_visit(row) for row in rows]

    def filed_between(self, low: int, high: int, limit: int = 500) -> List[VisitDetail]:
        """`VisitDatabase.filed_between`'s twin: rows with a link, `low < dh_id <= high`."""
        rows = self.db.select(
            f"SELECT {_SLIM} FROM {TABLE} WHERE dh_id > %s AND dh_id <= %s AND source_url <> '' "
            f"ORDER BY dh_id ASC LIMIT %s",
            (int(low), int(high), max(1, int(limit))),
        )
        return [to_visit(row) for row in rows]


_decoy_store: Optional[DecoyStore] = None


def get_decoy_store() -> DecoyStore:
    global _decoy_store
    if _decoy_store is None:
        _decoy_store = DecoyStore()
    return _decoy_store


def reset_decoy_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _decoy_store
    _decoy_store = None

"""The photographs the front door looked at, kept so a refusal can be reviewed.

**Why this exists, given that this service keeps no bytes.** Everywhere else that
rule holds and should: an ingested photograph lives in S3, the link is the copy,
and `image_urls` records the link. A REFUSED one has no link. It arrived as an
upload, was read, judged and dropped -- which is what makes a refusal cost
$0.0006 and leave nothing behind, and it is also why the Turned away screen could
show a verdict about a photograph and not the photograph. Measured: 3 of 709
intake rows could be resolved to a link anywhere in the database. The other 706
existed only as a row of readings.

**Two copies, and they answer different questions.**

  * `thumbnail` -- 320px on the long edge, JPEG, 10-25 KB. What the screen draws,
    and always written when anything is.
  * `original` -- the bytes exactly as the checker received them, under the mime
    type it received them as. Written while `INTAKE_KEEP_ORIGINAL` is on, which
    it is for now: a downscaled copy is enough to see what a photograph is OF and
    NOT enough to re-run a framing or a blur call against it. The whole point of
    holding these is that a rule can be re-fitted later against the photographs
    it decided about -- and 61% of refusals are currently one policy rule, so
    that re-fit is coming. A thumbnail alone would have thrown it away.

`image_id` on `image_intake` remains the hash of the ORIGINAL bytes and is still
the identity. Nothing here re-derives a verdict; these are what a person, and a
later re-fit, look at.

**Droppable, in two steps.** Its own table keyed on `intake_id`, so a retention
rule can empty it -- or call `drop_originals()` to release only the copy that
cannot be re-derived, keeping the screen working -- without touching the log it
illustrates, and the log row stays the width it was.

Written on the same code path that writes the log row and failing the same way:
never fatally. A photograph that could not be stored is a screen with no picture
on it, which is where this started, and not a check that failed.
"""
import io
import logging
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "IntakePhotoStore",
    "TABLE",
    "get_intake_photo_store",
    "make_thumbnail",
    "reset_intake_photo_store",
]

TABLE = "image_intake_photos"

# BYTEA and not a path: this database is already where every other record lives, a
# file on the API's disk would not survive the container being replaced, and the
# rows are tens of kilobytes.  `intake_id` is the log's own key, so a photograph
# cannot exist without the row it illustrates.
#
# `original` is nullable on purpose: the thumbnail is always written when anything
# is, and the original only while INTAKE_KEEP_ORIGINAL is on -- so a row with a
# picture and no original is a legible state rather than a broken one.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  intake_id       CHAR(64)      NOT NULL,
  image_id        VARCHAR(128)  NOT NULL DEFAULT '',
  mime_type       VARCHAR(64)   NOT NULL DEFAULT 'image/jpeg',
  width           INTEGER       NULL,
  height          INTEGER       NULL,
  size_bytes      BIGINT        NULL,
  thumbnail       BYTEA         NOT NULL,
  original_mime   VARCHAR(64)   NOT NULL DEFAULT '',
  original_bytes  BIGINT        NULL,
  original        BYTEA         NULL,
  stored_at       TIMESTAMP     NULL,
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image_id ON {TABLE} (image_id);"""

_COLUMNS = (
    "intake_id", "image_id", "mime_type", "width", "height", "size_bytes",
    "thumbnail", "original_mime", "original_bytes", "original",
    # When the bytes were kept. Every other table in this schema records when its
    # row was written and this one did not -- which matters more here than
    # elsewhere, because this is the only table holding BYTES and
    # INTAKE_KEEP_ORIGINAL has been switched on and off over the corpus's life. A
    # row with no original and no date cannot say whether the original was
    # declined or simply never offered.
    "stored_at",
)

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(_COLUMNS))}) "
    # The same check twice is the same photograph; replacing is cheaper than
    # branching and keeps the row in step if a size setting changed.
    f"ON CONFLICT (intake_id) DO UPDATE SET "
    + ", ".join(f"{name} = EXCLUDED.{name}" for name in _COLUMNS if name != "intake_id")
)


def make_thumbnail(image_bytes: bytes, longest_edge: int = 320) -> Optional[Tuple[bytes, int, int]]:
    """A small JPEG of one photograph, as (bytes, width, height).

    `thumbnail()` rather than `resize()`: it keeps the aspect ratio and never
    scales UP, so a photograph already smaller than the box is stored as it is
    rather than blown up into a soft copy of itself.

    Converted through RGB because this corpus holds PNGs with alpha and JPEG has
    no alpha channel -- without it Pillow raises on save and every PNG would
    silently lose its picture. EXIF orientation is deliberately NOT applied: this
    screen shows what the checker saw, and the corpus is full of sideways selfies
    the check itself read sideways.

    Returns None when the bytes will not decode, which is a real case here: the
    front door is the one place that sees files nothing else has validated.
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            image = image.convert("RGB")
            image.thumbnail((longest_edge, longest_edge), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=72, optimize=True)
            return buffer.getvalue(), image.width, image.height
    except Exception as exc:
        logger.debug("Could not make an intake thumbnail: %s", exc)
        return None


class IntakePhotoStore:
    """The `image_intake_photos` table, keyed by `intake_id`."""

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
        """Add the original-bytes columns to a table that predates them.

        This table shipped holding a thumbnail only, an hour before it was asked
        to hold the originals too. One pass per process, each probe a `LIMIT 0` --
        the same shape `auto_watch_record._ensure_columns` uses, so two tables
        that both outlive their schema age the same way.
        """
        if getattr(db, "_intake_photo_columns_ensured", False):
            return
        from app.core.record_db import RecordDatabaseError

        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Not memoised: `ensure_table` creates it with every
            # column and a later caller must find them rather than find this
            # having declared victory.
            return
        for column, kind in (
            ("original_mime", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("original_bytes", "BIGINT NULL"),
            ("original", "BYTEA NULL"),
            # Added later again. Nullable rather than defaulted to now(), because
            # a row that predates the column was written at a moment nobody
            # recorded, and stamping it with the migration's clock would invent a
            # date -- every old row would claim to have been stored the day
            # somebody ran the upgrade.
            ("stored_at", "TIMESTAMP NULL"),
        ):
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} {kind}")
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        db._intake_photo_columns_ensured = True

    # --- writing --------------------------------------------------------------

    def put(
        self,
        intake_id: str,
        image_bytes: bytes,
        *,
        image_id: str = "",
        mime_type: str = "",
        longest_edge: int = 320,
        keep_original: bool = True,
    ) -> bool:
        """Keep one checked photograph. Never raises.

        False rather than an exception on every failure path, for the reason the
        module docstring gives: the check has already happened and its answer is
        already on the row, so nothing here is worth failing a request over.
        """
        if not intake_id or not image_bytes:
            return False
        made = make_thumbnail(image_bytes, longest_edge)
        if made is None:
            return False
        thumbnail, width, height = made
        try:
            self.db.execute(
                _INSERT_SQL,
                (
                    str(intake_id)[:64],
                    str(image_id or "")[:128],
                    "image/jpeg",
                    width,
                    height,
                    len(thumbnail),
                    thumbnail,
                    (str(mime_type or "application/octet-stream")[:64]
                     if keep_original else ""),
                    len(image_bytes) if keep_original else None,
                    image_bytes if keep_original else None,
                    # Local time as a string, the way every other timestamp this
                    # service writes is done. Stamped here rather than defaulted
                    # in the DDL so a replaced row -- the same check run twice --
                    # carries the moment the bytes it actually holds were stored,
                    # not the moment the first attempt was.
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            return True
        except Exception as exc:
            logger.warning("Could not store the intake photograph: %s", exc)
            return False

    # --- reading --------------------------------------------------------------

    @staticmethod
    def _bytes(value) -> bytes:
        """BYTEA as `bytes`. psycopg hands back a `memoryview` for a large value
        and Starlette will not write one to the wire."""
        if value is None:
            return b""
        return bytes(value)

    def get(self, intake_id: str, *, original: bool = False) -> Optional[Dict[str, Any]]:
        """One photograph, or None.

        `original=True` asks for the bytes as they arrived and falls back to the
        thumbnail when none was kept -- a caller wanting the biggest copy there is
        should get it rather than a 404. `served` says which it got.
        """
        if not intake_id:
            return None
        row = self.db.select_one(
            f"SELECT {', '.join(_COLUMNS)} FROM {TABLE} WHERE intake_id = %s",
            (str(intake_id)[:64],),
        )
        if row is None:
            return None
        row["thumbnail"] = self._bytes(row.get("thumbnail"))
        row["original"] = self._bytes(row.get("original"))
        if original and row["original"]:
            row["served"] = "original"
            row["content"] = row["original"]
            row["content_type"] = row.get("original_mime") or "application/octet-stream"
        else:
            row["served"] = "thumbnail"
            row["content"] = row["thumbnail"]
            row["content_type"] = row.get("mime_type") or "image/jpeg"
        return row

    def have(self, intake_ids) -> set:
        """Which of these checks have a picture. One query for a whole page.

        The list screen draws a frame per row and must not point one at a 404 --
        so it asks once for the page rather than once per row.
        """
        wanted = [str(one)[:64] for one in intake_ids if one]
        if not wanted:
            return set()
        rows = self.db.select(
            f"SELECT intake_id FROM {TABLE} WHERE intake_id = ANY(%s)", [wanted]
        )
        return {row["intake_id"] for row in rows}

    def count(self, *, originals: bool = False) -> int:
        where = " WHERE original IS NOT NULL" if originals else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}{where}", (), 0))

    def stored_bytes(self) -> int:
        """How much this table is holding, thumbnails and originals together."""
        return int(
            self.db.scalar(
                f"SELECT COALESCE(SUM(COALESCE(size_bytes,0) + COALESCE(original_bytes,0)), 0) "
                f"FROM {TABLE}",
                (),
                0,
            )
        )

    def drop_originals(self) -> int:
        """Let the originals go, keeping the thumbnails and the log.

        What a retention rule calls when the testing phase ends: the screen keeps
        working and only the copy that cannot be re-derived from it is released.
        """
        held = self.count(originals=True)
        self.db.execute(
            f"UPDATE {TABLE} SET original = NULL, original_bytes = NULL, original_mime = '' "
            f"WHERE original IS NOT NULL"
        )
        return held

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed


_photos: Optional[IntakePhotoStore] = None


def get_intake_photo_store() -> IntakePhotoStore:
    global _photos
    if _photos is None:
        _photos = IntakePhotoStore()
    return _photos


def reset_intake_photo_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _photos
    _photos = None

"""`image_prints`: what the near-copy check keeps of every photograph.

One row per image -- the 63-bit perceptual hash and a greyscale thumbnail of
about 25-40 KB, both from `app/core/near_copy.fingerprint`. Written at ingest,
read when a verdict is gathered. See `near_copy` for what they are for.

**A thumbnail and not the photograph, and not the keypoints.** The photograph
is not kept anywhere by this service -- `image_fetch` has no cache -- and
re-downloading twenty-five of them per verdict is what kept pixels out of the
judge. Keypoints would be smaller to compare but larger to store (1,500 of them
at 40 bytes is 60 KB) and would freeze the method: a thumbnail can be matched by
anything later.

**The hash search is one scan, done by the database.** `bit_count` of an XOR is
the Hamming distance; eight of them, one per turn and flip of the upload, is
the whole search. Tens of thousands of rows is milliseconds and needs no index
-- a Hamming ball cannot use a B-tree anyway.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.core.near_copy import Print
from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = ["PrintRecordStore", "get_print_record_store", "reset_print_record_store"]

TABLE = "image_prints"
MAX_URL_LENGTH = 2048

CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  image_id    VARCHAR(128)    NOT NULL,
  source_url  VARCHAR({MAX_URL_LENGTH})   NOT NULL DEFAULT '',
  phash       BIGINT          NOT NULL,
  width       INTEGER         NOT NULL,
  height      INTEGER         NOT NULL,
  thumb       BYTEA           NOT NULL,
  created_at  TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  crop_hashes BIGINT[]        NULL,
  PRIMARY KEY (image_id)
);
ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS crop_hashes BIGINT[] NULL;"""

_UPSERT_SQL = (
    f"INSERT INTO {TABLE} (image_id, source_url, phash, width, height, thumb, crop_hashes) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (image_id) DO UPDATE SET source_url = CASE WHEN EXCLUDED.source_url <> '' "
    f"THEN EXCLUDED.source_url ELSE {TABLE}.source_url END, phash = EXCLUDED.phash, "
    "width = EXCLUDED.width, height = EXCLUDED.height, thumb = EXCLUDED.thumb, "
    "crop_hashes = EXCLUDED.crop_hashes"
)


class PrintRecordStore:
    """The `image_prints` table, keyed by `image_id`. One statement per method."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    def put(self, image_id: str, source_url: str, found: Print) -> None:
        """Write one photograph's print. Replaces an earlier one for the same image."""
        image_id = (image_id or "").strip()
        if not image_id:
            raise ValueError("A print needs an image_id")
        self.db.execute(
            _UPSERT_SQL,
            [image_id, (source_url or "").strip()[:MAX_URL_LENGTH], int(found.phash),
             int(found.width), int(found.height), found.thumb,
             [int(one) for one in found.crops] or None],
        )

    def get_many(self, image_ids: Iterable[str]) -> Dict[str, Print]:
        """The prints on file for these images. Absent ones are simply not returned."""
        wanted = sorted({(one or "").strip() for one in image_ids if one} - {""})
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT image_id, phash, width, height, thumb FROM {TABLE} "
            f"WHERE image_id IN ({placeholders})",
            wanted,
        )
        return {row["image_id"]: _print(row) for row in rows}

    def near(
        self,
        hashes: Sequence[int],
        *,
        max_bits: int,
        exclude: Optional[str] = None,
        limit: int = 5,
    ) -> List[Tuple[str, str, int]]:
        """(image_id, source_url, bits) for every print within `max_bits` of any hash.

        `hashes` is the upload in all eight turns and flips; a row's distance is
        its distance to the nearest of them -- against the whole photograph and
        against each of its stored parts (`near_copy.crop_hashes`), so an upload
        that is a crop of a stored photograph matches the part it was cut to.
        Closest first.
        """
        hashes = [int(one) for one in hashes]
        if not hashes or limit <= 0:
            return []
        whole = "LEAST(" + ", ".join(
            ["bit_count((phash # %s::bigint)::bit(64))"] * len(hashes)
        ) + ")"
        parts = (
            "COALESCE((SELECT MIN(LEAST(" + ", ".join(
                ["bit_count((part # %s::bigint)::bit(64))"] * len(hashes)
            ) + f")) FROM unnest(crop_hashes) AS part), 64)"
        )
        rows = self.db.select(
            f"SELECT image_id, source_url, bits FROM ("
            f"SELECT image_id, source_url, LEAST({whole}, {parts}) AS bits FROM {TABLE} "
            f"WHERE image_id <> %s) scored "
            f"WHERE bits <= %s ORDER BY bits ASC, image_id ASC LIMIT %s",
            [*hashes, *hashes, (exclude or "").strip(), int(max_bits), int(limit)],
        )
        return [
            (row["image_id"], row.get("source_url") or "", int(row["bits"])) for row in rows
        ]

    def count(self) -> int:
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", default=0) or 0)

    def without_crops(self, limit: int = 500) -> List[Tuple[str, bytes]]:
        """(image_id, thumb) for prints written before the part hashes existed. For the backfill."""
        rows = self.db.select(
            f"SELECT image_id, thumb FROM {TABLE} WHERE crop_hashes IS NULL "
            f"ORDER BY image_id LIMIT %s",
            (int(limit),),
        )
        return [(row["image_id"], bytes(row["thumb"])) for row in rows]

    def set_crops(self, image_id: str, crops: Sequence[int]) -> None:
        self.db.execute(
            f"UPDATE {TABLE} SET crop_hashes = %s WHERE image_id = %s",
            [[int(one) for one in crops], image_id],
        )

    def missing(self, image_ids: Iterable[str]) -> List[str]:
        """Which of these images have no print yet. For the backfill."""
        wanted = sorted({(one or "").strip() for one in image_ids if one} - {""})
        if not wanted:
            return []
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT image_id FROM {TABLE} WHERE image_id IN ({placeholders})", wanted
        )
        have = {row["image_id"] for row in rows}
        return [one for one in wanted if one not in have]


def _print(row: Dict[str, Any]) -> Print:
    return Print(
        phash=int(row["phash"]),
        thumb=bytes(row["thumb"]),
        width=int(row["width"]),
        height=int(row["height"]),
        crops=tuple(int(one) for one in (row.get("crop_hashes") or ())),
    )


_print_records: Optional[PrintRecordStore] = None


def get_print_record_store() -> PrintRecordStore:
    global _print_records
    if _print_records is None:
        _print_records = PrintRecordStore()
    return _print_records


def reset_print_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _print_records
    _print_records = None

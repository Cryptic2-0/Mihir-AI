"""The readable copy of what the vision model said, one CSV row per image.

Pinecone holds the *vector* -- 3072 floats that answer "what else looks like
this" fast and answer "what did the model actually say" not at all. Metadata
comes back on a query, but only for rows a query returned, it is capped in
size, and it cannot be opened in a spreadsheet.

So the same eight answers are written twice, on purpose:

  * as a vector, in the `scene` namespace, keyed `<image_id>::scene` -- the
    fast path, used for ranking
  * as a CSV row, keyed `image_id` -- the real data, used for reading,
    exporting, joining and auditing

`image_id` is the join key on both sides, which is what makes a search result
resolvable to the full record without a second network call.

The file is an append log with last-write-wins on read, not a rewrite-per-row
store: re-writing a 59,000-row CSV on every ingest would make ingestion O(n).
Deletes compact the file, because those are rare and correctness there matters
more than speed.
"""
import csv
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.image_fields import (
    BOOL_FIELDS as FIELD_BOOLS,
    INT_FIELDS as FIELD_INTS,
    LIST_FIELDS as FIELD_LISTS,
    MODEL_FIELDS,
)

logger = logging.getLogger(__name__)

# Order is the order a person reads them in: identity, then the eight legacy
# names the ranking and the API are written against, then the full
# questionnaire from app/core/image_fields.py, then how it was stored, then
# what it cost, then the file it came from.
# `people_count` and `ppe_observed` are questionnaire fields *and* legacy names.
# They are listed once, in the legacy block, because a repeated fieldname makes
# DictWriter emit the column twice and DictReader read only the last of them.
_LEGACY_COLUMNS = [
    "people_count",
    "scene",
    "construction_state",
    "summary",
    "equipment",
    "materials",
    "activity_level",
    "ppe_observed",
]

SCENE_COLUMNS = [
    "image_id",
    "created_at",
    *_LEGACY_COLUMNS,
    *[name for name in MODEL_FIELDS if name not in _LEGACY_COLUMNS],
    "scene_text",
    "scene_vector_id",
    "scene_indexed",
    "vision_model",
    # Which rung of the temperature ladder produced the row, and whether it is
    # a partial one. A row obtained the unusual way should be visible in the
    # spreadsheet, not inferable only from the logs.
    "answer_temperature",
    "scene_truncated",
    "vision_input_tokens",
    "vision_output_tokens",
    "vision_thought_tokens",
    "image_embed_tokens",
    "scene_embed_tokens",
    "total_tokens",
    "cost_usd",
    "filename",
    "mime_type",
    "content_sha256",
]

# List fields are flattened for the spreadsheet. Semicolon rather than comma
# because the model writes items like "excavator, tracked" and splitting a
# re-read row on "," would turn one item into two.
LIST_SEPARATOR = "; "

LIST_COLUMNS = ("equipment", "materials", *FIELD_LISTS)
INT_COLUMNS = (
    "people_count",
    *[name for name in FIELD_INTS if name != "people_count"],
    "vision_input_tokens",
    "vision_output_tokens",
    "vision_thought_tokens",
    "image_embed_tokens",
    "scene_embed_tokens",
    "total_tokens",
)
# Read back as real booleans rather than the strings "true"/"false", so a
# caller filtering on `steel_visible` does not have to know how a CSV spells it.
BOOL_COLUMNS = ("scene_indexed", "scene_truncated", *FIELD_BOOLS)


def join_list(values) -> str:
    return LIST_SEPARATOR.join(str(v).strip() for v in (values or []) if str(v).strip())


def split_list(value) -> List[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if not value:
        return []
    # Tolerate a comma-joined value, which is the shape the Pinecone metadata
    # uses, so a record rebuilt from metadata reads the same as one from CSV.
    separator = LIST_SEPARATOR if LIST_SEPARATOR.strip() in str(value) else ","
    return [part.strip() for part in str(value).split(separator) if part.strip()]


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a raw CSV row into the shape the API hands out.

    Numbers come back off disk as strings and lists as one joined string; a
    caller comparing `people_count` should not have to know that.
    """
    out: Dict[str, Any] = {column: row.get(column) for column in SCENE_COLUMNS}
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    out["cost_usd"] = _as_float(out.get("cost_usd"))
    for column in LIST_COLUMNS:
        out[column] = split_list(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    # A row written before the questionnaire existed has no value here, and
    # "was this indexed" is a fact about our own storage: unknown reads as no.
    out["scene_indexed"] = bool(out.get("scene_indexed"))
    return out


def _as_int(value) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_float(value) -> Optional[float]:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_bool(value) -> Optional[bool]:
    """None for a blank cell. Blank is "never answered", which is not false.

    Telling the two apart is the whole reason the questionnaire forces a value
    onto every presence flag; a reader that cannot see the difference on the way
    back out has lost it again.
    """
    if isinstance(value, bool):
        return value
    word = str(value or "").strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes")


class SceneRecordStore:
    """CSV-backed store of scene answers, keyed by image_id.

    Every public method takes the lock: ingestion runs in a thread pool, so
    several threads can be appending at once, and an interleaved write would
    otherwise split a row across two lines.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self._lock = threading.Lock()
        # image_id -> raw row. Loaded once, then kept in step with the file, so
        # a read never touches the disk.
        self._rows: Optional[Dict[str, Dict[str, Any]]] = None

    # --- loading ------------------------------------------------------------

    def _ensure_loaded(self) -> Dict[str, Dict[str, Any]]:
        if self._rows is not None:
            return self._rows
        rows: Dict[str, Dict[str, Any]] = {}
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        image_id = (row.get("image_id") or "").strip()
                        if image_id:
                            # Last row for an id wins: that is what makes the
                            # append log behave like an upsert.
                            rows[image_id] = row
            except OSError as exc:
                logger.warning("Could not read the scene CSV at %s: %s", self.path, exc)
        self._rows = rows
        return rows

    def _header(self) -> Optional[List[str]]:
        """The column names currently in the file, or None if there is no file."""
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8", newline="") as handle:
                return next(csv.reader(handle), None)
        except OSError:
            return None

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> None:
        """Append one image's answers. Overwrites an earlier row for the same id."""
        image_id = (record.get("image_id") or "").strip()
        if not image_id:
            raise ValueError("A scene record needs an image_id")
        row = {column: _cell(record.get(column)) for column in SCENE_COLUMNS}

        with self._lock:
            rows = self._ensure_loaded()
            header = self._header()
            if header is not None and header != SCENE_COLUMNS:
                # The columns changed between releases. Rewrite rather than
                # append, or DictReader would start mapping values to the wrong
                # names from the next read onwards.
                logger.info("Rewriting %s: the scene CSV columns have changed", self.path)
                rows[image_id] = row
                self._rewrite(rows)
                return

            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_header = header is None
            with self.path.open("a", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=SCENE_COLUMNS)
                if write_header:
                    writer.writeheader()
                writer.writerow(row)
            rows[image_id] = row

    def _rewrite(self, rows: Dict[str, Dict[str, Any]]) -> None:
        """Replace the file with exactly `rows`. Caller holds the lock.

        Written to a sibling temp file and renamed, so an interrupted rewrite
        leaves the previous file intact rather than a half-written one.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=SCENE_COLUMNS)
            writer.writeheader()
            for row in rows.values():
                writer.writerow({column: row.get(column, "") for column in SCENE_COLUMNS})
        os.replace(temp, self.path)
        self._rows = rows

    def delete(self, image_id: str) -> bool:
        with self._lock:
            rows = self._ensure_loaded()
            if image_id not in rows:
                return False
            rows.pop(image_id)
            self._rewrite(rows)
            return True

    def clear(self) -> int:
        with self._lock:
            removed = len(self._ensure_loaded())
            self._rows = {}
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not remove the scene CSV at %s: %s", self.path, exc)
            return removed

    # --- reading ------------------------------------------------------------

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._ensure_loaded().get(image_id)
        return normalise(row) if row is not None else None

    def get_many(self, image_ids) -> Dict[str, Dict[str, Any]]:
        """Records for several ids at once, skipping ids with no record.

        This is the join: a vector search returns ids, and this turns them back
        into the answers without a round trip per id.
        """
        with self._lock:
            rows = self._ensure_loaded()
            found = {image_id: rows[image_id] for image_id in image_ids if image_id in rows}
        return {image_id: normalise(row) for image_id, row in found.items()}

    def all(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            rows = list(self._ensure_loaded().values())
        window = rows[offset : offset + limit] if limit is not None else rows[offset:]
        return [normalise(row) for row in window]

    def count(self) -> int:
        with self._lock:
            return len(self._ensure_loaded())

    def totals(self) -> Dict[str, Any]:
        """Tokens and dollars across every record held."""
        rows = self.all()
        tokens = sum(row.get("total_tokens") or 0 for row in rows)
        cost = sum(row.get("cost_usd") or 0.0 for row in rows)
        images = len(rows)
        return {
            "images": images,
            "total_tokens": tokens,
            # Eight places, matching the per-image figure. Rounding the total
            # more coarsely than the average makes the two stop reconciling:
            # one image costs about half a thousandth of a dollar.
            "total_cost_usd": round(cost, 8),
            "avg_tokens_per_image": round(tokens / images, 1) if images else 0.0,
            "avg_cost_per_image_usd": round(cost / images, 8) if images else 0.0,
        }

    def to_csv(self) -> str:
        """The whole store as CSV text, for download."""
        import io

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=SCENE_COLUMNS)
        writer.writeheader()
        with self._lock:
            rows = list(self._ensure_loaded().values())
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in SCENE_COLUMNS})
        return buffer.getvalue()


def _cell(value) -> str:
    """Render one value for CSV. Lists flatten; None becomes blank, not "None"."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return join_list(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


_scene_records: Optional[SceneRecordStore] = None


def get_scene_record_store() -> SceneRecordStore:
    global _scene_records
    if _scene_records is None:
        from app.config import get_settings

        _scene_records = SceneRecordStore(get_settings().scene_csv_path)
    return _scene_records


def reset_scene_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _scene_records
    _scene_records = None

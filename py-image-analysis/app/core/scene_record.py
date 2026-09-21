"""The readable copy of what the vision model said, one row per image.

`image_vectors` holds the *vector* -- EMBEDDING_DIMENSION floats that answer
"what else looks like this" and answer "what did the model actually say" not at
all. Its metadata document comes back on a search, but only for the rows the
search returned, it is capped in size, and it cannot be joined against.

So this table is where the answers live: one row per `image_id`, the thing that
gets read, exported, joined and audited. The same answers are also copied onto
the image vector's metadata, so a search hit is complete without a second
lookup -- but this is the copy that can be queried.

The vision answers used to be embedded as a *second* vector too, in a `scene`
namespace, keyed `<image_id>::scene`, and ranking ran on that. Nothing embeds
text any more, so the two columns that pointed at it -- `scene_vector_id` and
`scene_indexed` -- are gone, along with `scene_embed_tokens`, the line on the
bill they cost. `scene_text` stays: it is what the model wrote, which is worth
keeping whether or not anything embeds it.

`image_id` is the join key here and on the vector, which is what makes a search
result resolvable to the full record without a second network call. It is also
the join to `image_urls.image_id`, which is the link the picture arrived on.

This was a CSV until now -- an append log with last-write-wins on read, because
rewriting a 59,000-row file on every ingest would have made ingestion O(n). The
table does not have that problem: `INSERT ... ON CONFLICT DO UPDATE` is the same
rule, enforced by the primary key rather than by the reader, and a delete is one
statement instead of a compaction. `/api/v1/scenes.csv` still exports the CSV,
which was the only part of the file anybody actually wanted.

The questionnaire in app/core/image_fields.py decides the columns, so the DDL
below is generated from it rather than written out: a field added there becomes
a column here with no second edit. What is *not* generated is the type each
column takes -- see `_column_type`, where "blank means never answered" is the
distinction that has to survive the round trip.
"""
import csv
import io
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from app.core.image_fields import (
    BOOL_FIELDS as FIELD_BOOLS,
    INT_FIELDS as FIELD_INTS,
    LIST_FIELDS as FIELD_LISTS,
    MODEL_FIELDS,
    OBJECT_FIELDS as FIELD_OBJECTS,
)
import json
from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

# Order is the order a person reads them in: identity, then the eight legacy
# names the ranking and the API are written against, then the full
# questionnaire from app/core/image_fields.py, then how it was stored, then
# what it cost, then the file it came from.
# `people_count` and `ppe_observed` are questionnaire fields *and* legacy names.
# They are listed once, in the legacy block, because a repeated column name is a
# duplicate column in the DDL and an ambiguous one in a SELECT.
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
    "vision_model",
    # Which published wording read this photograph. NULL is the built-in
    # definitions in `image_fields.DEFAULT_STAGE_NOTE`; a number is the version
    # in `stage_prompt_versions` that was live at the time.
    #
    # Provenance, not a questionnaire field -- it is not in `image_fields.FIELDS`
    # and no model is asked for it. It is here because the stage definitions can
    # now be republished without a deploy, and a rung that starts drifting is
    # otherwise unattributable: the readings look fine, the schema accepted them,
    # and nothing on the row says which prose produced them.
    "stage_prompt_version",
    # Degrees clockwise the filed photograph was turned before it was read -- see
    # app/core/upright.py. Provenance like the line above: the questionnaire
    # answered about the turned copy, so its `image_orientation` says upright, and
    # this is the only record that the file itself is not. NULL is never checked.
    "upright_turn",
    # Which rung of the temperature ladder produced the row, and whether it is
    # a partial one. A row obtained the unusual way should be visible in the
    # export, not inferable only from the logs.
    "answer_temperature",
    "scene_truncated",
    "vision_input_tokens",
    "vision_output_tokens",
    "vision_thought_tokens",
    "image_embed_tokens",
    "total_tokens",
    "cost_usd",
    "filename",
    "mime_type",
    "content_sha256",
]

# List fields are flattened into one cell. Semicolon rather than comma because
# the model writes items like "excavator, tracked" and splitting a re-read value
# on "," would turn one item into two.
LIST_SEPARATOR = "; "

LIST_COLUMNS = ("equipment", "materials", *FIELD_LISTS)
# The questionnaire's bounded arrays of OBJECTS, stored as JSON in a TEXT cell.
#
# They cannot go through `LIST_COLUMNS`' delimiter and this is not a preference:
# `"; ".join` over a list of dicts writes `{'floor_index': 0, ...}` as a Python
# repr, which nothing can parse back and which silently loses every value.
# `floor_stages` is one of these -- four values per floor that only mean anything
# together -- so it is dumped and loaded as JSON, and `normalise` hands it back as
# a list of dicts rather than as a string.
OBJECT_COLUMNS = tuple(FIELD_OBJECTS)
INT_COLUMNS = (
    "people_count",
    *[name for name in FIELD_INTS if name != "people_count"],
    # Not a questionnaire integer -- the version of the stage definitions that
    # read the photograph. Here so `_column_type` gives it BIGINT NULL: NULL is
    # "the built-in wording", which a `TEXT NOT NULL DEFAULT ''` column could not
    # tell apart from a version nobody recorded.
    "stage_prompt_version",
    # NULL is "never checked", which 0 -- checked, already upright -- is not.
    "upright_turn",
    "vision_input_tokens",
    "vision_output_tokens",
    "vision_thought_tokens",
    "image_embed_tokens",
    "total_tokens",
)
# Read back as real booleans rather than the strings "true"/"false", so a
# caller filtering on `steel_visible` does not have to know how it is stored.
BOOL_COLUMNS = ("scene_truncated", *FIELD_BOOLS)
# `answer_temperature` is a float -- 0.0, 0.5, 1.0, the rung of the temperature
# ladder that produced the row. It belongs here and not in the text fall-through:
# "how many rows needed the hot retry" is a question asked of this column with a
# numeric comparison, and TEXT answers `answer_temperature > 0.5` with
# "operator does not exist".
FLOAT_COLUMNS = ("cost_usd", "answer_temperature")
TIMESTAMP_COLUMNS = ("created_at",)

MAX_IMAGE_ID_LENGTH = 128

TABLE = "image_scenes"


def _column_type(column: str) -> str:
    """The SQL type one column takes, and whether it may be NULL.

    Nullability is the whole reason this is not a table of TEXT. A blank
    presence flag means "the model was never asked", which is not the same as
    "the model said no" -- the questionnaire forces a value onto every flag
    precisely so the two can be told apart, and a NOT NULL column with a default
    would lose the distinction on the way back out. Integers are nullable for
    the same reason. Text columns are not: an unanswered free-text field and an
    empty one read the same to every caller, and `NOT NULL DEFAULT ''` means a
    reader never has to handle None where it declared a str.
    """
    if column == "image_id":
        return f"VARCHAR({MAX_IMAGE_ID_LENGTH}) NOT NULL"
    if column in TIMESTAMP_COLUMNS:
        return "TIMESTAMP NULL"
    if column in BOOL_COLUMNS:
        return "SMALLINT NULL"
    if column in INT_COLUMNS:
        return "BIGINT NULL"
    if column in FLOAT_COLUMNS:
        return "DECIMAL(16,8) NULL"
    return "TEXT NOT NULL DEFAULT ''"


# Generated from SCENE_COLUMNS, so a field added to the questionnaire becomes a
# column here without a second edit -- and cannot drift from what `to_row`
# writes, because both walk the same list.
#
# Kept in step with scripts/postgres_init.sql by hand; that file is the
# authority and this copy is the safety net, applied through
# RecordDatabase.ensure_table.
CREATE_TABLE_SQL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} (\n"
    + "".join(f"  {column} {_column_type(column)},\n" for column in SCENE_COLUMNS)
    + "  PRIMARY KEY (image_id)\n"
    + ");\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_created_at ON {TABLE} (created_at);\n"
    + f"CREATE INDEX IF NOT EXISTS {TABLE}_idx_scene ON {TABLE} (scene);"
)

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(SCENE_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(SCENE_COLUMNS))}) "
    f"ON CONFLICT (image_id) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in SCENE_COLUMNS[1:])
)

# Oldest first, as the append log read. `created_at` is second-precision and
# ties constantly inside one batch, so the key breaks the tie -- arbitrary, but
# stable, which is what pagination needs.
_ORDER_BY = "ORDER BY created_at IS NULL, created_at ASC, image_id ASC"


def join_list(values) -> str:
    return LIST_SEPARATOR.join(str(v).strip() for v in (values or []) if str(v).strip())


def split_list(value, comma_ok: bool = False) -> List[str]:
    """The stored cell, back as a list.

    Splits on `LIST_SEPARATOR` and nothing else by default. Guessing the
    separator from the payload -- "no semicolon in it, so it must be commas" --
    is what the semicolon exists to prevent: a *one-item* list is written with
    no separator at all, so `["excavator, tracked"]` came back as two items and
    `["SISCON TMT, Ltd"]`, a verbatim signboard transcription, came back split
    across the comma in a company name. Those corrupted lists feed
    `scene_match.jaccard`, so the damage lands on the agreement score behind a
    fraud verdict.

    `comma_ok` restores the tolerance for the one caller that needs it: the
    vector metadata joins on ", ", and `scene_match.record_from_metadata`
    rebuilds a record from it. That path never sees a value this module wrote.
    """
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if not value:
        return []
    text = str(value)
    separator = LIST_SEPARATOR
    if comma_ok and LIST_SEPARATOR.strip() not in text:
        separator = ","
    return [part.strip() for part in text.split(separator) if part.strip()]


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a raw row into the shape the API hands out.

    Numbers come back as `Decimal`, timestamps as `datetime` and lists as one
    joined string; a caller comparing `people_count` should not have to know
    that.
    """
    out: Dict[str, Any] = {column: row.get(column) for column in SCENE_COLUMNS}
    for column in INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in FLOAT_COLUMNS:
        out[column] = _as_float(out.get(column))
    for column in LIST_COLUMNS:
        out[column] = split_list(out.get(column))
    for column in OBJECT_COLUMNS:
        out[column] = _as_objects(out.get(column))
    for column in BOOL_COLUMNS:
        out[column] = _as_bool(out.get(column))
    for column in TIMESTAMP_COLUMNS:
        out[column] = _as_timestamp(out.get(column))
    return out


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """Render one record as the values that go into the table.

    Typed per column, and the mirror of `normalise`: a record written through
    here and read back through there is the record that went in.
    """
    row: Dict[str, Any] = {}
    for column in SCENE_COLUMNS:
        value = record.get(column)
        if column in TIMESTAMP_COLUMNS:
            row[column] = _as_timestamp(value)
        elif column in BOOL_COLUMNS:
            answered = _as_bool(value)
            row[column] = None if answered is None else int(answered)
        elif column in INT_COLUMNS:
            row[column] = _as_int(value)
        elif column in FLOAT_COLUMNS:
            row[column] = _as_float(value)
        elif column in OBJECT_COLUMNS:
            row[column] = _object_cell(value)
        else:
            row[column] = _cell(value)
    return row


def _object_cell(value) -> str:
    """One bounded array of objects as the JSON that goes into its TEXT cell.

    `""` and not `"[]"` for an empty answer, so the column keeps the
    `NOT NULL DEFAULT ''` shape every other text column here has and a row
    written before the field existed reads back the same as one that answered
    with nothing. `_as_objects` maps both to `[]`.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        # Already JSON, or already garbage; either way, do not double-encode.
        return value.strip()
    if not isinstance(value, (list, tuple)):
        return ""
    rows = [entry for entry in value if isinstance(entry, dict)]
    if not rows:
        return ""
    return json.dumps(rows, separators=(",", ":"), sort_keys=True)


def _as_objects(value) -> list:
    """The stored JSON back as a list of dicts. Never None, never a string.

    A cell that will not parse comes back `[]` rather than raising: a malformed
    array is one field of eighty, and losing the other seventy-nine to it would
    be the trade `salvage_json` exists to refuse.
    """
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [entry for entry in value if isinstance(entry, dict)]
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, dict)]


def _as_int(value) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_float(value) -> Optional[float]:
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_bool(value) -> Optional[bool]:
    """None for a blank value. Blank is "never answered", which is not false.

    Telling the two apart is the whole reason the questionnaire forces a value
    onto every presence flag; a reader that cannot see the difference on the way
    back out has lost it again.
    """
    if isinstance(value, bool):
        return value
    word = str(value if value is not None else "").strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes")


def _as_timestamp(value) -> Optional[str]:
    """`YYYY-MM-DD HH:MM:SS`, or None.

    The vision probe stamps an ISO 8601 string with a `T` and a `+00:00`
    offset, which a `TIMESTAMP` column will not take, and the driver hands one
    back as a `datetime`. Both directions land on the same string -- the same
    one `image_urls.ingested_at` and `image_matches.checked_at` use -- so the
    three logs can be read side by side and a row written and read back
    compares equal.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = str(value).strip()
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _cell(value) -> str:
    """Render one value as text. Lists flatten; None becomes blank, not "None"."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return join_list(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _export_cell(row: Dict[str, Any], column: str) -> str:
    """One stored value as the CSV export has always spelled it.

    The export predates the table and its dialect is a contract: flags read
    `true`/`false`/blank, not `1`/`0`, and a cost reads `0.00053`, not the
    `DECIMAL` string `0.00053000`. See `to_csv`.
    """
    value = row.get(column)
    if column in BOOL_COLUMNS:
        answered = _as_bool(value)
        return "" if answered is None else ("true" if answered else "false")
    if column in FLOAT_COLUMNS:
        number = _as_float(value)
        return "" if number is None else repr(number)
    if column in TIMESTAMP_COLUMNS:
        return _as_timestamp(value) or ""
    return _cell(value)


class SceneRecordStore:
    """The `image_scenes` table, keyed by `image_id`.

    No lock and no cache. Ingestion runs a batch concurrently and every method
    here is one statement against a pooled connection, so the database does the
    serialising -- which is the reason for moving off the CSV, where two threads
    appending at once could split a row down the middle.
    """

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        """The record database, resolved on first use -- see UrlRecordStore.db."""
        if self._db is None:
            self._db = get_record_db()
        # Columns BEFORE the table, and the order is not cosmetic -- the same
        # reason MatchRecordStore._ensure_query_url_key runs before its
        # ensure_table. On a table that already exists the CREATE is a no-op, so
        # nothing else would ever add a column.
        self._ensure_columns(self._db)
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add any questionnaire field the table predates.

        `SCENE_COLUMNS` is generated from app/core/image_fields.py and
        `_INSERT_SQL` names every one of them, so adding a field to the
        questionnaire makes every `put()` against an existing table raise on the
        missing column. The CSV store this replaced handled that case -- it
        compared the header and rewrote the file -- and the capability has to
        survive the move or the module docstring's promise that "a field added
        there becomes a column here with no second edit" is false for exactly
        the databases that matter, the ones already deployed.

        It fails silently without this, which is what makes it worth the round
        trips: `EmbeddingService._record_scene` swallows the error as a warning,
        so ingest keeps answering 200 with `recorded: false` while the scene
        table quietly stops growing.

        One pass per process. Each probe is a `LIMIT 0` that either succeeds or
        does not, and the whole thing is skipped once the memo is set.
        """
        if getattr(db, "_scene_columns_ensured", False):
            return
        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Deliberately not memoised: `ensure_table` is about to
            # create it with every column, and a later caller must still find
            # them rather than find this having declared victory.
            return
        for column in SCENE_COLUMNS:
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
        db._scene_columns_ensured = True

    # --- writing ------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> None:
        """Write one image's answers. Replaces an earlier row for the same id."""
        image_id = (record.get("image_id") or "").strip()
        if not image_id:
            raise ValueError("A scene record needs an image_id")
        row = to_row({**record, "image_id": image_id})
        self.db.execute(_INSERT_SQL, [row[column] for column in SCENE_COLUMNS])

    def delete(self, image_id: str) -> bool:
        if not image_id:
            return False
        return bool(self.db.execute(f"DELETE FROM {TABLE} WHERE image_id = %s", (image_id,)))

    def clear(self) -> int:
        """Empty the table, and report how many rows went."""
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ------------------------------------------------------------

    def get(self, image_id: str) -> Optional[Dict[str, Any]]:
        if not image_id:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s", (image_id,))
        return normalise(row) if row is not None else None

    def get_many(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Records for several ids at once, skipping ids with no record.

        This is the join: a vector search returns ids, and this turns them back
        into the answers in one query rather than one per id.
        """
        wanted = [image_id for image_id in {*image_ids} if image_id]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({placeholders})", wanted
        )
        return {row["image_id"]: normalise(row) for row in rows}

    @staticmethod
    def _where(scene: Optional[str] = None, construction_state: Optional[str] = None):
        """The filter shared by `all` and `count`, so the two cannot disagree.

        Pushed into SQL rather than applied to a full read. When this was a CSV
        the whole file was already in memory and filtering it in Python cost
        nothing; a table is not, and "read 59,000 rows to show fifty" is the one
        mistake this migration exists to avoid making.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if scene:
            clauses.append("LOWER(scene) = %s")
            params.append(str(scene).strip().lower())
        if construction_state:
            # Every name the stage has had, so a rename does not hide its history.
            from app.core.stage_ladder import stage_filter

            clause, names = stage_filter("construction_state", construction_state)
            clauses.append(clause)
            params.extend(names)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        scene: Optional[str] = None,
        construction_state: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        where, params = self._where(scene, construction_state)
        sql = f"SELECT * FROM {TABLE} {where} {_ORDER_BY}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def count(
        self, scene: Optional[str] = None, construction_state: Optional[str] = None
    ) -> int:
        where, params = self._where(scene, construction_state)
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def subject_mix(self) -> List[Dict[str, Any]]:
        """How many images of each `primary_subject`, most common first.

        `GROUP BY` rather than a read-and-tally: this is the Corpus screen's
        headline chart and it is asked for on every page load. A blank subject
        is a row the questionnaire never answered, which is its own bucket
        rather than a missing one.
        """
        subject = f"COALESCE(NULLIF(TRIM(primary_subject), ''), 'unknown')"
        rows = self.db.select(
            f"SELECT {subject} AS subject, COUNT(*) AS images "
            f"FROM {TABLE} GROUP BY {subject} "
            f"ORDER BY COUNT(*) DESC, {subject} ASC"
        )
        return [
            {"subject": row["subject"], "images": _as_int(row["images"]) or 0}
            for row in rows
        ]

    def usage_totals(self) -> Dict[str, int]:
        """The four billable token lines, summed in the database."""
        columns = (
            "vision_input_tokens",
            "vision_output_tokens",
            "vision_thought_tokens",
            "image_embed_tokens",
        )
        row = self.db.select_one(
            "SELECT "
            + ", ".join(f"COALESCE(SUM({column}), 0) AS {column}" for column in columns)
            + f", COUNT(*) AS images FROM {TABLE}"
        ) or {}
        return {column: _as_int(row.get(column)) or 0 for column in (*columns, "images")}

    def totals(self) -> Dict[str, Any]:
        """Tokens and dollars across every record held.

        One aggregate rather than a read-and-sum: this is the number on the
        Scenes screen and it is asked for on every page load.
        """
        row = self.db.select_one(
            f"""SELECT COUNT(*)                       AS images,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost_usd), 0)     AS total_cost_usd
                FROM {TABLE}"""
        ) or {}
        images = _as_int(row.get("images")) or 0
        tokens = _as_int(row.get("total_tokens")) or 0
        cost = _as_float(row.get("total_cost_usd")) or 0.0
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
        """The whole table as CSV text, for download.

        Written from the stored values rather than the normalised ones: a
        spreadsheet wants `equipment` as one semicolon-joined cell, which is
        what the column holds, not the list `normalise` turns it back into.

        The flags are the exception. They are `SMALLINT` in the table now, and
        dumping them raw would put `1`/`0` in an export that has always said
        `true`/`false` -- every scenes.csv anyone has already downloaded spells
        it that way, and a filter on `steel_visible == "true"` would silently
        match nothing. `cost_usd` gets the same treatment for the same reason:
        `DECIMAL(16,8)` stringifies as `0.00053000`, not `0.00053`. The export's
        dialect is a contract with whoever is reading it, and the storage
        changing underneath is not their problem.
        """
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=SCENE_COLUMNS)
        writer.writeheader()
        for row in self.db.select(f"SELECT * FROM {TABLE} {_ORDER_BY}"):
            writer.writerow({column: _export_cell(row, column) for column in SCENE_COLUMNS})
        return buffer.getvalue()


_scene_records: Optional[SceneRecordStore] = None


def get_scene_record_store() -> SceneRecordStore:
    global _scene_records
    if _scene_records is None:
        _scene_records = SceneRecordStore()
    return _scene_records


def reset_scene_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _scene_records
    _scene_records = None

"""Candidate stage definitions, saved but not live.

A draft is wording somebody is still working on. Until now the only two states
were "in a browser tab" and "published": a generated candidate lived in React
state, so a reload, a navigation or a closed laptop lost it, and the only way to
keep one was to publish it -- which put it in front of every photograph read
afterwards. That is a bad choice to force on somebody who wanted to sleep on it.

**A draft is deliberately NOT a version.** `stage_prompt_versions.version` is
cited by number on every scene row read under it, so those numbers have to mean
"a wording that actually judged photographs". Handing one out to a candidate that
may never be published, or may be edited five more times first, would make the
history unreadable: v4 and v7 real, v5 and v6 abandoned. Drafts get their own
counter in their own table, and publishing one mints a version at that moment.

**A draft may be invalid, and is stored anyway.** `stage_prompt.validate()` is
enforced on publish and merely *reported* here. Half-finished work is the normal
state of a draft -- a rung not yet written is not a reason to refuse to save --
and refusing the save would push people back to keeping candidates in a tab.

**Nothing here can affect a reading.** No code on the photograph path reads this
table: `build_prompt()` asks `stage_prompt.active_body()`, which only ever looks
at published rows. A draft is inert by construction rather than by discipline.

**Hand-written drafts are first class.** `model` is empty and `cost_usd` NULL for
a draft somebody typed, and the point of allowing that is that improving the
wording must not require paying Gemini $0.005 a press to get an editable body.
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.record_db import RecordDatabaseError, get_record_db
from app.core.stage_prompt import MAX_BODY, _first_value, _as_timestamp, _text, validate

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_DEFINITIONS_SQL",
    "CREATE_TABLE_SQL",
    "DEFINITIONS_TABLE",
    "DRAFT_COLUMNS",
    "StageDraftStore",
    "TABLE",
    "get_stage_draft_store",
    "reset_stage_draft_store",
]

TABLE = "stage_prompt_drafts"

DRAFT_COLUMNS = [
    "draft_id", "body", "author", "summary", "notes", "based_on",
    "model", "cost_usd", "created_at", "updated_at",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two.
#
# `notes` is the plain English that produced the body, kept beside it because it
# is the only record of what somebody was TRYING to change. A draft reopened a
# week later with the note attached can be regenerated; without it the body is
# all there is and the intent is gone.
#
# `based_on` is the version the draft was written against, NULL for one written
# against the wording in the code. It is what makes a stale draft visible: a
# draft based on v3 offered for publishing while v5 is live is about to undo two
# changes, and only this column can say so.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  draft_id    INTEGER       NOT NULL,
  body        TEXT          NOT NULL DEFAULT '',
  author      VARCHAR(64)   NOT NULL DEFAULT '',
  summary     VARCHAR(500)  NOT NULL DEFAULT '',
  notes       TEXT          NOT NULL DEFAULT '',
  based_on    INTEGER       NULL,
  model       VARCHAR(64)   NOT NULL DEFAULT '',
  cost_usd    DECIMAL(16,8) NULL,
  created_at  TIMESTAMP     NULL,
  updated_at  TIMESTAMP     NULL,
  PRIMARY KEY (draft_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_updated ON {TABLE} (updated_at);"""

# What a draft proposes, one row per STAGE rather than one blob of prose.
#
# The body above is still what a person edits and what a publish reads -- these
# rows are the same sentences split onto the stage each belongs to, rewritten on
# every save. That relation is what makes a draft answerable by stage: which
# drafts touch `plinth`, what a draft would say about stage 5, whether a draft
# still describes a stage somebody has since deleted. Keyed by `stage_id` and not
# by name, so renaming a stage does not orphan the drafts that describe it.
DEFINITIONS_TABLE = "stage_draft_definitions"

CREATE_DEFINITIONS_SQL = f"""CREATE TABLE IF NOT EXISTS {DEFINITIONS_TABLE} (
  draft_id    INTEGER       NOT NULL,
  stage_id    INTEGER       NOT NULL,
  definition  TEXT          NOT NULL DEFAULT '',
  PRIMARY KEY (draft_id, stage_id)
);
CREATE INDEX IF NOT EXISTS {DEFINITIONS_TABLE}_idx_stage ON {DEFINITIONS_TABLE} (stage_id);"""

# `DO NOTHING`, for the reason `stage_prompt` gives at length: the id is
# `MAX + 1` read in the caller's own snapshot, so two saves landing together
# compute the same one, and an upsert would have the second silently overwrite
# somebody else's draft.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(DRAFT_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(DRAFT_COLUMNS))}) "
    f"ON CONFLICT (draft_id) DO NOTHING"
)

_SAVE_ATTEMPTS = 5

# How many drafts may exist at once. Not a storage concern -- a body is two
# thousand characters -- but a list nobody can read is a list nobody uses, and
# unbounded growth here would turn "open the draft I saved" into a search.
MAX_DRAFTS = 50


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    cost = row.get("cost_usd")
    return {
        "draft_id": int(row.get("draft_id") or 0),
        "body": row.get("body") or "",
        "author": row.get("author") or None,
        "summary": row.get("summary") or "",
        "notes": row.get("notes") or "",
        "based_on": int(row["based_on"]) if row.get("based_on") is not None else None,
        "model": row.get("model") or "",
        "cost_usd": float(cost) if cost is not None else None,
        "created_at": _as_timestamp(row.get("created_at")),
        "updated_at": _as_timestamp(row.get("updated_at")),
        # Reported, never enforced -- see the module docstring. Computed on read
        # rather than stored, because the rung vocabulary can change under a
        # saved draft and a stored verdict would then be a lie.
        "problems": validate(row.get("body") or ""),
    }


class StageDraftStore:
    """The `stage_prompt_drafts` table. One row per candidate being worked on."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._db.ensure_table(DEFINITIONS_TABLE, CREATE_DEFINITIONS_SQL)
        return self._db

    # --- what a draft says, stage by stage --------------------------------

    def _write_definitions(self, cursor, draft_id: int, body: str) -> None:
        """Split a body onto the stages it describes. Replaces what was there.

        Rewritten wholesale rather than merged: a save is the whole body, and a
        definition dropped out of it has stopped being part of this draft.
        """
        from app.core.stage_ladder import current, split_body

        _, definitions = split_body(body)
        ladder = current()
        cursor.execute(
            f"DELETE FROM {DEFINITIONS_TABLE} WHERE draft_id = %s", (int(draft_id),)
        )
        for name, definition in definitions.items():
            stage_id = ladder.resolve(name)
            if stage_id is None:
                # A name no stage has ever had. The body keeps it -- a draft is
                # allowed to be wrong -- and `problems` on the row reports it.
                continue
            cursor.execute(
                f"INSERT INTO {DEFINITIONS_TABLE} (draft_id, stage_id, definition) "
                f"VALUES (%s, %s, %s) ON CONFLICT (draft_id, stage_id) DO UPDATE "
                f"SET definition = EXCLUDED.definition",
                (int(draft_id), int(stage_id), definition),
            )

    def definitions(self, draft_id: int) -> List[Dict[str, Any]]:
        """What one draft proposes, per stage, under each stage's CURRENT name."""
        from app.core.stage_ladder import current

        ladder = current()
        rows = self.db.select(
            f"SELECT stage_id, definition FROM {DEFINITIONS_TABLE} WHERE draft_id = %s "
            f"ORDER BY stage_id",
            (int(draft_id),),
        )
        out: List[Dict[str, Any]] = []
        for row in rows:
            stage_id = int(row["stage_id"])
            stage = ladder.by_id(stage_id)
            out.append({
                "stage_id": stage_id,
                "name": stage.name if stage is not None else "",
                "definition": row.get("definition") or "",
                "deleted": stage is not None and not ladder.is_live(stage_id),
            })
        return out

    def drafts_for_stage(self, stage_id: int) -> List[int]:
        """Which drafts say something about one stage. The relation, read the other way."""
        rows = self.db.select(
            f"SELECT draft_id FROM {DEFINITIONS_TABLE} WHERE stage_id = %s ORDER BY draft_id",
            (int(stage_id),),
        )
        return [int(row["draft_id"]) for row in rows]

    # --- reading ----------------------------------------------------------

    def get(self, draft_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE draft_id = %s", (int(draft_id),)
        )
        if row is None:
            return None
        found = normalise(row)
        found["definitions"] = self.definitions(found["draft_id"])
        return found

    def drafts(self, limit: int = MAX_DRAFTS) -> List[Dict[str, Any]]:
        """Newest work first -- by `updated_at`, not by id.

        A draft edited this morning is the one somebody is looking for, even if
        it was created last week and has the lower id.
        """
        rows = self.db.select(
            f"SELECT * FROM {TABLE} ORDER BY updated_at DESC NULLS LAST, draft_id DESC "
            f"LIMIT %s",
            (int(limit),),
        )
        out = [normalise(row) for row in rows]
        # One query for the lot rather than one per draft: the list is drawn on
        # every read of the rules screen.
        if out:
            from app.core.stage_ladder import current

            ladder = current()
            ids = [one["draft_id"] for one in out]
            marks = ", ".join(["%s"] * len(ids))
            related = self.db.select(
                f"SELECT draft_id, stage_id, definition FROM {DEFINITIONS_TABLE} "
                f"WHERE draft_id IN ({marks}) ORDER BY stage_id",
                ids,
            )
            by_draft: Dict[int, List[Dict[str, Any]]] = {}
            for row in related:
                stage_id = int(row["stage_id"])
                stage = ladder.by_id(stage_id)
                by_draft.setdefault(int(row["draft_id"]), []).append({
                    "stage_id": stage_id,
                    "name": stage.name if stage is not None else "",
                    "definition": row.get("definition") or "",
                    "deleted": stage is not None and not ladder.is_live(stage_id),
                })
            for one in out:
                one["definitions"] = by_draft.get(one["draft_id"], [])
        return out

    def count(self) -> int:
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))

    # --- writing ----------------------------------------------------------

    def save(
        self,
        body: str,
        author: str = "",
        summary: str = "",
        notes: str = "",
        based_on: Optional[int] = None,
        model: str = "",
        cost_usd: Optional[float] = None,
        draft_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Create a draft, or overwrite the one whose id is given.

        Passing `draft_id` is how a person keeps refining one candidate instead
        of leaving a trail of near-identical rows -- a draft is a workspace, not
        a history. The history is `stage_prompt_versions`, and it is append-only.

        An invalid body is saved and its problems are reported, deliberately.
        """
        text = _text(body)
        if not text:
            raise ValueError("An empty draft has nothing in it to save.")
        # Refused, NOT truncated. `_text(body, MAX_BODY)` used to cut here, which
        # was invisible: the stored body was clipped mid-rung and `problems` was
        # then computed from the clipped text, so a draft that had silently lost
        # half its definitions could read as ready to publish. The generation
        # budget is 25,000 tokens -- room for about twelve times this -- so the
        # case is reachable, and the person still has the text on screen to cut
        # down. Losing it quietly is the one outcome with no recovery.
        if len(text) > MAX_BODY:
            raise ValueError(
                f"{len(text)} characters, over the {MAX_BODY} limit, so it was not saved -- "
                f"the text on screen is untouched. Every photograph read under a published "
                f"body pays for its length, which is why the cap is well below what a "
                f"generation can produce."
            )
        now = _as_timestamp(datetime.now())
        row = {
            "draft_id": int(draft_id or 0),
            "body": text,
            "author": _text(author, 64),
            "summary": _text(summary, 500),
            "notes": _text(notes, 4000),
            "based_on": None if based_on is None else int(based_on),
            "model": _text(model, 64),
            "cost_usd": None if cost_usd is None else float(cost_usd),
            "created_at": now,
            "updated_at": now,
        }

        if draft_id:
            found = self.get(int(draft_id))
            if found is None:
                return self.save(
                    body, author, summary, notes, based_on, model, cost_usd, None
                )
            # `created_at` belongs to the first save. Overwriting it would make a
            # draft look new every time somebody touched it.
            row["created_at"] = found["created_at"]
            self.db.execute(
                f"UPDATE {TABLE} SET body = %s, author = %s, summary = %s, notes = %s, "
                f"based_on = %s, model = %s, cost_usd = %s, updated_at = %s "
                f"WHERE draft_id = %s",
                (
                    row["body"], row["author"], row["summary"], row["notes"],
                    row["based_on"], row["model"], row["cost_usd"], row["updated_at"],
                    int(draft_id),
                ),
            )
            with self.db.transaction() as cursor:
                self._write_definitions(cursor, int(draft_id), row["body"])
            logger.info("Updated stage draft %d", int(draft_id))
            updated = normalise(row)
            updated["definitions"] = self.definitions(int(draft_id))
            return updated

        if self.count() >= MAX_DRAFTS:
            raise ValueError(
                f"There are already {MAX_DRAFTS} saved drafts. Publish or delete one "
                f"before saving another."
            )

        db = self.db  # `ensure_table` before the transaction opens, not inside it.
        with db.transaction() as cursor:
            for _ in range(_SAVE_ATTEMPTS):
                cursor.execute(f"SELECT COALESCE(MAX(draft_id), 0) + 1 AS next FROM {TABLE}")
                row["draft_id"] = int(_first_value(cursor.fetchone()) or 1)
                cursor.execute(_INSERT_SQL, [row[column] for column in DRAFT_COLUMNS])
                if cursor.rowcount:
                    break
            else:
                raise RecordDatabaseError(
                    f"Could not find a free draft id in {_SAVE_ATTEMPTS} attempts. "
                    f"Nothing was saved."
                )
            # Same transaction as the row: a draft whose stages did not land would
            # be a draft the relation cannot see.
            self._write_definitions(cursor, row["draft_id"], row["body"])
        logger.info("Saved stage draft %d by %r", row["draft_id"], row["author"] or "unknown")
        saved = normalise(row)
        saved["definitions"] = self.definitions(saved["draft_id"])
        return saved

    def delete(self, draft_id: int) -> bool:
        db = self.db
        with db.transaction() as cursor:
            cursor.execute(
                f"DELETE FROM {DEFINITIONS_TABLE} WHERE draft_id = %s", (int(draft_id),)
            )
            cursor.execute(f"DELETE FROM {TABLE} WHERE draft_id = %s", (int(draft_id),))
            removed = cursor.rowcount
        return bool(removed)

    def clear(self) -> int:
        count = self.count()
        self.db.execute(f"DELETE FROM {DEFINITIONS_TABLE}")
        self.db.execute(f"DELETE FROM {TABLE}")
        return count


_stage_drafts: Optional[StageDraftStore] = None


def get_stage_draft_store() -> StageDraftStore:
    global _stage_drafts
    if _stage_drafts is None:
        _stage_drafts = StageDraftStore()
    return _stage_drafts


def reset_stage_draft_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _stage_drafts
    _stage_drafts = None

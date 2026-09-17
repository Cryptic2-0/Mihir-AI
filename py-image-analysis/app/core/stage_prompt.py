"""The stage definitions, editable without a deploy -- and versioned because of it.

`image_fields.py` asks one photograph fifty-nine questions, and one of them
carries almost all of the judgement: `construction_stage`, whose note defines
what each rung of the ladder LOOKS LIKE. Two thousand characters decide whether
a pile of earth is `excavation_foundation` or `plinth`, and whether a slab on its
props is still being cast. Changing that wording is the single highest-leverage
edit in the service, and until now it needed a code change and a deploy.

This module holds an override for it, one row per version.

**What can be edited here and what cannot.** The BODY -- the prose defining each
rung -- is editable. The rung NAMES belong to the ladder the version carries
(`ladder` on each row, see `app/core/stage_ladder.py`), and they change only
through that module's add, rename, delete and move, which rewrite the body in the
same publish. A rung invented in the prose alone would be a value the schema
rejects and the ladder cannot place, so `validate()` refuses a body that fails to
define any live rung, and refuses one that appears to define a rung the ladder
does not have.

**No column changes, ever.** This is a note, not a field. The questionnaire's
field list is untouched, so `scene_record.SCENE_COLUMNS` -- which is generated
from `image_fields.FIELDS` -- does not move, and no migration follows a publish.
That is the difference between editing a definition and editing a schema, and it
is why only the first is offered here.

**Publishing takes effect without a restart, and that is deliberate.**
`GeminiVisionClient` reads `build_prompt()` when it is constructed, and
`get_vision_client()` caches one per process -- so `reset_vision_client()` after
a publish is what makes the next photograph read under the new wording. Nothing
in flight is affected: a read already sent finishes under the prompt it was sent
with.

**Why versions rather than one editable string.** Prompt wording in this service
has a measured history of breaking things quietly. Rules added to the JUDGE
prompt dropped duplicate detection from 18/19 to between 1 and 5 out of 19 --
measured three times, reverted three times -- and nothing about the answers
looked malformed on the way down. A bad stage definition will not raise, will not
fail the schema, and will not be visible except as readings drifting a rung. So
every publish is a row, the one before it is one activation away, and
`image_scenes.stage_prompt_version` records which wording produced each reading.
Without that last part a regression cannot even be attributed, let alone undone.

**Version 0 is the code.** The built-in note in `image_fields.py` is the default
and is not a row here: an empty table means the service runs on the wording that
shipped with it, and so does a table whose rows are all inactive. There is no
route back to it once something is published -- the way back is to activate an
earlier version, which is a wording somebody chose rather than one nobody did.

**A database that is down falls back to the code, silently.** `active_body()`
never raises. The alternative -- a questionnaire that refuses to run because a
prompt override could not be read -- would take the pipeline down to protect a
customisation, which is the wrong way round.
"""
import logging
import re
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "StagePromptStore",
    "TABLE",
    "VERSION_COLUMNS",
    "get_stage_prompt_store",
    "reset_stage_prompt_store",
    "validate",
]

TABLE = "stage_prompt_versions"

VERSION_COLUMNS = ["version", "body", "author", "summary", "active", "created_at", "ladder"]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two.
#
# `version` is the caller's own counter and not a SERIAL: the value is shown to a
# person, written onto every scene row that was read under it, and quoted in a
# rollback, so it must be stable and readable rather than whatever a sequence
# happens to hand out after a failed insert.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  version     INTEGER       NOT NULL,
  body        TEXT          NOT NULL DEFAULT '',
  author      VARCHAR(64)   NOT NULL DEFAULT '',
  summary     VARCHAR(500)  NOT NULL DEFAULT '',
  active      SMALLINT      NULL,
  created_at  TIMESTAMP     NULL,
  ladder      TEXT          NULL,
  PRIMARY KEY (version)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_active ON {TABLE} (active);
ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS ladder TEXT NULL;"""

# `DO NOTHING`, emphatically not `DO UPDATE`. `next_version()` reads MAX+1, so
# two publishes landing together compute the SAME number -- and an upsert would
# have the second one overwrite the first, losing a version that a person was
# told had been published and that scene rows may already cite. Refusing the
# insert instead leaves the row intact and lets the caller pick a fresh number;
# `publish()` retries, and the rowcount is how it knows it needs to.
#
# `ladder` falls back to the ACTIVE row's own ladder when the caller sends none. A
# publish that only rewords a definition must not quietly drop the stages an
# earlier publish added, and reading the active ladder inside the INSERT rather
# than before the transaction keeps a concurrent stage edit from being undone.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(VERSION_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * (len(VERSION_COLUMNS) - 1))}, "
    f"COALESCE(%s, (SELECT prior.ladder FROM {TABLE} prior "
    f"WHERE prior.active = 1 ORDER BY prior.version DESC LIMIT 1))) "
    f"ON CONFLICT (version) DO NOTHING"
)

# How many times a publish will look for a free version number before giving up.
# Contention here is two people pressing Publish in the same instant, so this is
# generous; it exists to bound the loop, not to survive a stampede.
_PUBLISH_ATTEMPTS = 5

# How long a body may be. The built-in is about 2,000 characters and the whole
# prompt is 13,000, so this is loose enough for a much fuller set of definitions
# and tight enough that a runaway generation cannot quietly treble the input
# cost of every photograph read from then on.
MAX_BODY = 8000


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = str(value).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _first_value(row: Any) -> Any:
    """The one column of a one-column row, whatever the cursor hands back.

    `RecordDatabase.select` uses a dict row factory, but `transaction()` yields
    the driver's cursor directly and a caller reading it should not depend on
    which factory happens to be configured. Mirrors `RecordDatabase.scalar`.
    """
    if row is None:
        return None
    if isinstance(row, dict):
        return next(iter(row.values()), None)
    return row[0]


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    return text.replace("T", " ")[:19] if text else None


def default_body() -> str:
    """The wording that shipped, read off the questionnaire itself.

    Imported here rather than copied, so the fallback cannot drift from the code
    it is the fallback FOR. Lazy, because `image_fields` is a heavy import and
    this module is read on the request path.
    """
    from app.core.image_fields import DEFAULT_STAGE_NOTE

    return DEFAULT_STAGE_NOTE


def _defines(text: str, rung: str) -> bool:
    """Whether a line of the body starts `rung:`.

    A line start and not a substring: `cast:` is inside `slab_cast:`, and a stage
    named `cast` must not count as defined by another stage's line.
    """
    pattern = rf"^\s*{re.escape(rung)}\s*:"
    return re.search(pattern, text, re.IGNORECASE | re.MULTILINE) is not None


def validate(body: str, ladder=None) -> List[str]:
    """What is wrong with a candidate body, as a list of sentences.

    Empty means it is publishable. This is the boundary the module docstring
    describes: prose is free, the rung names are the ladder's. `ladder` is the one
    the body would be published with, and the one in force when omitted.

    Checked rather than trusted, because the body arrives from a model. A
    generation that quietly drops `plinth` would leave the questionnaire asking
    for a value it no longer describes -- the schema would still accept it, the
    ladder would still place it, and the readings would simply stop using it.
    That is exactly the kind of silent drift versions exist to undo, and it is
    cheaper to refuse it here.
    """
    from app.core.stage_ladder import NAME_PATTERN, current

    answers = (ladder if ladder is not None else current()).answers()

    problems: List[str] = []
    text = _text(body)
    if not text:
        return ["The definitions are empty."]
    if len(text) > MAX_BODY:
        problems.append(
            f"{len(text)} characters, over the {MAX_BODY} limit. Every photograph read from "
            f"then on pays for this text."
        )

    missing = [rung for rung in answers if not _defines(text, rung)]
    if missing:
        problems.append(
            "These rungs are never defined: " + ", ".join(missing)
            + ". Every value the questionnaire may answer has to be described, or the model is "
            "asked for a rung it was never told the meaning of."
        )

    # Anything shaped like a definition whose name is not a rung. Caught by
    # looking for `word:` at the start of a line, which is the shape every real
    # definition takes.
    #
    # The name test is the ladder's own pattern, digits included: `slab_cast_v1` is
    # a legal stage name, and a check that skipped anything with a digit in it
    # would wave an invented `slab_cast_v2` straight through.
    known = {rung.lower() for rung in answers}
    invented = []
    for line in text.splitlines():
        head = line.strip().split(":", 1)
        if len(head) != 2:
            continue
        name = head[0].strip().lower()
        if not name or " " in name or name in known:
            continue
        if NAME_PATTERN.match(name):
            invented.append(head[0].strip())
    if invented:
        problems.append(
            "These are not rungs on the ladder: " + ", ".join(sorted(set(invented)))
            + ". A stage is added or renamed on the ladder itself, which rewrites these lines "
            "in the same publish; here only what the stages mean can be edited."
        )
    return problems


def _ladder_from_json(raw: Optional[str]):
    """The ladder a publish will carry, for validating its body. None is the one in force."""
    if not raw:
        return None
    from app.core.stage_ladder import _from_version_row

    return _from_version_row({"version": 0, "ladder": raw})


def _forget_ladder() -> None:
    """Drop this process's copy of the ladder, so the next read sees the new version."""
    try:
        from app.core.stage_ladder import invalidate

        invalidate()
    except Exception as exc:  # noqa: BLE001 -- a cache drop must not fail a publish
        logger.warning("Could not drop the cached stage ladder: %s", exc)


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    active = row.get("active")
    return {
        "version": int(row.get("version") or 0),
        "body": row.get("body") or "",
        "author": row.get("author") or None,
        "summary": row.get("summary") or "",
        "active": bool(active) if active is not None else False,
        "created_at": _as_timestamp(row.get("created_at")),
        "ladder": row.get("ladder") or None,
    }


class StagePromptStore:
    """The `stage_prompt_versions` table, one row per published wording."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- reading ----------------------------------------------------------

    def active(self) -> Optional[Dict[str, Any]]:
        """The published wording in force, or None for the built-in."""
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE active = 1 ORDER BY version DESC LIMIT 1"
        )
        return normalise(row) if row is not None else None

    def active_body(self) -> Optional[str]:
        """The live override, or None. **Never raises.**

        Called from `build_prompt()`, which is called to read a photograph. A
        record database that cannot be reached must cost the customisation, not
        the pipeline -- so this swallows everything and the caller falls back to
        the wording in the code.
        """
        try:
            found = self.active()
        except Exception as exc:  # noqa: BLE001 -- a prompt override must not fail a read
            logger.warning("Could not read the active stage definitions: %s", exc)
            return None
        body = (found or {}).get("body") or ""
        return body or None

    def active_version(self) -> Optional[int]:
        """The live version number, or None for the wording in the code.

        Written onto every scene row as `stage_prompt_version`, which is what
        makes a drift attributable: NULL means the built-in definitions read that
        photograph, and N means version N did. Never raises, for the reason
        `active_body` does not -- provenance must not be able to fail a read.
        """
        try:
            found = self.active()
        except Exception as exc:  # noqa: BLE001 -- provenance must not fail a read
            logger.warning("Could not read the active stage version: %s", exc)
            return None
        return (found or {}).get("version") or None

    def get(self, version: int) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE version = %s", (int(version),))
        return normalise(row) if row is not None else None

    def versions(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.db.select(
            f"SELECT * FROM {TABLE} ORDER BY version DESC LIMIT %s", (int(limit),)
        )
        return [normalise(row) for row in rows]

    def next_version(self) -> int:
        return int(self.db.scalar(f"SELECT COALESCE(MAX(version), 0) FROM {TABLE}", (), 0)) + 1

    # --- writing --------------------------------------------------------------

    def publish(
        self,
        body: str,
        author: str = "",
        summary: str = "",
        *,
        ladder: Optional[str] = None,
        before_activate: Optional[Callable[[Any], None]] = None,
    ) -> Dict[str, Any]:
        """Write a new version and make it the live one.

        Refuses an invalid body rather than storing it: a version that cannot be
        activated is not history, it is litter, and the rollback list is read
        under time pressure.

        **One transaction, and the insert comes first.** Every published wording
        is meant to survive forever -- it is what a rollback selects and what
        `image_scenes.stage_prompt_version` cites -- so the two ways a publish
        could damage the history are both closed here:

        * *Overwriting.* Two publishes at once read the same `MAX(version) + 1`.
          The insert is `ON CONFLICT DO NOTHING`, so the loser writes nothing,
          sees a rowcount of 0, and takes the next number. Both versions live.
        * *A gap with nothing active.* Deactivating before the insert left a
          window -- and, if the insert then failed, a permanent state -- where no
          row was active and every photograph was quietly read under the wording
          in the code instead. The flip now happens after the row exists, in the
          same transaction, so either all three statements land or none do.

        `ladder` is the stage list this version carries, as `Ladder.to_json()`;
        None carries the active one forward. `before_activate` runs on the same
        cursor after the insert and before the flip -- it is where a stage edit
        writes its registry row, so the stage and the version citing it land
        together or not at all.
        """
        problems = validate(body, _ladder_from_json(ladder))
        if problems:
            raise ValueError(" ".join(problems))
        row = {
            "version": 0,
            # Not capped here: `validate()` above already refused an over-long
            # body, so a cut at this point could only ever be a no-op -- and a
            # truncation that looks live is one somebody will eventually rely on.
            "body": _text(body),
            "author": _text(author, 64),
            "summary": _text(summary, 500),
            # Written inactive and switched on below, so a half-applied publish
            # cannot leave two active rows or none.
            "active": 0,
            "created_at": _as_timestamp(datetime.now()),
            "ladder": ladder,
        }
        db = self.db  # `ensure_table` before the transaction opens, not inside it.
        with db.transaction() as cursor:
            for _ in range(_PUBLISH_ATTEMPTS):
                cursor.execute(f"SELECT COALESCE(MAX(version), 0) + 1 AS next FROM {TABLE}")
                row["version"] = int(_first_value(cursor.fetchone()) or 1)
                cursor.execute(_INSERT_SQL, [row[column] for column in VERSION_COLUMNS])
                if cursor.rowcount:
                    break
            else:
                raise RecordDatabaseError(
                    f"Could not find a free version number in {_PUBLISH_ATTEMPTS} attempts. "
                    f"Nothing was published and the wording in force is unchanged."
                )
            if before_activate is not None:
                before_activate(cursor)
            cursor.execute(f"UPDATE {TABLE} SET active = 0 WHERE active = 1")
            cursor.execute(
                f"UPDATE {TABLE} SET active = 1 WHERE version = %s", (row["version"],)
            )
        row["active"] = 1
        logger.info(
            "Published stage definitions v%d by %r", row["version"], row["author"] or "unknown"
        )
        _forget_ladder()
        return normalise(row)

    def activate(self, version: int) -> Optional[Dict[str, Any]]:
        """Make an earlier version live again. The rollback."""
        found = self.get(version)
        if found is None:
            return None
        self.db.execute(f"UPDATE {TABLE} SET active = 0 WHERE active = 1")
        self.db.execute(f"UPDATE {TABLE} SET active = 1 WHERE version = %s", (int(version),))
        logger.info("Activated stage definitions v%d", version)
        _forget_ladder()
        return self.get(version)

    def clear(self) -> int:
        count = int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        self.db.execute(f"DELETE FROM {TABLE}")
        return count


_stage_prompts: Optional[StagePromptStore] = None


def get_stage_prompt_store() -> StagePromptStore:
    global _stage_prompts
    if _stage_prompts is None:
        _stage_prompts = StagePromptStore()
    return _stage_prompts


def reset_stage_prompt_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _stage_prompts
    _stage_prompts = None

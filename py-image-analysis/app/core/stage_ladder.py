"""The construction-stage ladder, read from the database rather than the code.

Until this module the stages were literals in seven places -- `stage_model.LADDER`,
`image_fields.CONSTRUCTION_STAGES`, `scope_model.SLOT_RUNGS`, `tmt._GROUPS` and
three more -- and adding one, renaming one or retiring one was a deploy. Now each
stage is a row with a stable id, and which stages are live, in what order and
under what names is a property of the published stage-definition VERSION.

**Why the version, and not a table of its own.** Every photograph already records
which version of the stage definitions read it (`image_scenes.stage_prompt_version`),
and a version's body is `name: definition` lines. The names and the definitions
therefore have to move together or not at all: a rename that changed the list and
not the body would send the model a definition for a word the enum no longer
accepts, and rolling back to an older body would bring back names the list had
dropped. Storing the ladder ON the version (`stage_prompt_versions.ladder`) makes
the two one row, so a publish changes both and a rollback restores both.

**Two tables, two jobs.**

  * `construction_stages` is the REGISTRY: one row per stage that has ever
    existed, never deleted. It holds what does not change with the wording --
    the id, the role the code hooks on, the phase and steel group the forecasts
    read -- plus every name the stage has ever had. That last part is what keeps
    an old finding pointing at its stage: `image_scenes.construction_stage` holds
    the name the model answered with at the time, and a stage renamed since still
    resolves from that name to its id.
  * `stage_prompt_versions.ladder` is WHICH of those stages are live, in order,
    under which names, for that version. Deleting a stage is publishing a version
    without it. The row stays, and so does every reading that cites it.

**Names are never reused.** A name any stage has ever carried -- live, retired or
renamed away from -- cannot be given to a different stage, because an old reading
holding that word would then resolve to the wrong one. Asking for a taken name is
answered with the next free `_v1`, `_v2`.

**Code hooks on `role`, never on a name.** `slab_cast` is where the roof question
is asked, `indeterminate` is what an unreadable floor falls back to. Hard-coding
those words is what made a rename unsafe; a role survives one.

**The seed is the code, and it is also the fallback.** No record database, no
published version, or a version published before this module existed -- all of
them read the ladder below, which is exactly the seven rungs and two off-ladder
answers the service has always had. So nothing changes for any photograph until
somebody changes a stage.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "KIND_LADDER",
    "KIND_OFF_LADDER",
    "Ladder",
    "LadderEditError",
    "ROLES",
    "Stage",
    "StageNameTaken",
    "TABLE",
    "add_stage",
    "comparable",
    "current",
    "delete_stage",
    "for_version",
    "invalidate",
    "move_stage",
    "normalise_name",
    "pin",
    "rename_stage",
    "seed",
]

TABLE = "construction_stages"

KIND_LADDER = "ladder"
KIND_OFF_LADDER = "off_ladder"

# What the code hooks on. Set by the seed and never through the API: a role is a
# promise some piece of code relies on, and a person renaming a stage should not
# be able to move that promise by accident.
ROLE_START = "start"
ROLE_TERMINAL = "terminal"
ROLE_ROOF_SLAB = "roof_slab"
ROLE_RENOVATION = "renovation"
ROLE_FALLBACK = "fallback"
ROLES = (ROLE_START, ROLE_TERMINAL, ROLE_ROOF_SLAB, ROLE_RENOVATION, ROLE_FALLBACK)

# The shape every name must take. Lowercase snake_case because the name is an
# enum value the model answers with, a `name:` line in the definitions, and a
# `LOWER(column) = %s` filter -- all three depend on it. Digits are allowed so
# `slab_cast_v1` is a legal name.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
MAX_NAME = 64

# How long a read of the active ladder is trusted before the database is asked
# again. The ladder is consulted per photograph and per observation in a site
# reading -- thousands of times on one screen -- so asking every time is out of
# the question. Five seconds is how long another process may keep reading under
# a ladder that was just changed here; this process drops its copy immediately.
TTL_SECONDS = 5.0

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net. tests/test_record_db.py compares them.
#
# `stage_id` is assigned MAX+1 by the writer rather than a SERIAL, for the reason
# `stage_prompt_versions.version` is: it is cited by readings and shown to people,
# so it must be the next number and not whatever a sequence hands out after a
# rolled-back insert. `aliases` is a JSON array of every name this stage has had.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  stage_id         INTEGER       NOT NULL,
  name             VARCHAR(64)   NOT NULL,
  aliases          TEXT          NOT NULL DEFAULT '',
  role             VARCHAR(32)   NULL,
  tmt_group        VARCHAR(32)   NULL,
  phase_by_system  TEXT          NULL,
  completion_pct   REAL          NULL,
  created_by       VARCHAR(64)   NOT NULL DEFAULT '',
  created_at       TIMESTAMP     NULL,
  PRIMARY KEY (stage_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS {TABLE}_idx_name ON {TABLE} (name);"""

REGISTRY_COLUMNS = [
    "stage_id", "name", "aliases", "role", "tmt_group", "phase_by_system",
    "completion_pct", "created_by", "created_at",
]


# --- the stages ------------------------------------------------------------------


@dataclass
class Stage:
    """One stage. Treated as immutable; a rename is a new `Stage` with the old name
    moved into `aliases`."""

    stage_id: int
    name: str
    role: Optional[str] = None
    tmt_group: Optional[str] = None
    # `{structural_system: slot}` -- see `scope_model`. Empty means "whatever the
    # rung below says", which is what a newly added stage gets until somebody
    # says otherwise.
    phase_by_system: Dict[str, str] = field(default_factory=dict)
    completion_pct: Optional[float] = None
    aliases: Tuple[str, ...] = ()

    def named(self, name: str) -> "Stage":
        """This stage under another name, the old one kept as an alias."""
        if name == self.name:
            return self
        aliases = tuple(dict.fromkeys([*self.aliases, self.name]))
        aliases = tuple(alias for alias in aliases if alias != name)
        return Stage(
            stage_id=self.stage_id, name=name, role=self.role, tmt_group=self.tmt_group,
            phase_by_system=dict(self.phase_by_system), completion_pct=self.completion_pct,
            aliases=aliases,
        )


# Fixed ids for the stages that exist before anybody adds one. Published ladders
# cite these numbers, so they can never be renumbered.
SEED_IDS: Dict[str, int] = {
    "not_started": 1,
    "excavation_foundation": 2,
    "plinth": 3,
    "structural_frame": 4,
    "slab_cast": 5,
    "plaster_finishing": 6,
    "complete": 7,
    "renovation": 8,
    "indeterminate": 9,
    # Retired spellings. Real answers on rows read before a rename, in no ladder,
    # and deliberately NOT aliases of their successors: `roof_slab` asked a
    # different question than `slab_cast` does, and an alias would answer one with
    # the other. They are registry rows so old findings still resolve to a stage.
    "roof_slab": 10,
    "walls_masonry": 11,
    "roofing_slab": 12,
    "plastering_finishing": 13,
}

SEED_ROLES: Dict[str, str] = {
    "not_started": ROLE_START,
    "complete": ROLE_TERMINAL,
    "slab_cast": ROLE_ROOF_SLAB,
    "renovation": ROLE_RENOVATION,
    "indeterminate": ROLE_FALLBACK,
}


def _seed_stages() -> Tuple[List[Stage], List[Stage], List[Stage]]:
    """The ladder, the off-ladder answers and the retired stages that ship.

    Built from the constants they replace rather than copied from them, so the
    parity test is a comparison and not a tautology: if one of those modules
    moves, this moves with it and the test says so.
    """
    from app.core.scope_model import SLOT_RUNGS
    from app.core.stage_model import LADDER, LEGACY_STAGES, OFF_LADDER_ANSWERS
    from app.core.tmt import _GROUPS

    def build(name: str) -> Stage:
        return Stage(
            stage_id=SEED_IDS[name],
            name=name,
            role=SEED_ROLES.get(name),
            tmt_group=_GROUPS.get(name),
            phase_by_system={
                system: table[name] for system, table in SLOT_RUNGS.items() if name in table
            },
        )

    retired = [name for name in SEED_IDS if name not in LADDER and name not in OFF_LADDER_ANSWERS]
    for legacy in LEGACY_STAGES:
        if legacy not in retired:
            retired.append(legacy)
    return (
        [build(name) for name in LADDER],
        [build(name) for name in OFF_LADDER_ANSWERS],
        [build(name) for name in retired],
    )


# --- one ladder ------------------------------------------------------------------


class Ladder:
    """Which stages are live under one version, in order, and every stage ever.

    `rungs` is the sequence of works. `off` holds real answers with no position,
    and the stage with `role=fallback` is always LAST in it: an unreadable answer
    to a non-nullable stage field is resolved to the last enum value
    (`image_fields._as_enum`), and that must be the fallback however the list was
    edited.
    """

    def __init__(
        self,
        version: int,
        rungs: Sequence[Stage],
        off: Sequence[Stage],
        registry: Mapping[int, Stage],
        custom: bool = False,
    ):
        self.version = int(version or 0)
        self.rungs: Tuple[Stage, ...] = tuple(rungs)
        ordered_off = list(off)
        ordered_off.sort(key=lambda stage: stage.role == ROLE_FALLBACK)
        self.off: Tuple[Stage, ...] = tuple(ordered_off)
        # `custom` is whether this ladder came off a published version rather
        # than the seed. A publish that only edits wording carries a custom
        # ladder forward and leaves a seed one implicit.
        self.custom = custom

        merged: Dict[int, Stage] = dict(registry)
        for stage in self.rungs + self.off:
            known = merged.get(stage.stage_id)
            merged[stage.stage_id] = _merge(known, stage)
        self.registry: Dict[int, Stage] = merged

        self._index: Dict[str, int] = {stage.name: i for i, stage in enumerate(self.rungs)}
        self._live: Dict[str, Stage] = {stage.name: stage for stage in self.rungs + self.off}
        self._live_ids = {stage.stage_id for stage in self.rungs + self.off}
        self._resolve: Dict[str, int] = {}
        for stage in self.registry.values():
            for name in (stage.name, *stage.aliases):
                self._resolve.setdefault(name, stage.stage_id)
        for stage in self.rungs + self.off:
            self._resolve[stage.name] = stage.stage_id

    # --- names ---------------------------------------------------------------

    def names(self) -> Tuple[str, ...]:
        """The rungs, in order. What `stage_model.LADDER` used to be."""
        return tuple(stage.name for stage in self.rungs)

    def off_names(self) -> Tuple[str, ...]:
        return tuple(stage.name for stage in self.off)

    def answers(self) -> Tuple[str, ...]:
        """Every value the model may answer with, fallback last."""
        return self.names() + self.off_names()

    def retired(self) -> List[Stage]:
        """Stages in the registry that are in neither list, oldest id first."""
        return [
            stage for stage_id, stage in sorted(self.registry.items())
            if stage_id not in self._live_ids
        ]

    def retired_names(self) -> Tuple[str, ...]:
        return tuple(stage.name for stage in self.retired())

    def taken_names(self) -> set:
        """Every name any stage has ever had. None of them may be given out again."""
        return set(self._resolve)

    # --- lookups ---------------------------------------------------------------

    def index(self, name: Optional[str]) -> Optional[int]:
        """Where a name sits on the ladder, 0 first; None off it or unknown."""
        if not name:
            return None
        return self._index.get(str(name).strip().lower())

    def live(self, name: Optional[str]) -> Optional[Stage]:
        if not name:
            return None
        return self._live.get(str(name).strip().lower())

    def resolve(self, name: Optional[str]) -> Optional[int]:
        """The id behind any name a stage has ever had, live or not."""
        if not name:
            return None
        return self._resolve.get(str(name).strip().lower())

    def by_id(self, stage_id: Optional[int]) -> Optional[Stage]:
        if stage_id is None:
            return None
        return self.registry.get(int(stage_id))

    def is_live(self, stage_id: int) -> bool:
        return int(stage_id) in self._live_ids

    def role(self, role: str) -> Optional[Stage]:
        """The live stage carrying a role, or None if no live stage does."""
        for stage in self.rungs + self.off:
            if stage.role == role:
                return stage
        return None

    def role_name(self, role: str) -> Optional[str]:
        found = self.role(role)
        return found.name if found else None

    # --- what the forecasts read ------------------------------------------------

    def _inherited(self, name: Optional[str], pick: Callable[[Stage], Any]) -> Any:
        """A rung's own value, else the nearest rung below it that has one, else above.

        A stage added between two others has no phase and no steel group until
        somebody sets them, and the honest default is the work it sits on top of.
        """
        position = self.index(name)
        if position is None:
            return None
        order = list(range(position, -1, -1)) + list(range(position + 1, len(self.rungs)))
        for i in order:
            value = pick(self.rungs[i])
            if value:
                return value
        return None

    def phase(self, system: Optional[str], name: Optional[str]) -> Optional[str]:
        """`scope_model.slot_for_rung`, off the rows. Unknown systems read as indeterminate."""
        wanted = str(system or "").strip().lower()

        def pick(stage: Stage) -> Optional[str]:
            table = stage.phase_by_system
            if not table:
                return None
            return table.get(wanted) or table.get("indeterminate")

        return self._inherited(name, pick)

    def tmt_group(self, name: Optional[str]) -> Optional[str]:
        return self._inherited(name, lambda stage: stage.tmt_group)

    def completion_pct(self, name: Optional[str]) -> Optional[float]:
        stage = self.live(name)
        return stage.completion_pct if stage is not None and self.index(name) is not None else None

    # --- serialising -------------------------------------------------------------

    def to_json(self) -> str:
        """What `stage_prompt_versions.ladder` holds: ids and names, nothing else."""
        return json.dumps(
            {
                KIND_LADDER: [{"stage_id": s.stage_id, "name": s.name} for s in self.rungs],
                KIND_OFF_LADDER: [{"stage_id": s.stage_id, "name": s.name} for s in self.off],
            },
            separators=(",", ":"),
        )

    def rows(self) -> List[Dict[str, Any]]:
        """Every stage as the API returns it: live ones in order, then retired."""
        out: List[Dict[str, Any]] = []
        for position, stage in enumerate(self.rungs):
            out.append(_row(stage, KIND_LADDER, position, deleted=False))
        for stage in self.off:
            out.append(_row(stage, KIND_OFF_LADDER, None, deleted=False))
        for stage in self.retired():
            out.append(_row(stage, None, None, deleted=True))
        return out

    def with_lists(self, rungs: Sequence[Stage], off: Sequence[Stage]) -> "Ladder":
        """The same registry under a different live list. Used by the editors."""
        return Ladder(self.version, rungs, off, self.registry, custom=True)


def _row(stage: Stage, kind: Optional[str], position: Optional[int], deleted: bool) -> Dict[str, Any]:
    return {
        "stage_id": stage.stage_id,
        "name": stage.name,
        "label": stage.name.replace("_", " "),
        "kind": kind,
        "position": position,
        "role": stage.role,
        "deleted": deleted,
        "aliases": list(stage.aliases),
    }


def _merge(known: Optional[Stage], live: Stage) -> Stage:
    """A live entry (id and name off a version) over the registry's row for that id."""
    if known is None:
        return live
    if known.name == live.name:
        return known
    aliases = tuple(dict.fromkeys([*known.aliases, known.name]))
    return Stage(
        stage_id=known.stage_id, name=live.name, role=known.role, tmt_group=known.tmt_group,
        phase_by_system=dict(known.phase_by_system), completion_pct=known.completion_pct,
        aliases=tuple(alias for alias in aliases if alias != live.name),
    )


# --- where the ladder in force comes from ---------------------------------------------


_seeds: Dict[int, Ladder] = {}


def seed(version: int = 0) -> Ladder:
    """The ladder that ships. What every read uses until a stage is changed.

    Built once per version number: it is consulted for every reading that
    predates the editable ladder, and it cannot change without a deploy.
    """
    number = int(version or 0)
    found = _seeds.get(number)
    if found is None:
        rungs, off, retired = _seed_stages()
        registry = {stage.stage_id: stage for stage in rungs + off + retired}
        found = _seeds[number] = Ladder(number, rungs, off, registry, custom=False)
    return found


def _registry_row(row: Mapping[str, Any]) -> Stage:
    def loads(raw: Any, empty: Any) -> Any:
        if raw in (None, ""):
            return empty
        if isinstance(raw, (list, dict)):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return empty

    pct = row.get("completion_pct")
    return Stage(
        stage_id=int(row["stage_id"]),
        name=str(row.get("name") or "").strip().lower(),
        role=(row.get("role") or None),
        tmt_group=(row.get("tmt_group") or None),
        phase_by_system={
            str(k): str(v) for k, v in (loads(row.get("phase_by_system"), {}) or {}).items()
        },
        completion_pct=float(pct) if pct is not None else None,
        aliases=tuple(str(a) for a in (loads(row.get("aliases"), []) or [])),
    )


def _read_registry() -> Dict[int, Stage]:
    """The seed's stages, overlaid by whatever the database holds."""
    registry = dict(seed().registry)
    from app.core.record_db import get_record_db

    db = get_record_db()
    db.ensure_table(TABLE, CREATE_TABLE_SQL)
    for row in db.select(f"SELECT * FROM {TABLE} ORDER BY stage_id"):
        stage = _registry_row(row)
        registry[stage.stage_id] = stage
    return registry


def _from_version_row(row: Optional[Mapping[str, Any]]) -> Ladder:
    """The ladder a `stage_prompt_versions` row was published with."""
    if not row:
        return seed()
    version = int(row.get("version") or 0)
    raw = row.get("ladder")
    if not raw:
        # Published before stages were editable, or never changed since: the seed.
        return seed(version)
    data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    registry = _read_registry()

    def build(entries: Iterable[Mapping[str, Any]]) -> List[Stage]:
        out: List[Stage] = []
        for entry in entries or []:
            stage_id = int(entry["stage_id"])
            name = str(entry["name"]).strip().lower()
            known = registry.get(stage_id)
            out.append(known.named(name) if known is not None else Stage(stage_id, name))
        return out

    return Ladder(
        version,
        build(data.get(KIND_LADDER)),
        build(data.get(KIND_OFF_LADDER)),
        registry,
        custom=True,
    )


_lock = threading.Lock()
_current: Optional[Ladder] = None
_checked_at = 0.0
_pinned: Optional[Ladder] = None
_versions: Dict[int, Ladder] = {}


def current() -> Ladder:
    """The ladder in force. **Never raises**; a database it cannot read costs the
    edit, not the pipeline, and the last ladder it did read stands.
    """
    global _current, _checked_at
    if _pinned is not None:
        return _pinned
    now = time.monotonic()
    if _current is not None and now - _checked_at < TTL_SECONDS:
        return _current
    with _lock:
        if _current is not None and time.monotonic() - _checked_at < TTL_SECONDS:
            return _current
        _current = _load_active(_current)
        _checked_at = time.monotonic()
        return _current


def _load_active(last: Optional[Ladder]) -> Ladder:
    try:
        from app.core.record_db import record_db_enabled

        if not record_db_enabled():
            return seed()
        from app.core.stage_prompt import get_stage_prompt_store

        return _from_version_row(get_stage_prompt_store().active())
    except Exception as exc:  # noqa: BLE001 -- the ladder must never fail a read
        logger.warning("Could not read the stage ladder in force: %s", exc)
        return last or seed()


def for_version(version: Optional[int]) -> Ladder:
    """The ladder a given version was published with. None and 0 are the seed.

    Cached for good: a published version is never edited, so its ladder cannot
    change under it.
    """
    number = int(version or 0)
    if number <= 0:
        return seed()
    if _pinned is not None and _pinned.version == number:
        return _pinned
    found = _versions.get(number)
    if found is not None:
        return found
    try:
        from app.core.stage_prompt import get_stage_prompt_store

        ladder = _from_version_row(get_stage_prompt_store().get(number))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the stage ladder of v%s: %s", number, exc)
        return current()
    _versions[number] = ladder
    return ladder


def invalidate() -> None:
    """Forget the ladder in force. Called after every publish and activation."""
    global _current, _checked_at
    with _lock:
        _current = None
        _checked_at = 0.0


@contextmanager
def pin(ladder: Ladder, versions: Optional[Mapping[int, Ladder]] = None):
    """Use this ladder, and no database, for the duration. For tests."""
    global _pinned
    held_pin, held_versions = _pinned, dict(_versions)
    _pinned = ladder
    if versions:
        _versions.update({int(k): v for k, v in versions.items()})
    try:
        yield ladder
    finally:
        _pinned = held_pin
        _versions.clear()
        _versions.update(held_versions)


def live_name(name: Optional[str]) -> Optional[str]:
    """What a stage a reading names is called NOW.

    A reading stores the word the model answered with at the time. If that stage
    has been renamed since, the old word still resolves to its id, and this returns
    the id's current name -- so an old `slab_cast` finding reads as the renamed
    stage rather than as an unknown one. Unknown or retired names come back as-is.
    """
    if not name:
        return name
    ladder = current()
    stage_id = ladder.resolve(name)
    if stage_id is None or not ladder.is_live(stage_id):
        return name
    return ladder.by_id(stage_id).name


def every_name(name: Optional[str]) -> List[str]:
    """Every word a stage has been stored under, for filtering stored findings.

    A filter on `slab_poured` must also find the rows read as `slab_cast` before
    the rename, or renaming a stage would hide its own history. Unknown names come
    back alone, so a filter on one still behaves as an exact match.
    """
    clean = str(name or "").strip().lower()
    if not clean:
        return []
    ladder = current()
    stage = ladder.by_id(ladder.resolve(clean))
    if stage is None:
        return [clean]
    return list(dict.fromkeys([stage.name, *stage.aliases, clean]))


def stage_filter(column: str, name: Optional[str]) -> Tuple[str, List[str]]:
    """`LOWER(column) = %s`, widened to `IN (...)` when the stage has had other names."""
    names = every_name(name)
    if len(names) <= 1:
        return f"LOWER({column}) = %s", names
    return f"LOWER({column}) IN ({', '.join(['%s'] * len(names))})", names


# --- comparing two readings taken under different ladders ----------------------------


def comparable(
    older: Optional[str],
    older_version: Optional[int],
    newer: Optional[str],
    newer_version: Optional[int],
) -> Optional[int]:
    """The rung step from `older` to `newer`, or None when it cannot honestly be taken.

    Subtracting positions is only fair when both photographs were ASKED the same
    question about the stretch of ladder between their two answers. Add a stage
    between `structural_frame` and `slab_cast` and a photograph read before the
    addition never had the chance to answer with it -- so the older reading's
    `slab_cast` and the newer one's new rung would subtract to "regressed", and
    that puts a false `not_progressing` flag on a verdict.

    So the step is taken only when both stages are rungs in both ladders AND the
    run of rungs between them, inclusive, is the same stages in the same order in
    both. A rename changes neither ids nor order, so it never blocks a comparison.
    """
    left = for_version(older_version)
    right = for_version(newer_version)
    left_id = left.resolve(older)
    right_id = right.resolve(newer)
    if left_id is None or right_id is None:
        return None

    def run(ladder: Ladder) -> Optional[Tuple[int, List[int]]]:
        ids = [stage.stage_id for stage in ladder.rungs]
        if left_id not in ids or right_id not in ids:
            return None
        a, b = ids.index(left_id), ids.index(right_id)
        low, high = min(a, b), max(a, b)
        return b - a, ids[low:high + 1]

    one, other = run(left), run(right)
    if one is None or other is None or one[1] != other[1]:
        return None
    return one[0]


# --- editing ----------------------------------------------------------------------------


class LadderEditError(ValueError):
    """An edit that would leave the ladder broken. The message is for a person."""


class StageNameTaken(LadderEditError):
    """The name has been used by a stage before. `proposed` is the next free one."""

    def __init__(self, name: str, proposed: str):
        self.name = name
        self.proposed = proposed
        super().__init__(
            f"`{name}` has already been used by a stage, and a name is never given to a "
            f"second one -- older findings still read under it. `{proposed}` is free."
        )


_VERSION_SUFFIX = re.compile(r"_v\d+$")


def normalise_name(raw: Any) -> str:
    """`Structural Frames` -> `structural_frames`. The only shape a name may take."""
    text = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower())
    return text.strip("_")[:MAX_NAME]


def base_name(name: str) -> str:
    """`slab_cast_v2` -> `slab_cast`. What two names are compared on for the warning."""
    return _VERSION_SUFFIX.sub("", name)


def propose_name(name: str, taken: Iterable[str]) -> str:
    """The lowest free `_vN` on this name's base. `slab_cast` -> `slab_cast_v1`."""
    used = set(taken)
    base = base_name(name)
    number = 1
    while f"{base}_v{number}" in used:
        number += 1
    return f"{base}_v{number}"


def _check_name(name: str) -> None:
    if not name:
        raise LadderEditError("A stage needs a name.")
    if not NAME_PATTERN.match(name):
        raise LadderEditError(
            f"`{name}` is not a usable name. Use lowercase letters, digits and underscores, "
            f"starting with a letter."
        )


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _line_pattern(name: str) -> "re.Pattern[str]":
    return re.compile(rf"^\s*{re.escape(name)}\s*:", re.IGNORECASE)


def _find_line(lines: List[str], name: str) -> Optional[int]:
    pattern = _line_pattern(name)
    for i, line in enumerate(lines):
        if pattern.match(line):
            return i
    return None


def _body_rename(body: str, old: str, new: str) -> str:
    lines = body.split("\n")
    i = _find_line(lines, old)
    if i is None:
        raise LadderEditError(
            f"The definitions in force never define `{old}`, so there is no line to rename."
        )
    lines[i] = _line_pattern(old).sub(f"{new}:", lines[i], count=1)
    return "\n".join(lines)


def _body_remove(body: str, name: str) -> str:
    lines = body.split("\n")
    i = _find_line(lines, name)
    if i is None:
        return body
    del lines[i]
    return "\n".join(lines)


def _body_insert(body: str, line: str, *, after: Optional[str], before: Optional[str]) -> str:
    """Put a definition line next to its neighbour's, so the body reads in ladder order."""
    lines = body.split("\n")
    if after is not None:
        i = _find_line(lines, after)
        if i is not None:
            lines.insert(i + 1, line)
            return "\n".join(lines)
    if before is not None:
        i = _find_line(lines, before)
        if i is not None:
            lines.insert(i, line)
            return "\n".join(lines)
    lines.append(line)
    return "\n".join(lines)


def _live_body() -> str:
    from app.core.image_fields import stage_note

    return stage_note()


def _warnings_for(name: str, ladder: Ladder, stage_id: Optional[int] = None) -> List[str]:
    """The near-duplicate warning: two live stages the model can hardly tell apart."""
    base = base_name(name)
    twins = [
        stage.name for stage in ladder.rungs + ladder.off
        if stage.name != name and stage.stage_id != stage_id and base_name(stage.name) == base
    ]
    if not twins:
        return []
    return [
        f"`{name}` is live beside {', '.join(f'`{t}`' for t in twins)}. The model is offered "
        f"both as separate answers, and readings will split between them unpredictably "
        f"unless their definitions say clearly how they differ."
    ]


def _publish(
    ladder: Ladder,
    body: str,
    *,
    author: str,
    summary: str,
    registry_writes: Sequence[Tuple[str, Sequence[Any]]] = (),
) -> Dict[str, Any]:
    """Validate the body against the new ladder, then write registry and version together."""
    from app.core.stage_prompt import get_stage_prompt_store, validate

    problems = validate(body, ladder)
    if problems:
        raise LadderEditError(" ".join(problems))

    def before_activate(cursor) -> None:
        # The seed's stages go in first, idempotently, so the registry always has
        # a row for every id a published ladder cites -- including the nine that
        # existed before anybody edited anything.
        for stage in seed().registry.values():
            cursor.execute(_UPSERT_SEED_SQL, _registry_params(stage, "seed"))
        for sql, params in registry_writes:
            cursor.execute(sql, params)

    published = get_stage_prompt_store().publish(
        body, author, summary, ladder=ladder.to_json(), before_activate=before_activate,
    )
    invalidate()
    return published


_INSERT_STAGE_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(REGISTRY_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(REGISTRY_COLUMNS))})"
)
_UPSERT_SEED_SQL = _INSERT_STAGE_SQL + " ON CONFLICT (stage_id) DO NOTHING"


def _registry_params(stage: Stage, author: str) -> List[Any]:
    return [
        stage.stage_id,
        stage.name,
        json.dumps(list(stage.aliases)),
        stage.role,
        stage.tmt_group,
        json.dumps(stage.phase_by_system) if stage.phase_by_system else None,
        stage.completion_pct,
        str(author or "")[:64],
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    ]


def _fresh() -> Ladder:
    """The ladder in force, read now rather than from the five-second cache.

    Every edit starts here: an edit computed from a copy another process has
    already superseded would publish a ladder that silently undoes that change.
    """
    invalidate()
    return current()


def add_stage(
    name: str,
    definition: str,
    *,
    position: Optional[int] = None,
    kind: str = KIND_LADDER,
    author: str = "",
) -> Dict[str, Any]:
    """A new stage, with its definition, published as a new version.

    `position` is where on the ladder it goes (0 first; None or past the end is
    last). An off-ladder answer has no position and is placed before the fallback.
    A name that has ever been used raises `StageNameTaken` with the free `_vN`.
    """
    ladder = _fresh()
    clean = normalise_name(name)
    _check_name(clean)
    if clean in ladder.taken_names():
        raise StageNameTaken(clean, propose_name(clean, ladder.taken_names()))
    text = _one_line(definition)
    if not text:
        raise LadderEditError(
            "A new stage needs a definition. The model is only ever as good as the sentence "
            "that tells it what the stage looks like."
        )
    if kind not in (KIND_LADDER, KIND_OFF_LADDER):
        raise LadderEditError(f"`{kind}` is not a kind of stage.")

    stage_id = max(ladder.registry) + 1 if ladder.registry else 1
    stage = Stage(stage_id=stage_id, name=clean)
    rungs, off = list(ladder.rungs), list(ladder.off)
    body = _live_body()
    line = f"{clean}: {text}"
    if kind == KIND_LADDER:
        at = len(rungs) if position is None else max(0, min(int(position), len(rungs)))
        after = rungs[at - 1].name if at > 0 else None
        before = rungs[at].name if at < len(rungs) else (off[0].name if off else None)
        rungs.insert(at, stage)
        body = _body_insert(body, line, after=after, before=before)
    else:
        fallback = ladder.role(ROLE_FALLBACK)
        off.insert(len(off) - 1 if fallback is not None else len(off), stage)
        body = _body_insert(body, line, after=None, before=fallback.name if fallback else None)

    updated = ladder.with_lists(rungs, off)
    published = _publish(
        updated, body, author=author, summary=f"Added stage {clean}",
        registry_writes=[(_INSERT_STAGE_SQL, _registry_params(stage, author))],
    )
    return {"version": published, "stage": _row(stage, kind, updated.index(clean), False),
            "warnings": _warnings_for(clean, updated, stage_id)}


def rename_stage(stage_id: int, name: str, *, author: str = "") -> Dict[str, Any]:
    """A live stage under a new name. Its definition line is renamed in the same version."""
    ladder = _fresh()
    target = ladder.by_id(stage_id)
    if target is None or not ladder.is_live(stage_id):
        raise LadderEditError(f"There is no live stage with id {stage_id} to rename.")
    clean = normalise_name(name)
    _check_name(clean)
    if clean == target.name:
        raise LadderEditError(f"`{clean}` is already this stage's name.")
    own = {target.name, *target.aliases}
    taken = ladder.taken_names() - own
    if clean in taken:
        raise StageNameTaken(clean, propose_name(clean, ladder.taken_names()))

    renamed = target.named(clean)
    rungs = [renamed if s.stage_id == target.stage_id else s for s in ladder.rungs]
    off = [renamed if s.stage_id == target.stage_id else s for s in ladder.off]
    body = _body_rename(_live_body(), target.name, clean)
    updated = ladder.with_lists(rungs, off)
    published = _publish(
        updated, body, author=author, summary=f"Renamed stage {target.name} to {clean}",
        registry_writes=[(
            f"UPDATE {TABLE} SET name = %s, aliases = %s WHERE stage_id = %s",
            [clean, json.dumps(list(renamed.aliases)), target.stage_id],
        )],
    )
    return {"version": published, "stage": _row(renamed, None, updated.index(clean), False),
            "warnings": _warnings_for(clean, updated, target.stage_id)}


def delete_stage(stage_id: int, *, author: str = "") -> Dict[str, Any]:
    """Take a stage off the live ladder. The row, and every finding citing it, stays."""
    ladder = _fresh()
    target = ladder.by_id(stage_id)
    if target is None or not ladder.is_live(stage_id):
        raise LadderEditError(f"There is no live stage with id {stage_id} to delete.")
    if target.role == ROLE_FALLBACK:
        raise LadderEditError(
            f"`{target.name}` is what an unreadable floor falls back to, and the questionnaire "
            f"cannot run without one. It can be renamed but not deleted."
        )
    rungs = [s for s in ladder.rungs if s.stage_id != target.stage_id]
    off = [s for s in ladder.off if s.stage_id != target.stage_id]
    if not rungs:
        raise LadderEditError("That is the last stage on the ladder; a ladder needs at least one.")
    updated = ladder.with_lists(rungs, off)
    body = _body_remove(_live_body(), target.name)
    published = _publish(updated, body, author=author, summary=f"Deleted stage {target.name}")
    warnings = []
    if target.role:
        warnings.append(
            f"`{target.name}` carried the `{target.role}` role, and nothing live does now. "
            f"What depended on it stops answering until a stage with that role is live again."
        )
    return {"version": published, "stage": _row(target, None, None, True), "warnings": warnings}


def move_stage(stage_id: int, position: int, *, author: str = "") -> Dict[str, Any]:
    """Move a rung to another position on the ladder."""
    ladder = _fresh()
    target = ladder.by_id(stage_id)
    at_now = ladder.index(target.name) if target is not None else None
    if target is None or at_now is None:
        raise LadderEditError(f"There is no rung with id {stage_id} to move.")
    rungs = [s for s in ladder.rungs if s.stage_id != target.stage_id]
    at = max(0, min(int(position), len(rungs)))
    if at == at_now:
        raise LadderEditError(f"`{target.name}` is already at position {at}.")
    rungs.insert(at, target)
    body = _body_remove(_live_body(), target.name)
    lines = _live_body().split("\n")
    own = lines[_find_line(lines, target.name)] if _find_line(lines, target.name) is not None else None
    if own is not None:
        after = rungs[at - 1].name if at > 0 else None
        before = rungs[at + 1].name if at + 1 < len(rungs) else None
        body = _body_insert(body, own, after=after, before=before)
    updated = ladder.with_lists(rungs, list(ladder.off))
    published = _publish(
        updated, body, author=author, summary=f"Moved stage {target.name} to position {at}",
    )
    return {"version": published, "stage": _row(target, KIND_LADDER, at, False), "warnings": []}

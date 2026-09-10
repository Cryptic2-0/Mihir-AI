"""Rewrite the stored `construction_stage` values onto the current ladder.

`app/core/stage_model.LADDER` was changed once, and not compatibly. Three of the
seven rungs moved:

    roofing_slab          ->  roof_slab            a rename, nothing else
    plastering_finishing  ->  plaster_finishing    a rename, nothing else
    walls_masonry         ->  structural_frame     a JUDGEMENT, see below

and one rung was added -- `plinth`, between the foundation and the frame -- which
no already-read image can ever carry. Nothing was asked about the plinth when
those images were read, so nothing is invented here to fill it: an image that
answered `excavation_foundation` stays there, and only an image read since the
change can come back `plinth`.

**Why the code has no alias table.** `stage_model` could have mapped the old
spellings on read and left the data alone. It deliberately does not: an alias is
invisible, it makes the stored value and the reported value differ for ever, and
the third mapping above is not a rename that an alias could honestly hide. So the
values are rewritten once, here, where the decision is stated and can be argued
with.

**`walls_masonry` -> `structural_frame` is the judgement, and it is a demotion in
information, not in position.** The old ladder ran frame < walls < slab and split
the load-carrying work in two. The current one does not: raising load-bearing
walls IS `structural_frame`, and an infill panel between frames that already
stand is not a rung at all. Those two are indistinguishable in a stored row --
`structural_system` tells you which building it was, but not which of the two the
photograph showed -- so both land on the rung that is honest for the first and
one rung early for the second. Early rather than late on purpose: a site reported
further along than it is reads as progress that did not happen, and
`scene_verdict.derive_progress` calls that `regressed` on the next visit and puts
a genuine visit on somebody's worklist.

Run it with `--apply`. Without it nothing is written and you get the counts.

    python scripts/rename_construction_stages.py
    python scripts/rename_construction_stages.py --apply

**`--drop-verdict-stage-columns` is a separate, destructive step** and is not
implied by `--apply`. Seven columns came off `image_comparisons` with this change
-- `stage`, `stage_basis`, `stage_confidence`, `indicators`, `stage_days`,
`floor_level`, `floor_level_note` -- and an existing database still has them,
holding the answers of every row judged before the change. Nothing reads them,
every insert works without naming them, and they cost nothing but disk. Drop them
only when you are sure nobody wants to read what those rows said, and take a dump
first: this is the one operation in this script that destroys an answer rather
than restating it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.record_db import RecordDatabaseError, get_record_db  # noqa: E402
from app.core.stage_model import LADDER  # noqa: E402

# The old spelling to the current rung. Read the module docstring before changing
# the third one -- it is the only entry here that is a judgement rather than a
# rename.
RENAMES: Tuple[Tuple[str, str], ...] = (
    ("roofing_slab", "roof_slab"),
    # The second rename, and the reason for it is not cosmetic: `roof_slab` asked
    # whether a slab was THE ROOF, which is a positional fact a photograph cannot
    # show -- a slab over the second floor of a planned G+3 and a slab that is the
    # roof are the same picture. `slab_cast` records only what is visible, and
    # `app/core/floor_stage._roof_call` decides the rest against the CRM's planned
    # floor count.
    #
    # NOT RUN as part of that change, by decision: new readings are correct from
    # now on, and the rows already carrying `roof_slab` keep it and report no rung
    # (`stage_model.LEGACY_STAGES`). Run this only if you decide you want the
    # history rewritten too -- and note it CANNOT recover the roof/floor
    # distinction, because the old value never held it.
    ("roof_slab", "slab_cast"),
    ("plastering_finishing", "plaster_finishing"),
    ("walls_masonry", "structural_frame"),
)

# The verdict columns that came off `image_comparisons`. Dropped only when asked
# for explicitly.
DEAD_VERDICT_COLUMNS: Tuple[str, ...] = (
    "stage",
    "stage_basis",
    "stage_confidence",
    "indicators",
    "stage_days",
    "floor_level",
    "floor_level_note",
)

# Guard against the table of renames drifting off the ladder it targets. Every
# destination has to be a rung that exists, or this script writes values nothing
# can read -- which is the bug it exists to fix, made worse.
for _old, _new in RENAMES:
    assert _new in LADDER, f"{_new!r} is not on stage_model.LADDER"
    assert _old not in LADDER, f"{_old!r} is still on the ladder; it needs no rename"


def counts(db) -> Dict[str, int]:
    """How many rows carry each old spelling. Case-insensitive, as the writes are."""
    found: Dict[str, int] = {}
    for old, _new in RENAMES:
        found[old] = int(
            db.scalar(
                "SELECT COUNT(*) FROM image_scenes WHERE LOWER(construction_stage) = %s",
                [old],
                0,
            )
        )
    return found


def dead_columns(db) -> List[str]:
    """Which of the seven the database still has. Empty on a schema built since."""
    rows = db.select(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'image_comparisons' AND column_name = ANY(%s)",
        [list(DEAD_VERDICT_COLUMNS)],
    )
    return sorted(str(row["column_name"]) for row in rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="write the renames; without it nothing is written"
    )
    parser.add_argument(
        "--drop-verdict-stage-columns",
        action="store_true",
        help="ALSO drop the seven dead stage columns from image_comparisons. Destructive, "
             "not implied by --apply, and it discards what pre-change rows said.",
    )
    args = parser.parse_args()

    try:
        db = get_record_db()
    except RecordDatabaseError as exc:
        print(f"No record database: {exc}")
        return 2

    before = counts(db)
    total = sum(before.values())
    print("image_scenes.construction_stage, rows carrying an old spelling:")
    for old, new in RENAMES:
        print(f"  {old:22s} -> {new:18s} {before[old]:>8,}")
    print(f"  {'':22s}    {'total':18s} {total:>8,}")

    dead = dead_columns(db)
    if dead:
        print(f"\nimage_comparisons still has {len(dead)} dead stage column(s): {', '.join(dead)}")

    if not args.apply:
        print("\nDry run. Nothing written. Add --apply to rewrite the stored values.")
        return 0

    if total:
        # One transaction: a half-renamed corpus reports two different ladders at
        # once, and every share on the Stage detection screen would be against a
        # denominator that moved while it was being read.
        with db.transaction() as cursor:
            for old, new in RENAMES:
                cursor.execute(
                    "UPDATE image_scenes SET construction_stage = %s "
                    "WHERE LOWER(construction_stage) = %s",
                    [new, old],
                )
        print(f"\nRewrote {total:,} row(s).")
    else:
        print("\nNothing to rewrite.")

    if args.drop_verdict_stage_columns:
        if not dead:
            print("No dead stage columns to drop.")
        else:
            with db.transaction() as cursor:
                for column in dead:
                    cursor.execute(f"ALTER TABLE image_comparisons DROP COLUMN {column}")
            print(f"Dropped {len(dead)} column(s): {', '.join(dead)}")

    after = counts(db)
    left = sum(after.values())
    print(f"Old spellings left: {left:,}")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

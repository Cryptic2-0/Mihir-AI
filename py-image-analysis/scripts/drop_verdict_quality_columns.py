"""Drop the three quality columns from `image_comparisons`.

`quality_left`, `quality_right` and `quality_note` were the verdict layer's own
read of whether a photograph could be looked at. They are gone from the code:
whether a photograph is readable is gate 1's question, measured at the front door
and stored on `image_intake` (`quality_status`, `quality_reason`, `quality_blur`,
`quality_brightness`), with the model's own sharpness answer on
`image_scenes.image_quality`. Deriving it a third time onto every comparison fed
one flag, and that flag was removed for the same reason.

The application never dropped a column -- its schema code added and never
removed -- so a database that has been written to still has these three, holding
values nothing reads. This is the one-off that removes them.

**It destroys data and cannot be undone.** Dry run by default: it prints what it
would drop, how many rows carry a non-empty value, and changes nothing. Pass
--apply to run the ALTERs, in one transaction.

    python scripts/drop_verdict_quality_columns.py            # look
    python scripts/drop_verdict_quality_columns.py --apply    # do it

The readings are not lost by this: they were derived from `image_scenes`, which
still holds what they were derived from.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.comparison_record import TABLE  # noqa: E402
from app.core.record_db import get_record_db, record_db_enabled  # noqa: E402

COLUMNS = ("quality_left", "quality_right", "quality_note")


def present(db) -> list:
    """Which of the three the table still has."""
    found = db.select(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = ANY(%s)",
        (TABLE, list(COLUMNS)),
    )
    return [row["column_name"] for row in found]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually drop them. Without this the script only reports.",
    )
    args = parser.parse_args()

    if not record_db_enabled():
        print("RECORD_DB_HOST is not set, so there is no table to change.")
        return 1

    db = get_record_db()
    columns = present(db)
    if not columns:
        print(f"{TABLE} has none of {', '.join(COLUMNS)}. Nothing to do.")
        return 0

    rows = int(db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
    print(f"{TABLE}: {rows:,} row(s)")
    for column in columns:
        # Counted before dropping, so the number that is about to be destroyed is
        # on screen next to the decision rather than in a docstring.
        filled = int(
            db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} "
                f"WHERE {column} IS NOT NULL AND {column} <> ''",
                (),
                0,
            )
        )
        print(f"  {column:<14} {filled:,} row(s) carry a value")

    if not args.apply:
        print("\nDry run. Nothing was changed. Pass --apply to drop them.")
        return 0

    with db.transaction() as cursor:
        for column in columns:
            cursor.execute(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {column}")
    print(f"\nDropped {', '.join(columns)} from {TABLE}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Fill the CRM directory with every dealer, employee and project our tables name.

The screens read names, places, states and sites from `crm_dealers`,
`crm_users` and `crm_projects` (see app/core/crm_directory.py), never from the
CRM on a page load. New ids are filled in the background as they appear; this
covers the ones already in the record and stage databases before the directory
existed, so the first screen after the switch shows names and not numbers.

Read-only on the CRM: every lookup there is a primary-key `IN (...)` in batches
of 500. Writes only the three directory tables. Free -- no Gemini.

    python scripts/backfill_crm_directory.py --dry-run     # count the ids, write nothing
    python scripts/backfill_crm_directory.py               # fetch what is missing
    python scripts/backfill_crm_directory.py --refresh     # and re-read everything already held
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings  # noqa: E402
from app.core.crm_directory import BATCH, CrmDirectory, _ids  # noqa: E402
from app.core.record_db import get_record_db  # noqa: E402

# Where ids live in our own tables. A pair whose table or column does not exist
# in this database is skipped, so the list can name everything that might.
DEALER_SOURCES = [
    "image_comparisons.dealer_id", "image_intake.dealer_id", "image_pipeline.dealer_id",
    "auto_watcher_runs.dealer_id", "image_projects.dealer_id", "decoy_uploads.dealer_id",
    "image_reviews.dealer_id", "image_workflow.dealer_id",
]
USER_SOURCES = [
    "image_intake.post_user", "image_pipeline.post_user", "auto_watcher_runs.post_user",
    "decoy_uploads.post_user", "image_reviews.post_user", "image_workflow.post_user",
]
PROJECT_SOURCES = ["image_projects.project_id"]
STAGE_DEALER_SOURCES = ["floor_readings.dealer_id", "project_floors.dealer_id"]
STAGE_PROJECT_SOURCES = ["floor_readings.project_id", "project_floors.project_id"]


def _existing(db, sources):
    rows = db.select(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema()"
    )
    have = {f"{row['table_name']}.{row['column_name']}" for row in rows}
    return [one for one in sources if one in have]


def _distinct(db, sources):
    values = []
    for source in _existing(db, sources):
        table, column = source.split(".")
        found = db.select(
            f"SELECT DISTINCT {column}::text AS v FROM {table} WHERE {column} IS NOT NULL"
        )
        ids = _ids(row["v"] for row in found)
        print(f"  {source:<34} {len(ids):>7}")
        values.extend(ids)
    return _ids(values)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="count the ids and write nothing")
    parser.add_argument("--refresh", action="store_true", help="also re-read every row already held")
    args = parser.parse_args(argv)

    settings = get_settings()
    record = get_record_db()
    print(f"record database {settings.record_db_host}/{settings.record_db_name}")
    print("dealers:")
    dealers = _distinct(record, DEALER_SOURCES)
    print("users:")
    users = _distinct(record, USER_SOURCES)
    print("projects:")
    projects = _distinct(record, PROJECT_SOURCES)

    if settings.stage_db_host:
        from app.core.stage_db import get_stage_db

        stage = get_stage_db()
        print(f"stage database {settings.stage_db_host}/{settings.stage_db_name}")
        print("dealers:")
        dealers = _ids(dealers + _distinct(stage, STAGE_DEALER_SOURCES))
        print("projects:")
        projects = _ids(projects + _distinct(stage, STAGE_PROJECT_SOURCES))

    print(f"distinct: {len(dealers)} dealers, {len(users)} users, {len(projects)} projects")
    if args.dry_run:
        return 0

    directory = CrmDirectory()
    started = time.perf_counter()
    totals = {"crm_dealers": 0, "crm_users": 0, "crm_projects": 0}
    for start in range(0, max(len(dealers), len(users), len(projects)), BATCH):
        written = directory.remember(
            dealers=dealers[start:start + BATCH],
            users=users[start:start + BATCH],
            projects=projects[start:start + BATCH],
        )
        for table, count in written.items():
            totals[table] += count
        print(f"  batch at {start}: {written}")
    print(f"remembered {totals} in {time.perf_counter() - started:.1f}s")

    if args.refresh:
        started = time.perf_counter()
        print(f"refreshed {directory.refresh_all()} in {time.perf_counter() - started:.1f}s")
    print(f"directory now holds {directory.counts()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

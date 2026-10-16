"""Refill the record database from the CRM: the newest N uploads of one account kind.

Adds an intake job for each of them -- the job the feeder adds for a new CRM
visit, in the same shape -- and stops. The step queues in the API process then
do the work under their switches and daily caps: the door, the description, the
verdict and the stage reading, saved exactly as a live upload's are.

  1. walk `dealerhistory` backwards and keep the newest N uploads whose account
     is ACCOUNT_TYPE_ID (10, IHB owners -- the kind every check looks at), never
     past DB_MIN_DATE;
  2. read them forward with `new_since`, the feeder's own read, oldest first;
  3. add one intake job per visit, subject `dh:<dh_id>`.

Nothing is spent here, and nothing is processed until the queue switches are on
(config-manager: queueIntakeEnabled, queueVerdictEnabled, queueStageEnabled).
`GET /api/v1/queues` shows the jobs waiting. How many neighbours each verdict may
embed is the API's AUTO_WATCHER_MAX_EMBEDS, not this script's.

Resumable: a visit whose link the corpus has already logged, or that already has
a pending intake job, is skipped, so a run can simply be repeated.

    python scripts/refill_last_uploads.py --count 500 --dry-run
    python scripts/refill_last_uploads.py --count 500
"""
import argparse
import os
import sys
from typing import Iterable, List, Set

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# How many visits one `new_since` read takes.
PAGE = 500


def newest_of_kind(db, count: int, kind: int) -> List[int]:
    """The dh_ids of the newest `count` uploads on accounts of `kind`, newest first."""
    # Never before DB_MIN_DATE: a large --count must stop at the floor rather
    # than walk back past it.
    floor_clauses, floor_params = db._floor()
    floor = "".join(f" AND {clause}" for clause in floor_clauses)
    found, offset, page = [], 0, 2000
    while len(found) < count:
        rows = db._select(
            f"SELECT `dh_id`, `{db.dealer_column}` FROM `{db.table}` "
            f"WHERE `{db.url_column}` IS NOT NULL AND `{db.url_column}` <> ''{floor} "
            f"ORDER BY `dh_id` DESC LIMIT %s OFFSET %s",
            (*floor_params, page, offset),
        )
        if not rows:
            break
        allowed = db.dealers_of_kind([str(r[1]) for r in rows if r[1]], kind)
        found += [int(r[0]) for r in rows if r[1] and str(r[1]) in allowed]
        offset += page
    return found[:count]


def visits_between(db, low: int, high: int, wanted: Set[int]) -> list:
    """The visits in `wanted`, oldest first, read forward from `low` to `high`."""
    found, position = [], low - 1
    while True:
        rows = db.new_since(position, PAGE)
        if not rows:
            return found
        for row in rows:
            if row.dh_id > high:
                return found
            if row.dh_id in wanted:
                found.append(row)
        position = rows[-1].dh_id


def add_intake_jobs(visits: Iterable, jobs, known: Iterable[str] = ()) -> int:
    """One intake job per visit, in the feeder's shape. Returns how many were added.

    Skipped: a visit with no link, one whose link is in `known` (the corpus has
    logged it), and one that already has a pending intake job.
    """
    from app.core.job_store import visit_subject

    seen = set(known)
    added = 0
    for visit in visits:
        link = (visit.source_url or "").strip()
        if not link or link in seen:
            continue
        subject = visit_subject(visit.dh_id, link)
        if jobs.pending_for("intake", subject) is not None:
            continue
        jobs.add(
            "intake",
            subject=subject,
            dh_id=visit.dh_id,
            source_url=link,
            dealer_id=visit.dealer_id or "",
            post_user=visit.post_user or "",
            meta={"visit_date": visit.visit_date, "latitude": visit.latitude,
                  "longitude": visit.longitude, "location": visit.location,
                  "source": "refill"},
        )
        added += 1
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    from app.config import get_settings
    from app.core.job_store import get_job_store
    from app.core.url_record import get_url_record_store
    from app.core.visit_db import get_visit_db

    kind = int(get_settings().account_type_id or 0)
    db = get_visit_db()
    targets = newest_of_kind(db, args.count, kind)
    if not targets:
        print("nothing found")
        return 0
    low, high = min(targets), max(targets)
    visits = visits_between(db, low, high, set(targets))
    known = get_url_record_store().known([visit.source_url for visit in visits])
    print(f"{len(targets)} uploads of kind {kind}: dh_id {low}..{high}; {len(visits)} read "
          f"back; {len(known)} already in the corpus", flush=True)
    if args.dry_run:
        return 0
    added = add_intake_jobs(visits, get_job_store(), known)
    print(f"added {added} intake job(s). The queues process them when their switches are "
          f"on; GET /api/v1/queues shows them waiting.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

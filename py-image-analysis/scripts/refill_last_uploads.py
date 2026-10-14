"""Refill the record database from the CRM: the newest N uploads of one account kind.

Runs the real auto watcher -- the same code path as the Auto watch screen -- over
a fixed stretch of `dealerhistory`, oldest first, and stops at the end of it:

  1. walk `dealerhistory` backwards and keep the newest N uploads whose account
     is ACCOUNT_TYPE_ID (10, IHB owners -- the kind every check looks at);
  2. start the watcher one below the oldest of them, on the CURRENT code;
  3. stop once the watermark passes the newest of them, or at `--max-usd`.

Each upload is embedded, read under the published stage definitions, judged
against the uploads refilled before it, and saved -- `image_comparisons`,
`auto_watcher_runs`, `image_scenes` and the rest -- exactly as a live upload is.

`AUTO_WATCHER_MAX_EMBEDS=1` so each upload pays to embed ITSELF and nothing
else: the reference leads `missing_links`, so an allowance of one is exactly the
upload. Its neighbours are compared only if they were refilled already. Without
this a cold corpus would buy ten neighbour embeds per upload.

Resumable: run it again and it starts after the newest upload of the stretch
that already has an `auto_watcher_runs` row.

    python scripts/refill_last_uploads.py --count 500 --dry-run
    python scripts/refill_last_uploads.py --count 500 --max-usd 4
"""
import argparse
import asyncio
import os
import sys
import time

# Before the settings are first read.
os.environ["AUTO_WATCHER_MAX_EMBEDS"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings  # noqa: E402
from app.core.auto_watch import get_watcher  # noqa: E402
from app.core.decoy_db import DECOY_DH_ID_BASE  # noqa: E402
from app.core.record_db import get_record_db  # noqa: E402
from app.core.visit_db import get_visit_db  # noqa: E402


def newest_of_kind(count: int, kind: int):
    """The dh_ids of the newest `count` uploads on accounts of `kind`, newest first."""
    db = get_visit_db()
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


def already_run(low: int, high: int):
    rows = get_record_db().select(
        "SELECT MAX(dh_id) m, COUNT(*) n FROM auto_watcher_runs "
        "WHERE dh_id BETWEEN %s AND %s AND dh_id < %s",
        (low, high, DECOY_DH_ID_BASE),
    )
    return (rows[0]["m"], rows[0]["n"]) if rows else (None, 0)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--max-usd", type=float, default=4.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    kind = int(settings.account_type_id or 0)
    print(f"max embeds per upload: {settings.auto_watcher_max_embeds}; judge "
          f"{settings.judge_enabled}; upright {settings.upright_enabled}; kind {kind}", flush=True)
    targets = newest_of_kind(args.count, kind)
    if not targets:
        print("nothing found")
        return
    low, high = min(targets), max(targets)
    done_max, done_n = already_run(low, high)
    start_at = int(done_max) if done_max else low - 1
    print(f"{len(targets)} uploads of kind {kind}: dh_id {low}..{high}; "
          f"{done_n} already run; starting after {start_at}", flush=True)
    if args.dry_run:
        return

    watcher = get_watcher()
    await watcher.start(source="live", start_at=start_at)
    started = time.time()
    last = 0.0
    try:
        while True:
            await asyncio.sleep(5)
            state = watcher.state
            if time.time() - last >= 60:
                last = time.time()
                print(f"[{(time.time()-started)/60:5.1f} min] processed {state.processed} "
                      f"flagged {state.flagged} failed {state.failed} skipped {state.skipped} "
                      f"${state.spent_usd:.4f} at dh_id {state.watermark} "
                      f"({state.doing or 'idle'}) {state.error or ''}", flush=True)
            if not watcher.running:
                print(f"watcher stopped on its own: {state.error or 'no error given'}", flush=True)
                break
            if (state.watermark or 0) >= high:
                print("reached the newest upload of the stretch", flush=True)
                break
            if state.spent_usd >= args.max_usd:
                print(f"stopping: spent ${state.spent_usd:.4f} of the ${args.max_usd} cap", flush=True)
                break
    finally:
        final = await watcher.stop()
        print(f"done: processed {final.get('processed')} flagged {final.get('flagged')} "
              f"failed {final.get('failed')} skipped {final.get('skipped')} "
              f"spent ${float(final.get('spent_usd') or 0):.4f} watermark {final.get('watermark')} "
              f"in {(time.time()-started)/60:.1f} min", flush=True)
        # The watcher queued every dealer and employee it met for the CRM
        # directory, and the API's background loop is what normally fetches
        # them -- which does not run in this process. Fetch them here, so the
        # refilled rows open with names rather than numbers.
        from app.core import crm_directory

        filled = {"crm_dealers": 0, "crm_users": 0, "crm_projects": 0}
        while any(crm_directory.pending().values()):
            written = crm_directory.drain_pending()
            for table, count in written.items():
                filled[table] += count
            if not any(written.values()):
                # Nothing written while ids are still queued: the fetch failed
                # and put them back. The API's loop will retry; this will not.
                print(f"CRM directory fill stopped with {crm_directory.pending()} still queued",
                      flush=True)
                break
        print(f"CRM directory filled: {filled}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

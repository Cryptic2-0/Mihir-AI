"""Fill `image_lookalikes`: every pair of stored photographs 95% or more alike.

Uses the vectors already in `image_vectors` -- no Gemini call, no cost. Each
photograph's nearest neighbours are found in the database through the pgvector
index (app/core/lookalikes.py), so nothing but the pairs crosses the network.

The first run reads the whole corpus; `--new` reads only what was embedded since
the last run finished. A run can be stopped and started again: every write is an
upsert, so the worst a repeat does is refresh pairs it already had.

    python scripts/fill_lookalikes.py --limit 500          # a trial on 500 photos
    python scripts/fill_lookalikes.py                      # the whole corpus
    python scripts/fill_lookalikes.py --new                # what was embedded since
    python scripts/fill_lookalikes.py --min 0.90 --neighbours 30

Applies pending migrations first (the table is migration 0002), exactly as the
API does at start.
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min", type=float, default=0.95, help="similarity bar (default 0.95)")
    parser.add_argument("--neighbours", type=int, default=30,
                        help="nearest photographs read per photograph (default 30)")
    parser.add_argument("--after", default="",
                        help="resume after this photograph id (the last one a stopped run printed)")
    parser.add_argument("--batch", type=int, default=500, help="photographs per query (default 500)")
    parser.add_argument("--limit", type=int, default=None, help="stop after this many photographs")
    parser.add_argument("--new", action="store_true",
                        help="only photographs embedded since the last finished run")
    parser.add_argument("--pause", type=float, default=0.2,
                        help="seconds to rest between batches, for the shared database (default 0.2)")
    args = parser.parse_args(argv)

    from app.config import get_settings
    from app.core import lookalikes, migrations
    from app.core.record_db import get_record_db

    settings = get_settings()
    db = get_record_db()
    applied = migrations.apply(db)
    if applied:
        print(f"applied migrations {', '.join(applied)}")

    since = None
    if args.new:
        run = lookalikes.last_run(db)
        since = run.get("scanned_to") if run else None
        print(f"reading photographs embedded after {since}" if since
              else "no earlier run on record: reading the whole corpus")

    started = time.monotonic()

    def report(result):
        rate = result.photos / max(0.001, time.monotonic() - started)
        print(f"  {result.photos:>7,} photographs  {result.pairs:>8,} pairs found  "
              f"({rate:,.0f}/s)  last {result.last_id}", flush=True)

    result = lookalikes.fill(
        db, namespace=settings.vector_namespace, dimension=settings.embedding_dimension,
        min_similarity=args.min, neighbours=args.neighbours, batch=args.batch,
        since=since, limit=args.limit, pause_s=args.pause, on_batch=report, after=args.after,
    )
    stored = db.scalar(f"SELECT count(*) FROM {lookalikes.TABLE}", (), 0)
    print(f"done: {result.photos:,} photographs read in {result.seconds:,.0f} s, "
          f"{result.pairs:,} pairs found this run, {stored:,} pairs stored in all")
    return 0


if __name__ == "__main__":
    sys.exit(main())

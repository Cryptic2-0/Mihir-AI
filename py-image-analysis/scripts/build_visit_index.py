"""Build the visit location index, and prove it answers as the CRM does.

The location search -- "what was filed within 300 m of this photograph" -- used
to scan the CRM's whole visit table on every upload. `app/core/visit_index.py`
keeps our own indexed copy of the visits that search may return, in
`visit_points`, mirrored into a Redis geo set. This fills it for the first time;
after that the API keeps it current (a sync every 30 s, a rebuild nightly).

Read-only on the CRM: one read to find the range, then primary-key range reads
in chunks. Writes `visit_points`, `visit_index_state` and the Redis geo set.
Free -- no Gemini.

    python scripts/build_visit_index.py --dry-run      # the range and nothing else
    python scripts/build_visit_index.py                # build, then verify 5 places
    python scripts/build_visit_index.py --verify 20    # compare more places
    python scripts/build_visit_index.py --verify-only  # no build; verify what is there
"""
import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings  # noqa: E402
from app.core.geo import bounding_box  # noqa: E402
from app.core.visit_db import get_visit_db  # noqa: E402
from app.core.visit_index import TABLE, VisitIndex  # noqa: E402


def _key(visits):
    return sorted((one.source_url, one.dealer_id or "", round(one.latitude, 6), round(one.longitude, 6))
                  for one in visits if one.has_fix)


def _timed(work):
    started = time.perf_counter()
    result = work()
    return result, (time.perf_counter() - started) * 1000


def verify(index: VisitIndex, places: int, radius_m: float) -> bool:
    """Ask the same question three ways at `places` indexed positions, and
    compare the rows: the CRM's scan, `visit_points`, and the Redis geo set."""
    crm = get_visit_db()
    rows = index.db.select(
        f"SELECT latitude, longitude FROM {TABLE} ORDER BY dh_id DESC LIMIT 5000"
    )
    if not rows:
        print("nothing indexed, so nothing to verify")
        return False
    random.seed(13)
    picked = random.sample(rows, min(places, len(rows)))
    state = index.state()
    mirror = index.mirror_ready()
    print(f"verifying {len(picked)} place(s) at {radius_m:.0f} m; Redis geo set "
          f"{'ready' if mirror else 'NOT ready (Postgres answers alone)'}")
    print(f"{'place':<22}{'rows':>6}{'CRM scan':>11}{'Postgres':>10}{'Redis+PG':>10}  same rows")
    ok = True
    for row in picked:
        lat, lon = float(row["latitude"]), float(row["longitude"])
        box = bounding_box(lat, lon, radius_m)
        scanned, scan_ms = _timed(lambda: crm.visits_in_box(*box))
        tabled, table_ms = _timed(lambda: index._box_rows(*box, 0, ids=None))
        if mirror:
            geo, geo_ms = _timed(lambda: index._box_rows(
                *box, 0, ids=index._geo_ids(state, *box)))
        else:
            geo, geo_ms = tabled, float("nan")
        same = _key(scanned) == _key(tabled) == _key(geo)
        ok = ok and same
        print(f"{lat:9.5f},{lon:10.5f}  {len(scanned):>6}{scan_ms:>9.0f}ms{table_ms:>8.1f}ms"
              f"{geo_ms:>8.1f}ms  {'yes' if same else 'NO  <-- differs'}")
    return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print the range and build nothing")
    parser.add_argument("--verify", type=int, default=5, help="places to compare against the CRM scan")
    parser.add_argument("--verify-only", action="store_true", help="skip the build")
    parser.add_argument("--radius", type=float, default=300.0)
    args = parser.parse_args(argv)

    settings = get_settings()
    index = VisitIndex()
    crm = get_visit_db()
    print(f"CRM {settings.db_host}/{settings.db_name}  ->  record {settings.record_db_host}/"
          f"{settings.record_db_name}  (account kind {index.signature()['account_type_id']}, "
          f"from {index.signature()['min_date'] or 'the beginning'})")

    if not args.verify_only:
        (first, newest), ms = _timed(crm.eligible_bounds)
        if first is None:
            print("no eligible visit in the CRM; nothing to build")
            return 1
        print(f"range: dh_id {first}..{newest}  ({newest - first + 1:,} ids, found in {ms / 1000:.1f}s)")
        if args.dry_run:
            return 0

        started = time.perf_counter()

        def progress(done, upto, copied):
            share = (done - (first - 1)) / max(1, upto - (first - 1))
            print(f"  {share:6.1%}  dh_id {done}  {copied:,} visits  "
                  f"{time.perf_counter() - started:5.0f}s", flush=True)

        state = index.build(progress)
        print(f"built: {state['rows']:,} visits, dh_id {state['low'] + 1}..{state['high']} "
              f"in {time.perf_counter() - started:.0f}s")
        print(f"Redis geo set: {'ready' if index.mirror_ready() else 'not available'}")
    elif not index.usable():
        print("the index has not been built for these settings; run without --verify-only")
        return 1

    if args.verify > 0:
        if not verify(index, args.verify, args.radius):
            print("VERIFY FAILED: the index and the CRM scan disagree")
            return 2
        print("verified: the index returns the same rows as the CRM scan")
    return 0


if __name__ == "__main__":
    sys.exit(main())

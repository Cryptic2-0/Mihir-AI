"""Run the per-floor construction stage detection pipeline from the command line.

Reads uploads from the record database (image_comparisons) that reached a
verdict without a fraud finding ('no_evidence' or 'indeterminate'), looks up
the CRM floor estimate from recomend_project_tbl, resolves the topmost
active floor headline, and writes the result to the separate stage database
(uzi_stage_detection).

Usage:
    python scripts/run_stage_detection.py --help
    python scripts/run_stage_detection.py --limit 100 --dry-run
    python scripts/run_stage_detection.py --dealer 2119875
    python scripts/run_stage_detection.py --since 2026-08-01
"""
import argparse
import json
import sys
from pathlib import Path

# Add project root to sys.path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.floor_stage_record import stage_db_enabled
from app.core.floor_stage_source import run


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run per-floor construction stage detection over passed verdict uploads."
    )
    parser.add_argument(
        "--limit",
        "-n",
        type=int,
        default=200,
        help="Max candidate uploads to process (default: 200)",
    )
    parser.add_argument(
        "--dealer",
        "-d",
        type=str,
        default=None,
        help="Filter by specific dealer_id",
    )
    parser.add_argument(
        "--since",
        "-s",
        type=str,
        default=None,
        help="Only process comparisons on or after this ISO date/timestamp",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute readings without writing to the stage database",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output JSON instead of summary text",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    store = not args.dry_run
    if store and not stage_db_enabled():
        print(
            "Note: STAGE_DB_HOST is not set, so readings will not be persisted "
            "(running in dry-run mode). Set STAGE_DB_HOST to persist.\n",
            file=sys.stderr,
        )
        store = False

    report = run(
        limit=args.limit,
        dealer_id=args.dealer,
        since=args.since,
        store=store,
    )

    if args.json:
        payload = report.to_dict()
        payload["readings"] = report.readings
        print(json.dumps(payload, indent=2, default=str))
        return

    print("==================================================")
    print(" Construction Stage Detection Pipeline Report")
    print("==================================================")
    print(f"Candidates (passed verdict gate) : {report.candidates}")
    print(f"Questionnaires read              : {report.read}")
    print(f"Readings resolved                : {len(report.readings)}")
    print(f"Rows written to stage database   : {report.written} (dry-run: {not store})")

    if report.dropped:
        print("\nDropped breakdown:")
        for reason, count in report.dropped.items():
            print(f"  - {reason:<25}: {count}")

    if report.message:
        print(f"\nMessage: {report.message}")

    if report.readings:
        print(f"\nSample readings ({min(len(report.readings), 5)} of {len(report.readings)}):")
        for i, row in enumerate(report.readings[:5], 1):
            est = f"of {row['floors_estimated']} est" if row.get("floors_estimated") else "no est"
            floor_lbl = f"floor {row['headline_floor']}" if row.get("headline_floor") is not None else "whole building"
            print(
                f"  {i}. [{row['image_id'][:12]}] dealer {row.get('dealer_id', 'N/A')}: "
                f"{floor_lbl} ({est}) -> {row.get('headline_stage', 'none')} "
                f"[{row.get('headline_basis', '')}]"
            )
            if row.get("beyond_estimate"):
                print("     * OBSERVED FLOORS EXCEED ESTIMATE")
            if row.get("note"):
                print(f"     Note: {row['note']}")
    print("==================================================")


if __name__ == "__main__":
    main()

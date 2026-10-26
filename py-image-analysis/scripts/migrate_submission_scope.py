"""Preserve legacy review/readings and add filing scope in the chosen database.

Run with the normal environment configuration, separately for each database:
    python scripts/migrate_submission_scope.py --target record
    python scripts/migrate_submission_scope.py --target stage
No records are deleted; pre-existing rows retain subject=''. Safe to repeat.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("record", "stage"), required=True)
    args = parser.parse_args()
    if args.target == "record":
        from app.core.review_record import ReviewStore
        from app.core.submission_verdict import SubmissionVerdictStore
        from app.core.job_store import JobStore
        db = ReviewStore().db
        SubmissionVerdictStore(db).db
        JobStore(db).db
    else:
        from app.core.floor_stage_record import FloorReadingStore
        db = FloorReadingStore().db
    db.close()
    print(f"{args.target}: filing scope is ready; historic rows preserved")


if __name__ == "__main__":
    main()

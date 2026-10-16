"""Move existing work onto the step queues. Run once, when the step queues are deployed.

The old single watcher drained `image_ingest_queue` and judged each photograph inline.
The step queues keep one job list, `pipeline_jobs`, with a queue per step (intake,
verdict, stage). Work that is in flight on deploy day has to be carried across, and
rows that were labelled by the old flow have to be re-labelled. Three changes:

1. **Waiting `image_ingest_queue` rows become verdict jobs.** A `waiting` row now means
   "described, the door accepted it, and no comparison has run yet", which is exactly a
   verdict job. The subject is the visit (`job_store.visit_subject`): `dh:<meta.dh_id>`,
   else `url:<link>`, else `img:<image_id>`. Rows are added oldest first (`queued_at`,
   NULLs first, the table's own drain order), so the new job ids keep the old line.
   `meta` carries over, with `intake_id` and `released_by` added to it (a challenge
   release must still reach head office); `dealer_id` and `post_user` are read from it.
2. **`described` pipeline rows from the corpus fill become `corpus`.** The marker is
   `image_urls.metadata_json` with `"source": "fill_corpus"` (written by
   `scripts/fill_corpus.py`).
3. **`described` pipeline rows whose latest logged verdict is neither `fraud` nor
   `suspected` become `cleared`.** The verdict log is `image_verdicts`; the latest row
   per photograph wins. A blank verdict (the judge could not answer) counts as no
   verdict, so such a row, like one with no logged verdict at all, stays `described`.

Everything else is left unchanged.

**What happens to the `image_ingest_queue` rows.** The table is left in place (its DDL is
pinned by a test; a later migration drops it). Each waiting row that was moved is marked
`done` with the message "moved to pipeline_jobs". That is what makes a second run change
nothing: without the mark, a verdict job that had since finished would no longer block
the dedupe, and the same photograph would be judged, and paid for, again. Rows in any
other state are not touched.

Run the dry run first; it is the default and changes no rows. It may create a table
that is missing (`CREATE TABLE IF NOT EXISTS`, as every store does when it is opened),
which changes nothing that exists:

    python scripts/migrate_step_queues.py
    python scripts/migrate_step_queues.py --apply

**Run `--apply` with the verdict switch off** (`py-image-analysis.v1.queueVerdictEnabled`).
Adding a verdict job and marking its queue row `done` are two statements. If a verdict
worker finished the new job between them and the run then stopped, a second run would
add the job again and the photograph would be judged, and paid for, twice.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.ingest_queue import (  # noqa: E402
    STATE_DONE as QUEUE_DONE,
    STATE_WAITING as QUEUE_WAITING,
    IngestQueueStore,
)
from app.core.job_store import JobStore, visit_subject  # noqa: E402
from app.core.pipeline_record import (  # noqa: E402
    STATE_CLEARED,
    STATE_CORPUS,
    STATE_DESCRIBED,
    PipelineStore,
)
from app.core.record_db import RecordDatabaseError, get_record_db  # noqa: E402
from app.core.verdict_record import VerdictRecordStore  # noqa: E402

MOVED_MESSAGE = "moved to pipeline_jobs"
CORPUS_SOURCE = "fill_corpus"
FLAGGED = ("fraud", "suspected")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _waiting_rows(db) -> List[Dict[str, Any]]:
    """Waiting queue rows in the table's own drain order."""
    from app.core.ingest_queue import normalise

    rows = db.select(
        "SELECT * FROM image_ingest_queue WHERE state = %s "
        "ORDER BY queued_at IS NULL, queued_at ASC, image_id ASC",
        (QUEUE_WAITING,),
    )
    return [normalise(row) for row in rows]


def _job_for(row: Dict[str, Any]) -> Dict[str, Any]:
    meta = dict(row["meta"])
    if row["intake_id"]:
        meta.setdefault("intake_id", row["intake_id"])
    if row["released_by"]:
        meta.setdefault("released_by", row["released_by"])
    dh_id = meta.get("dh_id")
    try:
        subject = visit_subject(dh_id, row["source_url"], row["image_id"])
    except ValueError:  # a row with no id at all cannot be a job
        return {}
    return {
        "subject": subject,
        "image_id": row["image_id"],
        "dh_id": dh_id,
        "source_url": row["source_url"],
        "dealer_id": meta.get("dealer_id") or "",
        "post_user": meta.get("post_user") or "",
        "meta": meta,
    }


def _corpus_ids(db) -> List[str]:
    """`described` photographs that arrived through the corpus fill."""
    rows = db.select(
        "SELECT p.image_id, u.metadata_json FROM image_pipeline p "
        "JOIN image_urls u ON u.image_id = p.image_id "
        "WHERE p.state = %s AND u.metadata_json LIKE %s",
        (STATE_DESCRIBED, f"%{CORPUS_SOURCE}%"),
    )
    found: List[str] = []
    for row in rows:
        try:
            meta = json.loads(row["metadata_json"] or "")
        except ValueError:
            continue
        if isinstance(meta, dict) and meta.get("source") == CORPUS_SOURCE:
            found.append(row["image_id"])
    return sorted(set(found))


def _cleared_ids(db, skip: List[str]) -> List[str]:
    """`described` photographs whose newest logged verdict is neither fraud nor suspected."""
    VerdictRecordStore(db).db  # makes sure the table exists
    rows = db.select(
        "SELECT p.image_id FROM image_pipeline p JOIN ("
        "  SELECT DISTINCT ON (image_id) image_id, verdict FROM image_verdicts "
        "  ORDER BY image_id, judged_at DESC, verdict_id"
        ") v ON v.image_id = p.image_id "
        "WHERE p.state = %s AND v.verdict <> '' AND NOT (v.verdict = ANY(%s)) "
        "ORDER BY p.image_id",
        (STATE_DESCRIBED, list(FLAGGED)),
    )
    skipped = set(skip)
    return [row["image_id"] for row in rows if row["image_id"] not in skipped]


def migrate(db, apply: bool = False) -> Dict[str, int]:
    """Do (or count) the three changes. Returns how many of each were, or would be, made."""
    jobs = JobStore(db)
    IngestQueueStore(db).db  # makes sure the tables exist
    PipelineStore(db).db

    waiting = _waiting_rows(db)
    corpus = _corpus_ids(db)
    cleared = _cleared_ids(db, corpus)

    added = 0
    seen = set()
    for row in waiting:
        job = _job_for(row)
        if not job:
            continue
        new = job["subject"] not in seen and jobs.pending_for("verdict", job["subject"]) is None
        seen.add(job["subject"])
        if not apply:
            added += int(new)
            continue
        jobs.add("verdict", **job)
        added += int(new)
        db.execute(
            "UPDATE image_ingest_queue SET state = %s, finished_at = %s, message = %s "
            "WHERE image_id = %s AND state = %s",
            (QUEUE_DONE, _now(), MOVED_MESSAGE, row["image_id"], QUEUE_WAITING),
        )

    if apply:
        stamp = _now()
        for ids, state in ((corpus, STATE_CORPUS), (cleared, STATE_CLEARED)):
            for image_id in ids:
                db.execute(
                    "UPDATE image_pipeline SET state = %s, entered_at = %s "
                    "WHERE image_id = %s AND state = %s",
                    (state, stamp, image_id, STATE_DESCRIBED),
                )

    return {"verdict_jobs": added, "corpus": len(corpus), "cleared": len(cleared)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--apply", action="store_true", help="make the changes; without it nothing is written"
    )
    args = parser.parse_args()

    try:
        db = get_record_db()
    except RecordDatabaseError as exc:
        print(f"No record database: {exc}")
        return 2

    counts = migrate(db, apply=args.apply)
    verb = "Moved" if args.apply else "Would move"
    print(f"{verb}:")
    print(f"  waiting image_ingest_queue rows -> verdict jobs   {counts['verdict_jobs']:>8,}")
    print(f"  described -> corpus (fill_corpus)                 {counts['corpus']:>8,}")
    print(f"  described -> cleared (latest verdict not flagged) {counts['cleared']:>8,}")
    if not args.apply:
        print("\nDry run. No rows changed. Add --apply (verdict switch off) to make the changes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

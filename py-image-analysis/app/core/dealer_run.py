"""The console's "Dealer run": every visit of one dealer, through the step queues.

For demos and testing on stage. A person names a dealer; the console shows how
many of its visits since the date floor exist, how many have already run, and
what queuing the rest would cost; one press queues them. The workers then do
exactly what they do for a visit the feeder found -- intake, verdict, stage --
so what the demo shows is the pipeline itself, not a copy of it.

**Which visits:** the visit index (`visit_points`): every visit of the dealer
-- or, with `kind="user"`, every visit one field employee filed, whichever IHB it
was for -- with a photo and a position, filed on or after DB_MIN_DATE. The index already
applies the floor, so nothing older can be queued from here.

**Checked, and not paid for twice.** A visit counts as checked once it has been
through the queues -- a job on record, or a saved verdict -- and a run queues only
the visits never run unless asked to include the checked ones. A visit already
waiting is never queued twice: the job store keeps one pending job per visit.

**The guards are the queues' own.** Each queue's switch and daily cap
(config-manager) apply to these jobs as to any other, so a dealer run can never
spend past what the switches allow. `MAX_VISITS` bounds one press.

**A date window** (`kind="dates"`, key `YYYY-MM-DD..YYYY-MM-DD`) is every IHB
visit filed between the two dates, inclusive -- the manual date-range runs
(`scripts/run_unchecked.py`) from the console. A window can hold thousands of
visits, so each press queues at most `MAX_VISITS` of the ones never run, oldest
first, and the next press carries on.
"""
import re
from collections import Counter
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from app.core.job_store import JobStore, visit_subject
from app.core.record_db import get_record_db

__all__ = ["INTAKE_INR", "PAST_DOOR_INR", "MAX_VISITS", "SOURCE", "overview", "queue"]

INR_PER_USD = 88.0
# Measured on stage, 27 October: describe and door, per photo (the corpus fill
# stored the vector; the 59 answers are bought here).
INTAKE_INR = 0.33
# A photo the door passes: same building and judge (0.33), plus up to five
# questionnaire reads at 0.28 for candidates that have only a vector.
PAST_DOOR_INR = (0.33, 1.73)
# One press, at most. The busiest dealer since 1 April had 67 visits.
MAX_VISITS = 500
# `meta.source` on the jobs, so a run is told apart from the feeder's own.
SOURCE = "dealer-run"

_PIPELINE_WORDS = {
    "held": "sent back at the door",
    "rejected_local": "unreadable",
    "in_review": "in review",
    "cleared": "cleared",
    "closed": "closed",
    "staged": "staged",
}


# Whose visits: the IHB they were filed against, or the employee who filed them.
KINDS = {"dealer": "dealer_id", "user": "post_user"}
# A date window reads its whole range (a month is ~19k IHB visits) so that each
# press can find the next visits never run; it queues `MAX_VISITS` at a time.
WINDOW_READ = 25000
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_COLUMNS = "dh_id, source_url, dealer_id, post_user, visit_date, latitude, longitude, location"


def window(key: str) -> Tuple[str, str]:
    """`YYYY-MM-DD..YYYY-MM-DD` as its two days. ValueError for anything else."""
    first, sep, last = str(key or "").strip().partition("..")
    if not sep or not _DAY.match(first) or not _DAY.match(last):
        raise ValueError("A date window is two days, YYYY-MM-DD..YYYY-MM-DD.")
    if date.fromisoformat(first) > date.fromisoformat(last):
        raise ValueError(f"The window starts on {first}, after it ends on {last}.")
    return first, last


def _visits(db, key: str, kind: str = "dealer") -> List[Dict[str, Any]]:
    if kind == "dates":
        first, last = window(key)
        return db.select(
            f"SELECT {_COLUMNS} FROM visit_points WHERE visit_date >= %s AND visit_date <= %s "
            "AND source_url <> '' ORDER BY dh_id LIMIT %s", (first, last, WINDOW_READ))
    column = KINDS[kind]
    return db.select(
        f"SELECT {_COLUMNS} FROM visit_points WHERE {column} = %s AND source_url <> '' "
        "ORDER BY dh_id LIMIT %s", (str(key).strip(), MAX_VISITS))


def _name(key: str, kind: str = "dealer") -> Optional[str]:
    """The IHB's or the employee's name from the CRM directory, or None. Never fatal."""
    if kind == "dates":
        first, last = window(key)
        return f"Visits {first} to {last}"
    try:
        from app.core.crm_directory import get_crm_directory

        directory = get_crm_directory()
        names = directory.user_names([key]) if kind == "user" else directory.dealer_names([key])
        return names.get(str(key)) or None
    except Exception:  # noqa: BLE001 -- a name is a courtesy, the run does not need it
        return None


def _status(jobs: List[Dict[str, Any]], verdict: Optional[Dict[str, Any]], pipeline: str) -> str:
    if any(job["state"] == "running" for job in jobs):
        return "running"
    if any(job["state"] == "waiting" for job in jobs):
        return "waiting"
    if jobs and max(jobs, key=lambda job: job["job_id"])["state"] == "failed":
        return "failed"
    if pipeline in ("staged", "closed", "in_review"):
        return _PIPELINE_WORDS[pipeline]
    if verdict is not None:
        return verdict.get("fraud") or verdict.get("state") or "judged"
    if pipeline in _PIPELINE_WORDS:
        return _PIPELINE_WORDS[pipeline]
    return "done" if jobs else "not run"


def overview(dealer_id: str, *, kind: str = "dealer", db=None) -> Dict[str, Any]:
    """Where every visit of the dealer (or employee) stands, what is left to run,
    and its cost. `dealer_id` is the employee's id when `kind` is `user`.

    Synchronous: call it off the event loop.
    """
    db = db or get_record_db()
    key = str(dealer_id).strip()
    visits = _visits(db, key, kind)
    rows, jobs = _rows(db, visits)
    counts = Counter(row["status"] for row in rows)
    pending = counts["waiting"] + counts["running"]
    to_queue = counts["not run"]
    steps: Dict[str, Counter] = {}
    for job in jobs:
        steps.setdefault(job["step"], Counter())[job["state"]] += 1
    name = _name(key, kind) if visits else None
    return {
        "kind": kind,
        "dealer_id": key,
        # The subject's name: the IHB's, or the employee's for a `user` run.
        "dealer_name": name,
        "visits": len(rows),
        "first_date": min((v["visit_date"] for v in visits if v["visit_date"]), default=None),
        "last_date": max((v["visit_date"] for v in visits if v["visit_date"]), default=None),
        "checked": len(rows) - pending - to_queue,
        "pending": pending,
        "to_queue": to_queue,
        "outcomes": dict(counts),
        "steps": {step: dict(states) for step, states in steps.items()},
        "spent_inr": round(sum(float(job["cost_usd"] or 0.0) for job in jobs) * INR_PER_USD, 2),
        "estimate": {
            "door_inr": round(to_queue * INTAKE_INR, 2),
            "past_door_inr_each": list(PAST_DOOR_INR),
            "worst_inr": round(to_queue * (INTAKE_INR + PAST_DOOR_INR[1]), 2),
        },
        # Newest first, as the screen lists them; a date window shows its newest
        # MAX_VISITS rather than sending every row of the month to the browser.
        "rows": list(reversed(rows))[:MAX_VISITS],
        "limit": MAX_VISITS,
    }


def _rows(db, visits: List[Dict[str, Any]]):
    """Each visit with where it stands, oldest first, and every job behind them."""
    subjects = [visit_subject(v["dh_id"], v["source_url"]) for v in visits]
    JobStore(db).db  # noqa: B018 -- the table exists before it is read
    jobs = db.select(
        "SELECT job_id, step, subject, image_id, state, cost_usd FROM pipeline_jobs "
        "WHERE subject = ANY(%s)", (subjects,)) if subjects else []
    from app.core.submission_verdict import SubmissionVerdictStore

    SubmissionVerdictStore(db).db  # noqa: B018
    verdicts = {row["subject"]: row for row in db.select(
        "SELECT subject, image_id, state, fraud FROM submission_verdicts WHERE subject = ANY(%s)",
        (subjects,))} if subjects else {}
    by_subject: Dict[str, List[Dict[str, Any]]] = {}
    for job in jobs:
        by_subject.setdefault(job["subject"], []).append(job)
    image_ids = sorted({job["image_id"] for job in jobs if job["image_id"]}
                       | {row["image_id"] for row in verdicts.values() if row["image_id"]})
    pipeline = {row["image_id"]: row["state"] for row in db.select(
        "SELECT image_id, state FROM image_pipeline WHERE image_id = ANY(%s)", (image_ids,))} \
        if image_ids else {}

    rows = []
    for visit, subject in zip(visits, subjects):
        mine = by_subject.get(subject, [])
        verdict = verdicts.get(subject)
        image_id = (verdict or {}).get("image_id") or next(
            (job["image_id"] for job in sorted(mine, key=lambda job: -job["job_id"]) if job["image_id"]), "")
        rows.append({
            "dh_id": visit["dh_id"],
            "subject": subject,
            "visit_date": visit["visit_date"],
            "source_url": visit["source_url"],
            "image_id": image_id,
            "status": _status(mine, verdict, pipeline.get(image_id, "")),
            "flag": (verdict or {}).get("fraud") or "",
        })
    return rows, jobs


def queue(dealer_id: str, *, kind: str = "dealer", include_checked: bool = False,
          db=None) -> Dict[str, Any]:
    """Queue the dealer's (or employee's) visits that have not run (or every visit
    not already waiting, with `include_checked`), oldest first, exactly as the
    feeder does."""
    db = db or get_record_db()
    key = str(dealer_id).strip()
    visits = _visits(db, key, kind)  # oldest first
    rows, _ = _rows(db, visits)
    # Never one already in the line: the job store would hand the pending job back.
    targets = {row["subject"] for row in rows
               if row["status"] == "not run"
               or (include_checked and row["status"] not in ("waiting", "running"))}
    jobs = JobStore(db)
    added: List[int] = []
    for visit in visits:
        if len(added) >= MAX_VISITS:  # one press; a date window carries on next time
            break
        subject = visit_subject(visit["dh_id"], visit["source_url"])
        if subject not in targets:
            continue
        job = jobs.add(
            "intake",
            subject=subject,
            dh_id=visit["dh_id"],
            source_url=visit["source_url"],
            dealer_id=visit["dealer_id"] or "",
            post_user=visit["post_user"] or "",
            meta={"visit_date": visit["visit_date"], "latitude": visit["latitude"],
                  "longitude": visit["longitude"], "location": visit["location"],
                  "source": SOURCE},
        )
        added.append(int(job["job_id"]))
    return {"dealer_id": key, "queued": len(added), "job_ids": added,
            "overview": overview(key, kind=kind, db=db)}

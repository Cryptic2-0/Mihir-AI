"""A capped run of real checks over the IHB visit photos nobody has checked yet.

Every IHB visit photo filed on or after --since that has never been through intake
or verdict, oldest first, queued as intake jobs in batches until a rupee budget is
reached:

    python scripts/run_unchecked.py --since 2026-10-01 --run oct-2026-haiku \
        --budget-inr 3000 --batch 200 --dry-run
    python scripts/run_unchecked.py --since 2026-10-01 --run oct-2026-haiku \
        --budget-inr 3000 --batch 200

**Nothing is spent here.** The stage server's queues spend the money, under their
own switches and daily caps; this script only adds intake jobs and withdraws
waiting ones. It never touches the feeder switch, the queue switches or the caps.

**Which visits.** Read forward from the first `dealerhistory` row whose visit date
is on or after --since (`new_since`, the feeder's own read), oldest first. A visit
is queued when it:
  * is on an account of the configured kind (`ACCOUNT_TYPE_ID`, 10 = IHB OWNER),
  * is not an office visit (when `PIPELINE_SKIP_OFFICE_VISITS` is on),
  * has a link, and its visit date is on or after --since,
  * is unchecked: its link has no `image_intake` row, and its image has no
    `image_pipeline` state past `corpus` -- the vector-only backfill -- or has no
    image at all (`is_unchecked`). Photos already through intake or verdict are
    skipped, the 2026-10-26 and 10-27 runs included,
  * has no pending intake job, and its link is not already queued by this run.
All of it is looked up in bulk, one batch of links per query: the CRM is never
asked about a link (`selfieimage_s3` carries no index, a lookup is a ~4 s scan).

**Tagged.** Each job is the feeder's own (`queue_visit`) plus `meta.run=<--run>`
and `meta.source="run"`. An intake job hands its meta on to its verdict and stage
jobs, so the tag follows a photo to the end and the run's spend is the sum of
`cost_usd` over every job carrying it. Nothing else's spend is counted.

**The fence.** Every --poll-s (60) seconds the loop reads the run's spend:
  * `top_up` -- the run has half a batch or less waiting: add what brings it back
    to --batch, so no more is ever waiting than the budget can pay for;
  * `wait`   -- enough is waiting already;
  * `stop`   -- the spend is within Rs 50 of the budget: delete only this run's
    WAITING INTAKE jobs and exit. A photo already past intake finishes its
    verdict, so none is left half-checked; the overshoot is those verdicts.
It also exits, with the final spend, once the visits are used up and none of the
run's jobs is waiting or running. Run again with the same --run to resume: what
was checked or queued is skipped, and the spend still counts from the tag.

`--dry-run` walks the same range and counts. It adds and deletes nothing.
"""
import argparse
import os
import sys
import time
from datetime import date, datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.feeder import queue_visit  # noqa: E402
from app.core.job_store import TABLE as JOBS_TABLE  # noqa: E402
from app.core.job_store import visit_subject  # noqa: E402
from app.core.pipeline_record import STATE_CORPUS  # noqa: E402
from app.core.queue_worker import INR_PER_USD  # noqa: E402
from app.core.url_record import UrlRecordStore  # noqa: E402

# The spend at which the run stops: the budget less this. The verdicts of the photos
# already past intake still have to be paid for, so the fence is not at the budget.
FENCE_MARGIN_INR = 50.0
# How many `new_since` rows one CRM read takes.
PAGE = 500
POLL_S = 60.0
# A read that fails this many times in a row ends the script. Fewer is one bad
# minute -- the fence has to keep being read through it.
MAX_CONSECUTIVE_ERRORS = 5
# The `source` the jobs carry in their meta, beside `run`.
SOURCE = "run"

__all__ = ["fence_action", "first_dh_id_since", "is_unchecked", "run_loop",
           "run_spend_inr", "run_waiting_intake", "withdraw_waiting_intake"]


# --- the two rules the run turns on -----------------------------------------


def is_unchecked(link: str, intake_links: Set[str],
                 pipeline_state: Dict[str, Optional[str]]) -> bool:
    """Whether this photograph has never been through intake or verdict.

    `intake_links` are the links with an `image_intake` row; `pipeline_state` maps
    a link to the `image_pipeline.state` of its image (None, or absent, when the
    link has no image). Unchecked is: no intake row, and the image is in state
    `corpus` (the vector-only backfill) or does not exist. Any other state --
    `staged`, `held`, `in_review`, `closed`, `cleared`, `rejected_local` and the
    rest -- means the pipeline has dealt with it.
    """
    link = (link or "").strip()
    if not link or link in intake_links:
        return False
    state = pipeline_state.get(link)
    return state is None or state == "" or state == STATE_CORPUS


def fence_action(spent_inr: float, budget_inr: float, waiting: int, batch: int) -> str:
    """What the loop does next: `stop`, `top_up` or `wait`.

    `stop` once the run's spend is within FENCE_MARGIN_INR of the budget, whatever
    is waiting. Otherwise `top_up` when the run has half a batch or less waiting
    (the queues drain a batch in minutes, so waiting for empty would idle them
    for up to a poll), and `wait` while more is.
    """
    if spent_inr >= budget_inr - FENCE_MARGIN_INR:
        return "stop"
    if waiting * 2 <= batch:
        return "top_up"
    return "wait"


# --- the run's own jobs ------------------------------------------------------
#
# `pipeline_jobs.meta` is TEXT holding JSON (the job store writes nothing else), so
# the tag is read as `meta::jsonb ->> 'run'`.

_RUN = "meta::jsonb ->> 'run' = %s"


def run_spend_inr(db, run_id: str) -> float:
    """What the run has spent, in rupees: `cost_usd` over every job tagged with it."""
    usd = db.scalar(
        f"SELECT COALESCE(SUM(cost_usd), 0) FROM {JOBS_TABLE} WHERE {_RUN}", (run_id,), 0.0)
    return float(usd or 0.0) * INR_PER_USD


def run_waiting_intake(db, run_id: str) -> int:
    """How many of the run's intake jobs are waiting."""
    return int(db.scalar(
        f"SELECT COUNT(*) FROM {JOBS_TABLE} WHERE step = 'intake' AND state = 'waiting' "
        f"AND {_RUN}", (run_id,), 0))


def run_open_jobs(db, run_id: str) -> int:
    """How many of the run's jobs, of any step, are waiting or running."""
    return int(db.scalar(
        f"SELECT COUNT(*) FROM {JOBS_TABLE} WHERE state IN ('waiting', 'running') "
        f"AND {_RUN}", (run_id,), 0))


def withdraw_waiting_intake(db, run_id: str) -> int:
    """Delete this run's WAITING INTAKE jobs, and nothing else. Returns how many went.

    Not `JobStore.drop_waiting`, which drops every step of a subject: a photo past
    intake has a waiting verdict job that has to run. A running job is left to
    finish, and so is every job of another run or of the feeder.
    """
    return int(db.execute(
        f"DELETE FROM {JOBS_TABLE} WHERE step = 'intake' AND state = 'waiting' AND {_RUN}",
        (run_id,)))


def pending_subjects(db, subjects: Iterable[str]) -> Set[str]:
    """Which of these visits have a pending (waiting or running) intake job: the
    `pending_for` question for a whole batch in one query."""
    wanted = sorted({s for s in subjects if s})
    if not wanted:
        return set()
    rows = db.select(
        f"SELECT subject FROM {JOBS_TABLE} WHERE step = 'intake' "
        "AND state IN ('waiting', 'running') AND subject = ANY(%s)", (wanted,))
    return {row["subject"] for row in rows}


# --- what has been checked ---------------------------------------------------


def checked_lookups(db, links: Iterable[str]) -> Tuple[Set[str], Dict[str, Optional[str]]]:
    """For a batch of links: those with an `image_intake` row, and each link's
    `image_pipeline` state (None when it has no image). Our own record database,
    a handful of queries for the whole batch.

    A link is also counted as through intake when its image is: the intake row of
    an image is reached through the indexed `image_id` as well as by the link, in
    case the two spell the link differently.
    """
    wanted = sorted({(link or "").strip() for link in links} - {""})
    if not wanted:
        return set(), {}
    intake_links = {
        (row["source_url"] or "").strip() for row in db.select(
            "SELECT source_url FROM image_intake WHERE source_url = ANY(%s)", (wanted,))}
    image_of = UrlRecordStore(db).image_ids_for_urls(wanted)
    state_of: Dict[str, str] = {}
    if image_of:
        image_ids = sorted(set(image_of.values()))
        for row in db.select(
                "SELECT image_id, state FROM image_pipeline WHERE image_id = ANY(%s)",
                (image_ids,)):
            state_of[row["image_id"]] = row["state"]
        with_intake = {row["image_id"] for row in db.select(
            "SELECT DISTINCT image_id FROM image_intake WHERE image_id = ANY(%s)", (image_ids,))}
        intake_links |= {link for link, image_id in image_of.items() if image_id in with_intake}
    pipeline_state = {link: state_of.get(image_of.get(link, "")) for link in wanted}
    return intake_links & set(wanted), pipeline_state


# --- the walk ----------------------------------------------------------------


def first_dh_id_since(crm, since) -> Optional[int]:
    """The first `dh_id` whose visit date is on or after `since`, or None.

    One `MIN` over `dealerhistory`'s visit date. That column is not indexed, so it
    is a single full scan (about four seconds), paid once per run. The visit date
    and not `entry_timestamp`: the stage CRM rewrote `entry_timestamp` to one
    afternoon on rows filed back to 2023, so it no longer says when a visit was.
    """
    day = since if isinstance(since, date) and not isinstance(since, datetime) \
        else date.fromisoformat(str(since)[:10])
    rows = crm._select(
        f"SELECT MIN(`dh_id`) FROM `{crm.table}` WHERE `{crm.date_column}` >= %s", (day,))
    return int(rows[0][0]) if rows and rows[0][0] is not None else None


class Walker:
    """Reads the CRM forward a page at a time and keeps the visits worth a job.

    `read_page` returns the visits of one page that passed every test, and counts
    the rest in `stats`. `exhausted` is set once the read reaches the head of the
    table (a page shorter than asked for).
    """

    def __init__(self, crm, db, *, since: str, kind: int, skip_office: bool,
                 position: int, page: int = PAGE):
        self.crm, self.db = crm, db
        self.since = str(since)[:10]
        self.kind, self.skip_office, self.position, self.page = kind, skip_office, position, page
        self.exhausted = False
        self.seen_links: Set[str] = set()
        self.stats = {"pages": 0, "inspected": 0, "no_link": 0, "before_since": 0,
                      "other_kind": 0, "office": 0, "checked": 0, "pending": 0,
                      "duplicate": 0, "unchecked": 0}

    @staticmethod
    def _drop(rows: List[Any], label: str, test: Callable[[Any], bool],
              counts: Dict[str, int]) -> List[Any]:
        """The rows `test` keeps; the rest are counted under `label`."""
        kept = [row for row in rows if test(row)]
        counts[label] = counts.get(label, 0) + len(rows) - len(kept)
        return kept

    def read_page(self) -> List[Any]:
        """One page, filtered. The place, the counts and the links seen move only
        when the whole page went through, so a read that fails halfway is read
        again from the same place rather than dropping its visits."""
        rows = self.crm.new_since(self.position, self.page)
        counts: Dict[str, int] = {"pages": 1, "inspected": len(rows)}
        end = max((r.dh_id for r in rows if r.dh_id is not None), default=self.position)
        short = len(rows) < self.page

        rows = self._drop(rows, "no_link",
                          lambda r: r.dh_id is not None and bool((r.source_url or "").strip()),
                          counts)
        rows = self._drop(rows, "before_since",
                          lambda r: (r.visit_date or "")[:10] >= self.since, counts)
        if rows:
            allowed = self.crm.dealers_of_kind(
                [r.dealer_id for r in rows if r.dealer_id], self.kind)
            rows = self._drop(rows, "other_kind",
                              lambda r: bool(r.dealer_id) and r.dealer_id in allowed, counts)
        if rows and self.skip_office:
            office = self.crm.office_visits(rows)
            rows = self._drop(rows, "office", lambda r: r.dh_id not in office, counts)
        fresh: List[Any] = []
        if rows:
            intake_links, state = checked_lookups(self.db, [r.source_url for r in rows])
            rows = self._drop(rows, "checked",
                              lambda r: is_unchecked(r.source_url, intake_links, state), counts)
            pending = pending_subjects(
                self.db, [visit_subject(r.dh_id, r.source_url) for r in rows])
            rows = self._drop(rows, "pending",
                              lambda r: visit_subject(r.dh_id, r.source_url) not in pending,
                              counts)
            # The same file on two visits is one photograph to check: the first, the
            # oldest, goes in; once it has an intake row the other is checked by link.
            seen = set(self.seen_links)
            for r in rows:
                link = r.source_url.strip()
                if link in seen:
                    counts["duplicate"] = counts.get("duplicate", 0) + 1
                    continue
                seen.add(link)
                fresh.append(r)
            self.seen_links = seen
        counts["unchecked"] = len(fresh)
        for key, value in counts.items():
            self.stats[key] += value
        self.position = end
        self.exhausted = self.exhausted or short
        return fresh


class _Tagged:
    """A job store that stamps the run on every job added through it, so the
    feeder's own `queue_visit` writes the job and the run only adds its tag."""

    def __init__(self, jobs, run_id: str):
        self.jobs, self.run_id = jobs, run_id

    def add(self, step: str, **fields):
        fields["meta"] = {**(fields.get("meta") or {}), "run": self.run_id}
        return self.jobs.add(step, **fields)


# --- the loop ----------------------------------------------------------------


def _inr(value: float) -> str:
    return f"Rs {value:,.2f}"


def run_loop(crm, db, jobs, *, run_id: str, since: str, kind: int, skip_office: bool,
             budget_inr: float, batch: int, position: int, dry_run: bool = False,
             poll_s: float = POLL_S, page: int = PAGE,
             sleep: Callable[[float], None] = time.sleep,
             say: Callable[[str], None] = lambda text: print(text, flush=True)) -> Dict[str, Any]:
    """Walk, top up, watch the fence. Returns what happened.

    `reason` is `dry_run` (counted, nothing written), `stop` (the fence) or `done`
    (the visits are used up and none of the run's jobs is open).
    """
    walker = Walker(crm, db, since=since, kind=kind, skip_office=skip_office,
                    position=position, page=page)
    if dry_run:
        while not walker.exhausted:
            walker.read_page()
            say(f"read to dh_id {walker.position}: {walker.stats['inspected']} visits, "
                f"{walker.stats['unchecked']} unchecked so far")
        return {"reason": "dry_run", "queued": 0, "withdrawn": 0, **walker.stats}

    tagged = _Tagged(jobs, run_id)
    carry: List[Any] = []
    queued = errors = 0
    while True:
        try:
            spent = run_spend_inr(db, run_id)
            waiting = run_waiting_intake(db, run_id)
            action = fence_action(spent, budget_inr, waiting, batch)
            if action == "stop":
                withdrawn = withdraw_waiting_intake(db, run_id)
                spent = run_spend_inr(db, run_id)
                still = run_open_jobs(db, run_id)
                say(f"stopped at the fence: withdrew {withdrawn} waiting intake job(s); "
                    f"{still} of the run's jobs are still running or waiting past intake. "
                    f"Spent {_inr(spent)} of {_inr(budget_inr)} ({queued} queued this "
                    f"session).")
                return {"reason": "stop", "queued": queued, "withdrawn": withdrawn,
                        "spent_inr": spent, "open_jobs": still, **walker.stats}
            added = 0
            if action == "top_up":
                want = max(0, batch - waiting)
                while len(carry) < want and not walker.exhausted:
                    carry += walker.read_page()
                # One at a time off the front, so a job that fails to add leaves
                # the rest where they are for the next minute.
                while carry and added < want:
                    queue_visit(tagged, SOURCE, carry[0])
                    carry.pop(0)
                    added += 1
                    queued += 1
            say(f"{datetime.now():%H:%M:%S} spent {_inr(spent)} of {_inr(budget_inr)}; "
                f"{waiting} waiting; {action}: +{added}; at dh_id {walker.position}; "
                f"{walker.stats['unchecked']} unchecked found")
            if walker.exhausted and not carry and not added and run_open_jobs(db, run_id) == 0:
                spent = run_spend_inr(db, run_id)
                say(f"done: no unchecked visits left and none of the run's jobs is open. "
                    f"Spent {_inr(spent)} of {_inr(budget_inr)}; {queued} queued this session.")
                return {"reason": "done", "queued": queued, "withdrawn": 0,
                        "spent_inr": spent, **walker.stats}
            errors = 0
        except Exception as exc:  # noqa: BLE001 -- a bad minute must not end the fence
            errors += 1
            say(f"{type(exc).__name__}: {exc} ({errors}/{MAX_CONSECUTIVE_ERRORS}); "
                f"trying again in {poll_s:g} s")
            if errors >= MAX_CONSECUTIVE_ERRORS:
                raise
        sleep(poll_s)


# --- the command line --------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--since", required=True, help="first visit date, YYYY-MM-DD")
    parser.add_argument("--run", required=True, help="the run's id, stamped on its jobs")
    parser.add_argument("--budget-inr", type=float, default=3000.0)
    parser.add_argument("--batch", type=int, default=200)
    parser.add_argument("--poll-s", type=float, default=POLL_S, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="count, change nothing")
    args = parser.parse_args(argv)
    try:
        since = date.fromisoformat(args.since)
    except ValueError:
        parser.error("--since must be a date as YYYY-MM-DD")
    if not args.run.strip():
        parser.error("--run must not be blank")
    if args.batch < 1:
        parser.error("--batch must be at least 1")
    if args.budget_inr <= FENCE_MARGIN_INR:
        parser.error(f"--budget-inr must be more than {FENCE_MARGIN_INR:g}")

    from app.config import get_settings
    from app.core.feeder import account_kind
    from app.core.job_store import get_job_store
    from app.core.visit_db import get_visit_db

    settings = get_settings()
    kind = account_kind(settings)
    if kind <= 0:
        print("ACCOUNT_TYPE_ID is not set, so there is no IHB filter: refusing to run.")
        return 2
    crm, jobs = get_visit_db(), get_job_store()
    start = first_dh_id_since(crm, since)
    if start is None:
        print(f"no visit is dated on or after {since}")
        return 0
    print(f"run {args.run}: visits from {since} (first dh_id {start}), account kind {kind}, "
          f"budget {_inr(args.budget_inr)}, batch {args.batch}"
          f"{', DRY RUN' if args.dry_run else ''}", flush=True)
    try:
        summary = run_loop(
            crm, jobs.db, jobs, run_id=args.run, since=str(since), kind=kind,
            skip_office=bool(settings.pipeline_skip_office_visits),
            budget_inr=args.budget_inr, batch=args.batch, position=start - 1,
            dry_run=args.dry_run, poll_s=args.poll_s)
    except KeyboardInterrupt:
        print("interrupted. Jobs already queued stay queued; run again with the same "
              "--run to carry on.")
        return 130
    s = summary
    if args.dry_run:
        print(f"dry run: {s['inspected']} visits read in {s['pages']} page(s) from dh_id "
              f"{start}. Left out: {s['no_link']} without a link, {s['before_since']} dated "
              f"before {since}, {s['other_kind']} not on a kind-{kind} account, {s['office']} "
              f"office visits, {s['checked']} already checked, {s['pending']} with a pending "
              f"intake job, {s['duplicate']} repeating a link. {s['unchecked']} unchecked IHB "
              f"visits would be queued.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

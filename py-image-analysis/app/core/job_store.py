"""The work list: one row per photograph per pipeline step, in arrival order.

`pipeline_jobs` holds the jobs of three queues -- `intake`, `verdict` and `stage`.
A worker claims the oldest *ready* job of its step: state `waiting` and
`not_before` empty or past. Arrival order is `job_id` (BIGSERIAL), and a retried
job keeps its id, so a job that failed and waits for its retry is skipped while it
waits and goes ahead of everything newer once it is ready. A job whose IHB
(`dealer_id`) or field employee (`post_user`) already has a job running in that
step is passed over until it ends, so no two lanes check one account's or one
employee's photos at once (`claim`).

**`subject` is the visit, not the photograph**: `dh:<dh_id>`, or `url:<source_url>`
when there is no `dh_id` (see `visit_subject`). One pending job (`waiting` or
`running`) per (`step`, `subject`) -- a partial unique index makes adding the same
visit to a pending step a no-op. Two visits carrying the same file are both queued.

Retries: two retries, after 1 and 5 minutes (`RETRY_WAITS_S`); the third counted
failure is final and marks the job `failed` (`MAX_ATTEMPTS`). A rate limit counts
no attempt. A job `running` for 900 s is taken back by `release_stale` and counts one.

Timestamps are local strings at one-second resolution, as in `ingest_queue`. The
clock is injectable (`JobStore(clock=...)`) so a test can move time without
sleeping. Money spent (`cost_usd`) is added up on every attempt, successful or not,
so a daily cap sees it.

A run writes about its job under the `started_at` of the claim that took it
(`finish`, `fail`, `remember`, `release`): a job swept as stale and claimed again
by another process belongs to that process, and the old run's write finds no row.
Its cost is added all the same, unfenced, because the money was spent.
"""
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from app.core.record_db import RecordDatabaseError, get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "JOB_COLUMNS",
    "JobStore",
    "MAX_ATTEMPTS",
    "RETRY_WAITS_S",
    "STATES",
    "STATE_DONE",
    "STATE_FAILED",
    "STATE_RUNNING",
    "STATE_WAITING",
    "STEPS",
    "TABLE",
    "get_job_store",
    "normalise",
    "reset_job_store",
    "visit_subject",
]

TABLE = "pipeline_jobs"

STEPS = ("intake", "verdict", "stage")

STATE_WAITING = "waiting"
STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATES = (STATE_WAITING, STATE_RUNNING, STATE_DONE, STATE_FAILED)

MAX_ATTEMPTS = 3
# Two retries; the third failure is final, so a third wait would never be used.
RETRY_WAITS_S = (60, 300)

MAX_URL_LENGTH = 2048
MAX_ERROR_LENGTH = 1000

# PostgreSQL's SQLSTATE for a unique index refusing a row.
UNIQUE_VIOLATION = "23505"

JOB_COLUMNS = [
    "step",
    "subject",
    "image_id",
    "dh_id",
    "source_url",
    "dealer_id",
    "post_user",
    "meta",
    "state",
    "attempts",
    "not_before",
    "queued_at",
    "started_at",
    "finished_at",
    "last_error",
    "cost_usd",
    # What the step answered when the job finished: the photo's pipeline state
    # (`held`, `queued_fraud`, `cleared`, `in_review`, `staged`...). '' until then.
    "outcome",
]


_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(JOB_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(JOB_COLUMNS))}) "
    f"ON CONFLICT (step, subject) WHERE state IN ('waiting','running') DO NOTHING "
    "RETURNING *"
)

# Claims of one step take turns, across lanes and processes alike (a deploy
# overlaps two), so two lanes cannot both read "nothing running" for one IHB.
# Released when the claim's transaction ends.
_CLAIM_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('claim:' || %s))"

# No job of the step is running for the same IHB or the same field employee as
# job `j`: two photos of one account, or by one employee, checked at once would
# each miss the other as a candidate, which is the reuse this service is here to
# catch. A blank `dealer_id` or `post_user` is no one in particular.
# The hold reads `running` rows only, so it lasts as long as the row says running:
# a job the stale sweep took back after 900 s no longer holds its IHB or employee,
# even if the run that hung is still at work; and a row whose process died without
# handing it back holds them until that sweep, up to 15 minutes.
# One text for both claims, the next job in turn and the one asked for out of turn.
_HOLD_SQL = (
    f"NOT EXISTS (SELECT 1 FROM {TABLE} r WHERE r.step = j.step "
    f"AND r.state = '{STATE_RUNNING}' "
    "AND ((j.dealer_id <> '' AND r.dealer_id = j.dealer_id) "
    "OR (j.post_user <> '' AND r.post_user = j.post_user)))"
)

# The oldest ready job that nothing holds.
_CLAIM_SQL = (
    f"UPDATE {TABLE} SET state = '{STATE_RUNNING}', started_at = %s "
    f"WHERE job_id = (SELECT j.job_id FROM {TABLE} j "
    f"WHERE j.step = %s AND j.state = '{STATE_WAITING}' "
    "AND (j.not_before IS NULL OR j.not_before <= %s) "
    f"AND {_HOLD_SQL} "
    "ORDER BY j.job_id LIMIT 1 FOR UPDATE SKIP LOCKED) "
    "RETURNING *"
)

# One named job, when it is still waiting and nothing holds it. `not_before` is
# not asked: the app's call is a request to check this visit now.
_CLAIM_ONE_SQL = (
    f"UPDATE {TABLE} AS j SET state = '{STATE_RUNNING}', started_at = %s "
    f"WHERE j.job_id = %s AND j.state = '{STATE_WAITING}' "
    f"AND {_HOLD_SQL} RETURNING *"
)

_STATE_OF_SQL = f"SELECT step, state FROM {TABLE} WHERE job_id = %s"


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _now() -> str:
    """This machine's clock as a local string. Never UTC: see `ingest_queue._now`."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _claim_fence(started_at: Any) -> Tuple[str, Tuple[Any, ...]]:
    """The SQL and parameter that tie an update to the claim that took the job.

    A job the stale sweep released and another process claimed again has a fresh
    `started_at`, so a run holding the old one finds no row to write. Nothing is
    added when no claim is named, and the update is then fenced on state alone.
    """
    claimed_at = _as_timestamp(started_at)
    if claimed_at is None:
        return "", ()
    return " AND started_at = %s::timestamp", (claimed_at,)


def _shift(stamp: str, seconds: float) -> str:
    """A timestamp string moved by some seconds."""
    moved = datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S") + timedelta(seconds=seconds)
    return moved.strftime("%Y-%m-%d %H:%M:%S")


def visit_subject(dh_id: Optional[int], source_url: str, image_id: str = "") -> str:
    """The identity of a visit: `dh:<dh_id>`, else `url:<link>`, else `img:<image_id>`.

    An empty link must not collapse every link-less photo into one subject (the queue
    keeps one pending job per step and subject), hence the image id as a last resort.
    Raises ValueError when there is none of the three.
    """
    number = _as_int(dh_id)
    if number is not None:
        return f"dh:{number}"
    link = _text(source_url, MAX_URL_LENGTH)
    if link:
        return f"url:{link}"
    key = _text(image_id)
    if key:
        return f"img:{key}"
    raise ValueError("a visit needs a dh_id, a link or an image id")


def _meta_to_json(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except (json.JSONDecodeError, TypeError):
            return "{}"
    if not isinstance(value, dict):
        return "{}"
    try:
        return json.dumps(value, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        logger.warning("Could not store the job metadata as JSON")
        return "{}"


def _meta_from_json(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    text = _text(value)
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        logger.warning("Unreadable %s.meta, treating it as empty", TABLE)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored row as a dict a worker or a screen can use."""
    state = _text(row.get("state")).lower()
    return {
        "job_id": _as_int(row.get("job_id")),
        "step": _text(row.get("step")),
        "subject": _text(row.get("subject")),
        "image_id": _text(row.get("image_id")),
        "dh_id": _as_int(row.get("dh_id")),
        "source_url": _text(row.get("source_url"), MAX_URL_LENGTH),
        "dealer_id": _text(row.get("dealer_id")),
        "post_user": _text(row.get("post_user")),
        "meta": _meta_from_json(row.get("meta")),
        "state": state if state in STATES else STATE_WAITING,
        "attempts": max(0, _as_int(row.get("attempts")) or 0),
        "not_before": _as_timestamp(row.get("not_before")),
        "queued_at": _as_timestamp(row.get("queued_at")),
        "started_at": _as_timestamp(row.get("started_at")),
        "finished_at": _as_timestamp(row.get("finished_at")),
        "last_error": _text(row.get("last_error"), MAX_ERROR_LENGTH),
        "cost_usd": _as_float(row.get("cost_usd")),
        "outcome": _text(row.get("outcome")),
    }


class JobStore:
    """The `pipeline_jobs` table. See the module docstring for the rules."""

    def __init__(self, db=None, clock: Optional[Callable[[], str]] = None):
        self._db = db
        self._clock = clock or _now

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        return self._db

    def _now(self) -> str:
        return self._clock()

    # --- writing ------------------------------------------------------------

    def add(
        self,
        step: str,
        *,
        subject: str,
        image_id: str = "",
        dh_id: Optional[int] = None,
        source_url: str = "",
        dealer_id: str = "",
        post_user: str = "",
        meta: Any = None,
    ) -> Dict[str, Any]:
        """Queue a job, or return the pending one unchanged."""
        if step not in STEPS:
            raise ValueError(f"Unknown step {step!r}")
        key = _text(subject)
        if not key:
            raise ValueError("A job needs a subject")
        values = {
            "step": step,
            "subject": key,
            "image_id": _text(image_id, 128),
            "dh_id": _as_int(dh_id),
            "source_url": _text(source_url, MAX_URL_LENGTH),
            "dealer_id": _text(dealer_id),
            "post_user": _text(post_user),
            "meta": _meta_to_json(meta),
            "state": STATE_WAITING,
            "attempts": 0,
            "not_before": None,
            "queued_at": self._now(),
            "started_at": None,
            "finished_at": None,
            "last_error": "",
            "cost_usd": 0.0,
            "outcome": "",
        }
        written = self.db.select(_INSERT_SQL, [values[c] for c in JOB_COLUMNS])
        if written:
            return normalise(written[0])
        existing = self.pending_for(step, key)
        if existing is None:
            # The pending job finished between the two statements: add again.
            written = self.db.select(_INSERT_SQL, [values[c] for c in JOB_COLUMNS])
            if written:
                return normalise(written[0])
            raise RecordDatabaseError(f"Could not queue {step} job for {key}")
        return existing

    def claim(self, step: str) -> Optional[Dict[str, Any]]:
        """The oldest ready job of a step whose IHB and employee have none running,
        atomically marked `running`.

        One transaction: the step's lock, then the claim. The claim's statement
        starts after the lock is held, so it sees every claim committed before it,
        and its own commit is what lets the next claimer in.
        """
        now = self._now()
        with self.db.transaction() as cursor:
            cursor.execute(_CLAIM_LOCK_SQL, (step,))
            cursor.execute(_CLAIM_SQL, (now, step, now))
            claimed = cursor.fetchall()
        return normalise(claimed[0]) if claimed else None

    def claim_job(self, job_id: int) -> Tuple[str, Optional[Dict[str, Any]]]:
        """This job, atomically marked `running` if it is still waiting and nothing
        holds it: `("claimed", job)`; `("taken", None)` when it is no longer waiting
        (a worker has it, or it is done, or there is no such job); `("held", None)`
        when it is waiting but another job of its step is running for the same IHB
        or employee.

        Out of turn: the Retail CRM app's call checks its own visit now rather
        than after the queue ahead of it (`POST /intake/visit/{dh_id}`). It takes
        the step's lock and follows the same hold rule as `claim`, or it could
        start a photo beside one the lanes are checking for the same IHB.
        """
        job_id = int(job_id)
        with self.db.transaction() as cursor:
            cursor.execute(_STATE_OF_SQL, (job_id,))
            found = cursor.fetchall()
            if not found:
                return "taken", None
            cursor.execute(_CLAIM_LOCK_SQL, (found[0]["step"],))
            # The claim's statement starts after the lock is held, so it sees
            # every claim committed before it, as in `claim`; the job's step is
            # all the first read was for.
            cursor.execute(_CLAIM_ONE_SQL, (self._now(), job_id))
            claimed = cursor.fetchall()
            if claimed:
                return "claimed", normalise(claimed[0])
            cursor.execute(_STATE_OF_SQL, (job_id,))
            now = cursor.fetchall()
        waiting = bool(now) and now[0]["state"] == STATE_WAITING
        return ("held" if waiting else "taken"), None

    def finish(
        self,
        job_id: int,
        *,
        cost_usd: float = 0.0,
        image_id: str = "",
        outcome: str = "",
        started_at: Optional[str] = None,
    ) -> bool:
        """A `running` job done. `image_id` fills the row's only when it is empty
        (intake jobs are queued before the photo is known); `outcome` is what the
        step answered.

        `started_at` fences it to the claim that took the job, as `release` does:
        a run whose job was swept and claimed again finishes nothing and False
        comes back. The run's `cost_usd` is added all the same, because it was
        spent whoever holds the job now.
        """
        spent = max(0.0, _as_float(cost_usd))
        fence, fence_params = _claim_fence(started_at)
        finished = bool(
            self.db.execute(
                f"UPDATE {TABLE} SET state = '{STATE_DONE}', finished_at = %s, "
                "not_before = NULL, last_error = '', cost_usd = cost_usd + %s, "
                "image_id = CASE WHEN image_id = '' THEN %s ELSE image_id END, "
                "outcome = %s "
                f"WHERE job_id = %s AND state = '{STATE_RUNNING}'" + fence,
                (self._now(), spent, _text(image_id, 128), _text(outcome), job_id,
                 *fence_params),
            )
        )
        if not finished and fence:
            self._keep_spend(job_id, spent)
        return finished

    def fail(
        self,
        job_id: int,
        error: str,
        *,
        count_attempt: bool = True,
        wait_s: Optional[float] = None,
        cost_usd: float = 0.0,
        started_at: Optional[str] = None,
    ) -> Union[str, bool]:
        """Record a failed attempt. Returns the new state, `waiting` or `failed`.

        Only a `running` job can fail: when it is no longer running (released as
        stale and perhaps claimed again) its current state is returned unchanged.

        `started_at` fences it to the claim that took the job, as `release` does.
        A run that no longer holds the job writes nothing but its `cost_usd`, and
        the answer is False rather than a state: it is neither waiting nor failed
        for that run to say, the job is another run's now.
        """
        job = self.get(job_id)
        if job is None:
            return STATE_FAILED
        fence, fence_params = _claim_fence(started_at)
        if job["state"] != STATE_RUNNING and not fence:
            return job["state"]
        now = self._now()
        attempts = job["attempts"] + (1 if count_attempt else 0)
        message = _text(error, MAX_ERROR_LENGTH)
        spent = max(0.0, _as_float(cost_usd))
        if count_attempt and attempts >= MAX_ATTEMPTS:
            state = STATE_FAILED
            changed = self.db.execute(
                f"UPDATE {TABLE} SET state = '{STATE_FAILED}', attempts = %s, "
                "not_before = NULL, finished_at = %s, last_error = %s, "
                f"cost_usd = cost_usd + %s WHERE job_id = %s AND state = '{STATE_RUNNING}'"
                + fence,
                (attempts, now, message, spent, job_id, *fence_params),
            )
        else:
            state = STATE_WAITING
            if wait_s is None:
                index = min(max(attempts, 1), len(RETRY_WAITS_S)) - 1
                wait_s = RETRY_WAITS_S[index]
            changed = self.db.execute(
                f"UPDATE {TABLE} SET state = '{STATE_WAITING}', attempts = %s, "
                "not_before = %s, last_error = %s, cost_usd = cost_usd + %s "
                f"WHERE job_id = %s AND state = '{STATE_RUNNING}'" + fence,
                (attempts, _shift(now, wait_s), message, spent, job_id, *fence_params),
            )
        if not changed and fence:
            self._keep_spend(job_id, spent)
            return False
        return state

    def requeue(self, job_id: int) -> bool:
        """A `failed` job back to `waiting`, keeping its place. Nothing else.

        False when there is no failed job with that id, or when the same visit was
        queued again meanwhile (one pending job per subject). Any other database
        error is raised.
        """
        try:
            return bool(
                self.db.execute(
                    f"UPDATE {TABLE} SET state = '{STATE_WAITING}', attempts = 0, "
                    "not_before = NULL, finished_at = NULL "
                    f"WHERE job_id = %s AND state = '{STATE_FAILED}'",
                    (job_id,),
                )
            )
        except RecordDatabaseError as exc:
            if getattr(exc.__cause__, "sqlstate", None) == UNIQUE_VIOLATION:
                return False
            raise

    def requeue_failed(self, step: str) -> Dict[str, int]:
        """Every `failed` job of one step back to `waiting`, as `requeue` does each.

        One per visit: a visit already pending in the step is left failed, and of
        a visit that failed as several jobs only the newest goes back. If a visit
        is queued between the choosing and the update, the one statement is
        refused and the jobs are requeued one by one instead. Returns how many went
        back and how many of the step's jobs are still failed.
        """
        step = _text(step)
        chosen = (
            f"SELECT DISTINCT ON (f.subject) f.job_id FROM {TABLE} f "
            f"WHERE f.step = %s AND f.state = '{STATE_FAILED}' AND NOT EXISTS ("
            f"SELECT 1 FROM {TABLE} p WHERE p.step = f.step AND p.subject = f.subject "
            f"AND p.state IN ('{STATE_WAITING}', '{STATE_RUNNING}')) "
            "ORDER BY f.subject, f.job_id DESC"
        )
        try:
            requeued = int(
                self.db.execute(
                    f"UPDATE {TABLE} SET state = '{STATE_WAITING}', attempts = 0, "
                    "not_before = NULL, finished_at = NULL "
                    f"WHERE state = '{STATE_FAILED}' AND job_id IN ({chosen})",
                    (step,),
                )
            )
        except RecordDatabaseError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != UNIQUE_VIOLATION:
                raise
            ids = [row["job_id"] for row in self.db.select(chosen, (step,))]
            requeued = sum(1 for job_id in ids if self.requeue(job_id))
        left = self.db.select_one(
            f"SELECT COUNT(*) AS n FROM {TABLE} WHERE step = %s AND state = '{STATE_FAILED}'",
            (step,),
        )
        return {"requeued": requeued, "still_failed": _as_int((left or {}).get("n")) or 0}

    def release(self, job_id: int, reason: str = "handed back at shutdown",
                *, cost_usd: float = 0.0, started_at: Optional[str] = None) -> bool:
        """A `running` job back to `waiting`, ready at once and no attempt counted.

        For a run that was stopped rather than one that failed: a deploy stopping
        the process is no fault of the job's. Its cost so far is kept, and so is
        `started_at`, as `fail` and `release_stale` keep it: `spent_since` reads
        the day's spend by start, so clearing it would let a capped queue
        overspend until the job is claimed again. `cost_usd` adds what the stopped
        run had spent and not yet kept, for the same reason.

        `started_at` fences the release to the claim that took the job: a job the
        stale sweep released and another process claimed again has a fresh
        `started_at`, so the old run's hand-back leaves the new run alone. Without
        it any running job is released. False when nothing was released. A fenced
        release that finds no row still adds `cost_usd` to the job: the stopped
        run spent it, and a deploy must not make the daily cap under-read.
        """
        spent = max(0.0, _as_float(cost_usd))
        fence, fence_params = _claim_fence(started_at)
        released = bool(
            self.db.execute(
                f"UPDATE {TABLE} SET state = '{STATE_WAITING}', "
                "not_before = NULL, last_error = %s, cost_usd = cost_usd + %s "
                f"WHERE job_id = %s AND state = '{STATE_RUNNING}'" + fence,
                (_text(reason, MAX_ERROR_LENGTH), spent, int(job_id), *fence_params),
            )
        )
        if not released and fence:
            self._keep_spend(job_id, spent)
        return released

    def remember(self, job_id: int, key: str, value: Any, *, cost_usd: float = 0.0,
                 started_at: Optional[str] = None) -> bool:
        """Keep something a `running` job paid for on its own meta, and count its cost.

        One statement, so the answer and its price land together or not at all: a
        retry that finds the answer reuses it and must not find the money missing,
        and a retry that finds no answer pays again and must not find it counted.
        The cost goes on the row now rather than on `finish` or `fail`, so a run
        stopped before either still has its spend seen by the daily cap. The key
        replaces any value already there. False when the job was not running.

        `started_at` fences it to the claim that took the job, as `release` does:
        a run that no longer holds the job must not write its answer into the new
        holder's meta. The answer is dropped, the cost is added, False comes back.
        """
        spent = max(0.0, _as_float(cost_usd))
        fence, fence_params = _claim_fence(started_at)
        kept = bool(
            self.db.execute(
                f"UPDATE {TABLE} SET "
                "meta = (meta::jsonb || jsonb_build_object(%s::text, %s::jsonb))::text, "
                "cost_usd = cost_usd + %s "
                f"WHERE job_id = %s AND state = '{STATE_RUNNING}'" + fence,
                (_text(key), json.dumps(value, separators=(",", ":"), default=str),
                 spent, int(job_id), *fence_params),
            )
        )
        if not kept and fence:
            self._keep_spend(job_id, spent)
        return kept

    def _keep_spend(self, job_id: int, cost_usd: float) -> None:
        """Add a run's cost to a job the run no longer holds, whatever state it is in.

        Called when a write fenced on the run's claim found no row: the run's
        answer is another run's to give now, but its money is spent. Unfenced on
        purpose, and not issued for a run that spent nothing.
        """
        if cost_usd > 0:
            self.db.execute(
                f"UPDATE {TABLE} SET cost_usd = cost_usd + %s WHERE job_id = %s",
                (cost_usd, int(job_id)),
            )

    def release_stale(self, older_than_s: int = 900) -> int:
        """Running jobs older than that go back to `waiting`, one attempt counted."""
        now = self._now()
        cutoff = _shift(now, -max(1, int(older_than_s or 0)))
        released = self.db.execute(
            f"UPDATE {TABLE} SET attempts = attempts + 1, not_before = NULL, "
            f"state = CASE WHEN attempts + 1 >= {MAX_ATTEMPTS} "
            f"THEN '{STATE_FAILED}' ELSE '{STATE_WAITING}' END, "
            f"finished_at = CASE WHEN attempts + 1 >= {MAX_ATTEMPTS} "
            "THEN %s::timestamp ELSE NULL END, "
            "last_error = 'abandoned while running' "
            f"WHERE state = '{STATE_RUNNING}' "
            "AND (started_at IS NULL OR started_at < %s)",
            (now, cutoff),
        )
        if released:
            logger.warning("Released %s stale job(s) running for over %ss", released, older_than_s)
        return int(released)

    def purge_done(self, older_than_days: int = 30) -> int:
        cutoff = _shift(self._now(), -86400 * max(0, int(older_than_days)))
        return int(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE state = '{STATE_DONE}' AND finished_at < %s",
                (cutoff,),
            )
        )

    def drop_waiting(self, subjects: List[str]) -> int:
        """Delete these subjects' `waiting` jobs, every step. Running and finished
        jobs are left alone. Returns how many went."""
        wanted = sorted({_text(subject) for subject in subjects} - {""})
        if not wanted:
            return 0
        return int(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE state = '{STATE_WAITING}' AND subject = ANY(%s)",
                (wanted,),
            )
        )

    def drop(self, job_id: int) -> bool:
        """Delete one job if it is still `waiting`. A running job is left to finish
        and a finished one is history, so neither goes. True when it went."""
        return int(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE job_id = %s AND state = '{STATE_WAITING}'",
                (int(job_id),),
            )
        ) > 0

    def empty_step(self, step: str) -> int:
        """Empty one queue: delete every `waiting` job of `step`. The job in hand
        finishes, failed jobs keep their Re-queue, and history stays. Returns how
        many went."""
        return int(
            self.db.execute(
                f"DELETE FROM {TABLE} WHERE step = %s AND state = '{STATE_WAITING}'",
                (_text(step),),
            )
        )

    def clear(self) -> int:
        return int(self.db.execute(f"DELETE FROM {TABLE}"))

    # --- reading ------------------------------------------------------------

    def get(self, job_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE job_id = %s", (job_id,))
        return normalise(row) if row is not None else None

    def pending_for(self, step: str, subject: str) -> Optional[Dict[str, Any]]:
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE step = %s AND subject = %s "
            f"AND state IN ('{STATE_WAITING}', '{STATE_RUNNING}')",
            (step, _text(subject)),
        )
        return normalise(row) if row is not None else None

    def latest_for(self, step: str, subject: str) -> Optional[Dict[str, Any]]:
        """The newest job of a step for this subject, in any state, or None."""
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE step = %s AND subject = %s "
            "ORDER BY job_id DESC LIMIT 1",
            (step, _text(subject)),
        )
        return normalise(row) if row is not None else None

    def latest_for_dh(self, step: str, dh_id: int) -> Optional[Dict[str, Any]]:
        """The newest job of a step for this visit, in any state, or None.

        Leaves out the jobs a challenge put on the queues: they carry the visit's
        `dh_id` too, and are a released photograph's run rather than the visit's
        own check.
        """
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE step = %s AND dh_id = %s ORDER BY job_id DESC LIMIT 20",
            (step, int(dh_id)),
        )
        for row in rows:
            job = normalise(row)
            if (job.get("meta") or {}).get("released_by") != "challenge":
                return job
        return None

    def dh_ids_for_user(self, step: str, post_user: str, since: str, limit: int) -> List[Tuple[int, str]]:
        """`(dh_id, last queued_at)` of the visits this user queued for a step since `since`, newest first.

        One id per visit: a visit refiled with a new photo has several jobs, and the
        challenge-release jobs carry the visit's `dh_id` too. Jobs without a `dh_id`
        (a `url:` subject) have no visit to answer for and are left out.
        """
        user = _text(post_user)
        if not user:
            return []
        rows = self.db.select(
            f"SELECT dh_id, MAX(queued_at) AS at FROM {TABLE} WHERE step = %s AND post_user = %s "
            "AND dh_id IS NOT NULL AND queued_at >= %s GROUP BY dh_id ORDER BY MAX(queued_at) DESC LIMIT %s",
            (step, user, since, int(limit)),
        )
        return [(int(row["dh_id"]), _as_timestamp(row["at"]) or "") for row in rows]

    def photos_for_dh(self, step: str, dh_id: int) -> List[Tuple[str, str]]:
        """`(link, image_id)` of each distinct photo link this visit was queued with, oldest first.

        `image_id` is blank until the job has described the photo. Challenge-released
        jobs are left out: they are a released photograph's run, not a photograph the
        field executive took again.
        """
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE step = %s AND dh_id = %s ORDER BY job_id", (step, int(dh_id)))
        photos: Dict[str, str] = {}
        for row in rows:
            job = normalise(row)
            link = job["source_url"].strip()
            if link and (job.get("meta") or {}).get("released_by") != "challenge":
                photos[link] = job["image_id"] or photos.get(link, "")
        return list(photos.items())

    def stage_settled(self, keys: Iterable[Tuple[str, str]]) -> Set[Tuple[str, str]]:
        """Of these `(image_id, subject)` filings, the ones a stage run already
        finished with nothing to write (`outcome = 'cleared'`). One query."""
        wanted = {(str(image_id), str(subject)) for image_id, subject in keys if image_id}
        if not wanted:
            return set()
        rows = self.db.select(
            f"SELECT DISTINCT image_id, subject FROM {TABLE} WHERE step = 'stage' "
            f"AND state = '{STATE_DONE}' AND outcome = %s AND image_id = ANY(%s)",
            ("cleared", sorted({image_id for image_id, _ in wanted})))
        return {(row["image_id"], row["subject"]) for row in rows} & wanted

    def latest_links(self, step: str, subjects: List[str]) -> Dict[str, str]:
        """Each subject's newest job of this step, in any state, as its link.

        Subjects with no job are absent. The subject is the visit, so the link
        says which of its photographs was queued last.
        """
        wanted = [_text(one) for one in subjects if _text(one)]
        if not wanted:
            return {}
        rows = self.db.select(
            f"SELECT DISTINCT ON (subject) subject, source_url FROM {TABLE} "
            "WHERE step = %s AND subject = ANY(%s) ORDER BY subject, job_id DESC",
            (step, wanted),
        )
        return {row["subject"]: row.get("source_url") or "" for row in rows}

    def released_by_challenge(self, subject: str, intake_id: str) -> Optional[Dict[str, Any]]:
        """The newest intake or verdict job this objection put on the queues, or None.

        Matched on the meta the release wrote (`released_by='challenge'` and the
        check's `intake_id`), so the visit's own jobs are never taken for it. An
        intake job hands its meta on to the verdict job it adds, so the newest
        match is how far the released photo has got.
        """
        wanted = _text(intake_id)
        if not wanted:
            return None
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE subject = %s AND step IN ('intake', 'verdict') "
            "AND meta LIKE %s ORDER BY job_id DESC LIMIT 20",
            (_text(subject), f"%{wanted}%"),
        )
        for row in rows:
            job = normalise(row)
            meta = job["meta"]
            if meta.get("released_by") == "challenge" and meta.get("intake_id") == wanted:
                return job
        return None

    def jobs(
        self,
        step: str,
        state: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """A page of jobs: oldest first when waiting or active, newest otherwise."""
        wanted = _text(state).lower()
        clause = "WHERE step = %s"
        params: List[Any] = [step]
        if wanted == "active":
            clause += " AND state IN (%s, %s)"
            params.extend((STATE_WAITING, STATE_RUNNING))
        elif wanted:
            if wanted not in STATES:
                return []
            clause += " AND state = %s"
            params.append(wanted)
        order = "ORDER BY job_id ASC" if wanted in (STATE_WAITING, "active") else "ORDER BY job_id DESC"
        params += [max(0, int(limit)), max(0, int(offset))]
        rows = self.db.select(
            f"SELECT * FROM {TABLE} {clause} {order} LIMIT %s OFFSET %s", params
        )
        return [normalise(row) for row in rows]

    def summary(self, step: str) -> Dict[str, Any]:
        row = self.db.select_one(
            "SELECT "
            f"COUNT(*) FILTER (WHERE state = '{STATE_WAITING}') AS waiting, "
            f"COUNT(*) FILTER (WHERE state = '{STATE_RUNNING}') AS running, "
            f"COUNT(*) FILTER (WHERE state = '{STATE_FAILED}') AS failed, "
            f"MIN(queued_at) FILTER (WHERE state = '{STATE_WAITING}') AS oldest "
            f"FROM {TABLE} WHERE step = %s",
            (step,),
        ) or {}
        current = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE step = %s AND state = '{STATE_RUNNING}' "
            "ORDER BY started_at, job_id LIMIT 1",
            (step,),
        )
        return {
            "waiting": max(0, _as_int(row.get("waiting")) or 0),
            "running": max(0, _as_int(row.get("running")) or 0),
            "failed": max(0, _as_int(row.get("failed")) or 0),
            "oldest_queued_at": _as_timestamp(row.get("oldest")),
            "current": normalise(current) if current is not None else None,
        }

    def ahead(self, step: str, job_id: int) -> int:
        """Waiting jobs of the step that arrived before this one, ready or not."""
        return int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM {TABLE} WHERE step = %s "
                f"AND state = '{STATE_WAITING}' AND job_id < %s",
                (step, job_id),
                0,
            )
        )

    def next_exists(self, step: str, subject: str, since: str) -> bool:
        """Is there a job of `step` for this subject, in any state, queued at or after `since`?"""
        row = self.db.select_one(
            f"SELECT 1 AS found FROM {TABLE} WHERE step = %s AND subject = %s "
            "AND queued_at >= %s LIMIT 1",
            (step, _text(subject), _as_timestamp(since)),
        )
        return row is not None

    def spent_since(self, step: str, since: str) -> float:
        """Dollars spent by a step's jobs whose latest attempt started at or after `since`."""
        return _as_float(
            self.db.scalar(
                f"SELECT SUM(cost_usd) FROM {TABLE} WHERE step = %s AND started_at >= %s",
                (step, _as_timestamp(since)),
                0.0,
            )
        )


_job_store: Optional[JobStore] = None


def get_job_store() -> JobStore:
    global _job_store
    if _job_store is None:
        _job_store = JobStore()
    return _job_store


def reset_job_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _job_store
    _job_store = None

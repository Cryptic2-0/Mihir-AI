"""The step queues, as the console reads them.

    GET  /queues                          the feeder and the three queues: switch,
                                          cap, spend today, depth, oldest, current,
                                          and each lane with the job it holds
    POST /queues/feeder/start             the feeder reads the CRM again (?from_now=true
                                          skips what was filed while it was stopped)
    POST /queues/feeder/stop              the feeder stops reading the CRM
    GET  /queues/{step}/jobs              a page of one queue's jobs
    POST /queues/jobs/{job_id}/requeue    a failed job back into the line
    POST /queues/{step}/requeue-failed    every failed job of one queue back into the line
    POST /queues/{step}/clear             delete every waiting job of intake or verdict
    GET  /queues/dealers/{dealer_id}      one dealer's visits since the floor: run,
                                          waiting, left to run, cost (app/core/dealer_run.py)
    POST /queues/dealers/{dealer_id}      queue the ones never run (?include_checked=true
                                          for every visit not already waiting)

**Live status, so it is never cached.** The job store writes straight to the
database and bypasses the cache invalidation the other list screens rely on.

The switches are what the workers last read from config-manager
(`QueueSwitches.peek`), so a slow config-manager never holds this screen; only a
switch never read at all is read live. Everything here that touches the switches
or the job store still runs on a thread, never on the event loop.

The feeder's own switch is the exception: it is a row in our database, set from
the console, because it has to be pressable (`app/core/feeder.py`).
"""
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core import dealer_run
from app.core.feeder import get_feeder
from app.core.job_store import STATES, STEPS, get_job_store
from app.core.queue_switches import get_queue_switches
from app.core.record_db import RecordDatabaseError
from app.core.queue_worker import INR_PER_USD, midnight_ist_local, worker_status
from app.core.visit_db import VisitDatabaseError

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "Queues"


def queues_snapshot() -> Dict[str, Any]:
    """The feeder and the three queues. Synchronous: call it from a thread."""
    store = get_job_store()
    switches = get_queue_switches()
    since = midnight_ist_local()
    workers = worker_status()
    queues: Dict[str, Any] = {}
    for step in STEPS:
        # What the workers last read, never a live read (each could block for ~9 s
        # on a slow config-manager, five in series).
        state = switches.peek(step)
        counts = store.summary(step)
        spent_usd = store.spent_since(step, since)
        queues[step] = {
            "switch": {"enabled": bool(state.get("enabled")), "source": state.get("source")},
            "cap_inr": state.get("cap_inr"),
            "spent_today_inr": round(spent_usd * INR_PER_USD, 2),
            "waiting": counts["waiting"],
            "running": counts["running"],
            "failed": counts["failed"],
            "oldest_queued_at": counts["oldest_queued_at"],
            "current": counts["current"],
            "worker": {
                key: (workers.get(step) or {}).get(key)
                for key in ("running", "last_tick", "last_tick_at", "last_error")
            },
            # One row per lane: what it last did and the job in its hand. Empty
            # when this process runs no worker for the step.
            "lanes": list((workers.get(step) or {}).get("lanes") or []),
        }
    feeder = get_feeder()
    return {"feeder": feeder.status(), "feeder_switch": feeder.store.switch(), "queues": queues}


@router.get("", status_code=status.HTTP_200_OK, tags=[TAG])
async def list_queues():
    """Switch, cap, spend so far today (IST), depth and the job in hand, per step."""
    return await run_in_threadpool(queues_snapshot)


def _feeder_answer(feeder) -> Dict[str, Any]:
    return {"feeder": feeder.status(), "feeder_switch": feeder.store.switch()}


@router.post("/feeder/start", status_code=status.HTTP_200_OK, tags=[TAG])
async def start_feeder(
    from_now: bool = Query(False, description="Skip every visit filed while the feeder was stopped."),
    by: Optional[str] = Form(None, description="Who pressed Start, if anyone is signed in"),
):
    """The feeder reads the CRM again, within one poll interval.

    It resumes from the last visit it dealt with, so every IHB visit filed while it
    was stopped is queued for intake; `from_now` moves its place to the newest
    visit first, and those are never queued. Either way the look-back starts from
    the place it starts from, so nothing behind it is re-queued. 502 when a
    database fails, and the switch is then left as it was.
    """
    feeder = get_feeder()

    def start():
        if from_now:
            feeder.skip_to_now()
        feeder.store.pin_floors()
        feeder.store.set_switch(True, by or "")
        return _feeder_answer(feeder)

    try:
        return await run_in_threadpool(start)
    except RecordDatabaseError:
        # Ours: the shared handler answers it. The CRM's newest visit is the read
        # that needs its own sentence, because it says the switch was left off.
        raise
    except VisitDatabaseError as exc:
        logger.error("Could not read the newest visit to start the feeder: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="Could not read the newest visit, so nothing was started: "
                   "the CRM visit database could not answer.",
        ) from None
    except Exception as exc:  # noqa: BLE001 -- the CRM's newest visit could not be read
        raise HTTPException(
            status_code=502, detail=f"Could not read the newest visit, so nothing was started: {exc}"
        ) from None


@router.post("/feeder/stop", status_code=status.HTTP_200_OK, tags=[TAG])
async def stop_feeder(
    by: Optional[str] = Form(None, description="Who pressed Stop, if anyone is signed in"),
):
    """The feeder stops reading the CRM within one poll interval. Its place is kept.

    Jobs already queued are not touched: the queues' own switches decide those.
    """
    feeder = get_feeder()

    def stop():
        feeder.store.set_switch(False, by or "")
        return _feeder_answer(feeder)

    return await run_in_threadpool(stop)


@router.get("/{step}/jobs", status_code=status.HTTP_200_OK, tags=[TAG])
async def list_jobs(
    step: str,
    state: Optional[str] = Query(default=None, description="active (waiting or running), waiting, running, done or failed"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """A page of jobs: oldest first when waiting or active, newest otherwise."""
    if step not in STEPS:
        raise HTTPException(status_code=404, detail=f"No such queue: {step}. Steps are {', '.join(STEPS)}.")
    wanted = (state or "").strip().lower() or None
    if wanted is not None and wanted not in (*STATES, "active"):
        raise HTTPException(
            status_code=422, detail=f"Unknown state: {state}. Filters are active, {', '.join(STATES)}."
        )
    jobs = await run_in_threadpool(get_job_store().jobs, step, wanted, limit, offset)
    return {"step": step, "state": wanted, "limit": limit, "offset": offset, "jobs": jobs}


@router.post("/jobs/{job_id}/requeue", status_code=status.HTTP_200_OK, tags=[TAG])
async def requeue_job(job_id: int):
    """A failed job back into the line, keeping its place, its attempts forgiven.

    404 when there is no failed job with that id, or its visit is already queued
    again; 502 when the database fails.
    """
    store = get_job_store()
    requeued = await run_in_threadpool(store.requeue, job_id)
    job = await run_in_threadpool(store.get, job_id) if requeued else None
    if not requeued:
        raise HTTPException(
            status_code=404, detail="There is no failed job with that id, so nothing was requeued."
        )
    return {"requeued": True, "job": job}


@router.post("/{step}/requeue-failed", status_code=status.HTTP_200_OK, tags=[TAG])
async def requeue_failed(
    step: str,
    by: Optional[str] = Form(None, description="Who pressed Re-queue all, if anyone is signed in"),
):
    """Every failed job of one queue back into the line, as Re-queue does each.

    A visit already queued again stays failed, and a visit that failed as several
    jobs goes back once. 404 for an unknown queue; 502 when the database fails.
    """
    if step not in STEPS:
        raise HTTPException(status_code=404, detail=f"No such queue: {step}. Steps are {', '.join(STEPS)}.")
    counts = await run_in_threadpool(get_job_store().requeue_failed, step)
    logger.info("Re-queued %d failed %s job(s)%s", counts["requeued"], step,
                f", pressed by {by}" if by else "")
    return {"step": step, **counts}


# The queues the console may empty.
CLEARABLE = ("intake", "verdict")


@router.post("/{step}/clear", status_code=status.HTTP_200_OK, tags=[TAG])
async def clear_queue(
    step: str,
    by: Optional[str] = Form(None, description="Who pressed Clear, if anyone is signed in"),
):
    """Empty the intake or verdict queue: every waiting job is deleted.

    The job in hand finishes, failed jobs keep their Re-queue, and finished jobs stay
    as history. A cleared visit is not checked unless it is queued again (the
    Dealer run screen): clearing intake also moves the feeder's look-back floor to
    its place, or the look-back would queue the cleared visits again. While the
    feeder is on it keeps adding new visits to intake. 404 for any other queue;
    502 when the database fails.
    """
    if step not in CLEARABLE:
        raise HTTPException(
            status_code=404, detail=f"Only the {' and '.join(CLEARABLE)} queues can be cleared.")
    if step == "intake":
        await run_in_threadpool(get_feeder().store.pin_floors)
    cleared = await run_in_threadpool(get_job_store().empty_step, step)
    logger.info("Cleared %d waiting %s job(s)%s", cleared, step, f", pressed by {by}" if by else "")
    return {"step": step, "cleared": cleared}


@router.get("/users/{emp_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def employee_run_overview(emp_id: str):
    """Every visit one field employee filed since the date floor, whichever IHB it
    was for: run, waiting, left to run, cost. The Dealer run screen's employee side."""
    return await run_in_threadpool(lambda: dealer_run.overview(emp_id, kind="user"))


@router.post("/users/{emp_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def employee_run_queue(
    emp_id: str,
    include_checked: bool = Query(False, description="Also re-run visits already checked."),
):
    """Queue one employee's visits through intake, verdict and stage, oldest first.
    The same rules as a dealer's run."""
    return await run_in_threadpool(
        lambda: dealer_run.queue(emp_id, kind="user", include_checked=include_checked))


def _window_key(date_from: str, date_to: str) -> str:
    key = f"{(date_from or '').strip()}..{(date_to or '').strip()}"
    try:
        dealer_run.window(key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return key


@router.get("/dates", status_code=status.HTTP_200_OK, tags=[TAG])
async def window_run_overview(
    date_from: str = Query(..., description="First visit date, YYYY-MM-DD"),
    date_to: str = Query(..., description="Last visit date, YYYY-MM-DD (inclusive)"),
):
    """Every IHB visit filed between two dates: run, waiting, left to run, cost.
    The Dealer run screen's date side."""
    key = _window_key(date_from, date_to)
    return await run_in_threadpool(lambda: dealer_run.overview(key, kind="dates"))


@router.post("/dates", status_code=status.HTTP_200_OK, tags=[TAG])
async def window_run_queue(
    date_from: str = Query(..., description="First visit date, YYYY-MM-DD"),
    date_to: str = Query(..., description="Last visit date, YYYY-MM-DD (inclusive)"),
    include_checked: bool = Query(False, description="Also re-run visits already checked."),
):
    """Queue the window's visits never run, oldest first, at most `MAX_VISITS` a
    press -- press again to carry on. The queues' switches and daily caps apply."""
    key = _window_key(date_from, date_to)
    return await run_in_threadpool(
        lambda: dealer_run.queue(key, kind="dates", include_checked=include_checked))


@router.get("/dealers/{dealer_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def dealer_run_overview(dealer_id: str):
    """Every visit of one dealer since the date floor: run, waiting, left to run, cost."""
    return await run_in_threadpool(dealer_run.overview, dealer_id)


@router.post("/dealers/{dealer_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def dealer_run_queue(
    dealer_id: str,
    include_checked: bool = Query(False, description="Also re-run visits already checked."),
):
    """Queue the dealer's visits through intake, verdict and stage, oldest first.

    Only the visits never run, unless `include_checked`. The queues' switches and
    daily caps apply as to any other job.
    """
    return await run_in_threadpool(
        lambda: dealer_run.queue(dealer_id, include_checked=include_checked))

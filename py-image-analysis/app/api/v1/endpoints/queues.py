"""The step queues, as the console reads them.

    GET  /queues                          the feeder and the three queues: switch,
                                          cap, spend today, depth, oldest, current
    GET  /queues/{step}/jobs              a page of one queue's jobs
    POST /queues/jobs/{job_id}/requeue    a failed job back into the line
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
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core import dealer_run
from app.core.feeder import get_feeder
from app.core.job_store import STATES, STEPS, get_job_store
from app.core.queue_switches import get_queue_switches
from app.core.record_db import RecordDatabaseError
from app.core.queue_worker import INR_PER_USD, midnight_ist_local, worker_status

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
        }
    return {"feeder": get_feeder().status(), "queues": queues}


@router.get("", status_code=status.HTTP_200_OK, tags=[TAG])
async def list_queues():
    """Switch, cap, spend so far today (IST), depth and the job in hand, per step."""
    try:
        return await run_in_threadpool(queues_snapshot)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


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
    try:
        jobs = await run_in_threadpool(get_job_store().jobs, step, wanted, limit, offset)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"step": step, "state": wanted, "limit": limit, "offset": offset, "jobs": jobs}


@router.post("/jobs/{job_id}/requeue", status_code=status.HTTP_200_OK, tags=[TAG])
async def requeue_job(job_id: int):
    """A failed job back into the line, keeping its place, its attempts forgiven.

    404 when there is no failed job with that id, or its visit is already queued
    again; 502 when the database fails.
    """
    store = get_job_store()
    try:
        requeued = await run_in_threadpool(store.requeue, job_id)
        job = await run_in_threadpool(store.get, job_id) if requeued else None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not requeued:
        raise HTTPException(
            status_code=404, detail="There is no failed job with that id, so nothing was requeued."
        )
    return {"requeued": True, "job": job}


@router.get("/dealers/{dealer_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def dealer_run_overview(dealer_id: str):
    """Every visit of one dealer since the date floor: run, waiting, left to run, cost."""
    try:
        return await run_in_threadpool(dealer_run.overview, dealer_id)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/dealers/{dealer_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def dealer_run_queue(
    dealer_id: str,
    include_checked: bool = Query(False, description="Also re-run visits already checked."),
):
    """Queue the dealer's visits through intake, verdict and stage, oldest first.

    Only the visits never run, unless `include_checked`. The queues' switches and
    daily caps apply as to any other job.
    """
    try:
        return await run_in_threadpool(
            lambda: dealer_run.queue(dealer_id, include_checked=include_checked))
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

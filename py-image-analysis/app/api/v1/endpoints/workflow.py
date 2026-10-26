"""One photograph's four stages, joined server-side.

    GET  /workflow/{image_id}   the whole run for one photograph
    GET  /workflow/by-link      the same, for a screen that only holds the link
    GET  /workflow              a page of them, newest first
    POST /workflow/rebuild      re-derive rows from the tables behind them

**Why this is a route and not four.** The Workflow screen used to ask four
questions of four tables and stitch the answers together in the browser, and it
kept stitching rows from different photographs into one plausible-looking run --
a step scoped by a link missing a check recorded under an earlier link, a filter
the running server did not have being silently ignored and returning the newest
row in the whole table. Four wrong rows render exactly like one right run, so the
join moved here, where it is done once and keyed by the one identity every stage
shares. See `app/core/workflow_build.py`.

Nothing here spends anything: every answer was bought when the photograph was
ingested, and this is four indexed reads over what was written then.
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.workflow_build import build_for, image_id_for_link, rebuild, subject_for_link
from app.core.workflow_record import get_workflow_store

logger = logging.getLogger(__name__)

router = APIRouter()
TAG = "Workflow"


def _needs_record_db() -> None:
    from app.config import get_settings

    if not record_db_enabled(get_settings()):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No record database is configured, so no workflow can be assembled.",
        )


@router.get("", status_code=status.HTTP_200_OK, tags=[TAG])
async def list_workflows(
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    dealer_id: Optional[str] = Query(None),
    reached: Optional[int] = Query(
        None, ge=0, le=4,
        description="How many of the four stages produced something. 4 is a photograph that "
                    "went the whole way; 1 is one that arrived and stopped.",
    ),
) -> Dict[str, Any]:
    """A page of assembled workflows, newest first."""
    _needs_record_db()
    store = get_workflow_store()
    try:
        rows = await run_in_threadpool(
            store.all, limit, offset, dealer_id, reached
        )
        total = await run_in_threadpool(store.count, dealer_id, reached)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"workflows": rows, "total": total, "limit": limit, "offset": offset}


# **Declared before `/{image_id}`, and that ordering is load-bearing.** FastAPI
# matches routes in declaration order, so the dynamic path would otherwise swallow
# `by-link` and go looking for a photograph whose corpus id is the string
# "by-link".
@router.get("/by-link", status_code=status.HTTP_200_OK, tags=[TAG])
async def one_workflow_by_link(
    source_url: str = Query(..., description="The link the photograph was filed under."),
    refresh: bool = Query(False),
    subject: Optional[str] = None,
) -> Dict[str, Any]:
    """The workflow for the photograph filed under a link.

    For screens that hold an upload rather than a corpus row -- the decoy list is
    keyed by `dh_id` and a photograph has no image id until it has been read. The
    resolution is one indexed lookup and is done HERE so that no browser has to
    guess which corpus row a link belongs to.
    """
    _needs_record_db()
    link = (source_url or "").strip()
    if not link:
        raise HTTPException(status_code=400, detail="Give the link to look up.")

    try:
        found = await run_in_threadpool(image_id_for_link, link)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    if not found:
        raise HTTPException(
            status_code=404,
            detail=f"Nothing filed under {link} has been read yet, so it has no corpus id "
                   f"and no workflow. A photograph that has only just been filed is the "
                   f"ordinary case for this.",
        )
    if subject is None:
        subject = await run_in_threadpool(subject_for_link, link, found)
    return await one_workflow(found, refresh=refresh, subject=subject)


@router.get("/{image_id}", status_code=status.HTTP_200_OK, tags=[TAG])
async def one_workflow(
    image_id: str,
    refresh: bool = Query(
        False,
        description="Re-derive it from the four tables rather than reading what was stored. "
                    "Free -- four indexed reads, no model call -- so it is the honest default "
                    "for a screen that has just watched something happen.",
    ),
    subject: Optional[str] = None,
) -> Dict[str, Any]:
    """Everything the pipeline made of ONE photograph.

    Built on the spot when it is missing or `refresh` is asked for, then kept.
    The stored row is a cache and never the source of truth: every column is
    copied from `image_intake`, `image_comparisons`, `floor_readings` or the
    arrival tables, so a rebuild can always reproduce it.
    """
    _needs_record_db()
    store = get_workflow_store()
    key = (image_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Give the image id to assemble.")

    try:
        row = None if refresh else await run_in_threadpool(store.get, key)
        if row is not None and subject is not None and row.get("subject", "") != subject:
            row = None
        if row is None:
            built = await run_in_threadpool(build_for, key, subject=subject)
            if built is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Nothing is on file for {key}. It has not been compared, checked "
                           f"or read, so there is no workflow to show -- which is different "
                           f"from a workflow that found nothing.",
                )
            row = await run_in_threadpool(store.put, built)
    except HTTPException:
        raise
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return row


@router.post("/rebuild", status_code=status.HTTP_200_OK, tags=[TAG])
async def rebuild_workflows(
    limit: int = Query(200, ge=1, le=1000),
    image_id: Optional[List[str]] = Query(
        None, description="Repeat once per photograph. Omit to take the most recently compared."
    ),
) -> Dict[str, Any]:
    """Re-derive rows from the tables behind them. Safe to repeat: it upserts."""
    _needs_record_db()
    try:
        return await run_in_threadpool(rebuild, image_id, limit=limit, store=True)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

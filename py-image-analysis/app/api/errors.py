"""How a failed database, or a malformed request window, answers over HTTP.

A route never has to catch a database error to answer for it. The three database
classes (`RecordDatabaseError`, `StageDatabaseError`, `VisitDatabaseError`) are
registered here once, and an uncaught one anywhere in a request becomes a 502.
Before this, about seventy routes each caught their own copy and put `str(exc)`
in `detail`, and a route that forgot answered a bare 500.

The `detail` is a fixed sentence and never the exception's text. Each class wraps
whatever the driver threw (`"Query failed: ..."`), and the driver's text carries
host names, ports and account names that a browser has no business reading. The
full error goes to the log, with the method and path, which is where an operator
looks.

A route keeps its own `except` only when it answers something other than a 502:
a 503 for "not configured", or a fallback that keeps a screen working while the
database is down.
"""
import logging
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.core.record_db import RecordDatabaseError
from app.core.stage_db import StageDatabaseError
from app.core.visit_db import VisitDatabaseError, window_date

__all__ = ["checked_dates", "install"]

logger = logging.getLogger(__name__)

# The error, what the log calls it, and the one sentence a client is told.
_DATABASES = (
    (RecordDatabaseError, "Record", "The record database could not answer."),
    (StageDatabaseError, "Stage", "The stage database could not answer."),
    (VisitDatabaseError, "CRM visit", "The CRM visit database could not answer."),
)


def _handler(name: str, answer: str):
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        logger.error("%s database failure on %s %s: %s", name, request.method, request.url.path, exc)
        return JSONResponse(status_code=502, content={"detail": answer})

    return handle


def install(app: FastAPI) -> None:
    """Answer 502, with a clean `detail`, for a database error no route caught."""
    for error, name, answer in _DATABASES:
        app.add_exception_handler(error, _handler(name, answer))


def checked_dates(date_from: Optional[str], date_to: Optional[str]) -> None:
    """Reject a malformed window date as a 400, before any database is asked.

    `window_date` reports a bad date as a `VisitDatabaseError`, which the handler
    above would turn into "the CRM visit database could not answer" -- a 502 for
    what is the caller's own typo. And a date that got past this unchecked would
    otherwise be a window that silently matches nothing.
    """
    for value, field in ((date_from, "date_from"), (date_to, "date_to")):
        if value:
            try:
                window_date(value, field)
            except VisitDatabaseError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None

"""How a failed database, or a malformed request window, answers over HTTP.

A route never has to catch a database error to answer for it. The three database
classes (`RecordDatabaseError`, `StageDatabaseError`, `VisitDatabaseError`) are
registered here once, and an uncaught one anywhere in a request becomes a 502.
Before this, about seventy routes each caught their own copy and put `str(exc)`
in `detail`, and a route that forgot answered a bare 500.

The `detail` is a fixed sentence and never the exception's text. Each class wraps
whatever the driver threw (`"Query failed: ..."`), and the driver's text carries
host names, ports and account names that a browser has no business reading. The
full error goes to the log, with the method, the path and the traceback, which is
where an operator looks.

A route keeps its own `except` only when it answers something other than a 502:
a 503 for "not configured", or a fallback that keeps a screen working while the
database is down.

**Not every `RecordDatabaseError` is an outage.** The record database re-raises
whatever the driver threw, so a caller who lost a race, or sent a value the column
cannot hold, gets the same class as a caller whose database is down. Telling them
apart is the driver's own SQLSTATE, read off the exception the error was raised
`from` -- never the message, which is free text and changes with the driver's
language and version:

* `23505` unique violation -> 409. Two people added the same stage name, or
  published at once, and this one lost. Reloading shows the winner's row.
* class `22` data exception -> 400. The database could not read a value the
  request carried (`invalid input syntax for type timestamp: "banana"`), and its
  own one-line sentence about it is the reason.
* everything else, and every error raised with no driver error behind it (not
  configured, pool exhausted) -> 502, as before.

An error raised at the source with no driver error behind it cannot be told from
an outage here. Give it a `RecordDatabaseError` subclass that names its status and
register that, rather than reading its message.

**The test suite's live-target guard is the one database error that is never
answered.** `LiveTargetRefused` (see `app/core/db_guard.py`) is re-raised, so a test
that reached a live database fails instead of passing on a quiet 502. The guard only
refuses under pytest.
"""
import logging
from typing import Optional, Tuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.core.db_guard import LiveTargetRefused
from app.core.record_db import RecordDatabaseError
from app.core.stage_db import StageDatabaseError
from app.core.visit_db import VisitDatabaseError, window_date

__all__ = ["VISIT_UNAVAILABLE", "checked_dates", "install", "visit_db_unavailable"]

logger = logging.getLogger(__name__)

# The error, what the log calls it, and the one sentence a client is told.
_DATABASES = (
    (RecordDatabaseError, "Record", "The record database could not answer."),
    (StageDatabaseError, "Stage", "The stage database could not answer."),
    (VisitDatabaseError, "CRM visit", "The CRM visit database could not answer."),
)

# What a screen is told when the CRM visit database is missing or cannot be
# reached: both are one 503, because the service is fine and the screen can say
# so. It names `DB_HOST` for the operator and nothing the driver said -- the
# host, the port and the account are in the log.
VISIT_UNAVAILABLE = "The CRM visit database is not configured (DB_HOST) or could not be reached."

CONFLICT = "That conflicts with a change made at the same time. Reload and try again."
_BAD_VALUE = "The record database could not use a value in this request."

_UNIQUE_VIOLATION = "23505"
_DATA_EXCEPTION = "22"


def _driver_error(exc: BaseException):
    """The driver's own error behind this one, when it carries a SQLSTATE.

    The record database wraps every psycopg error as `RecordDatabaseError(...) from
    exc`, and a store may wrap that again, so the chain is walked.
    """
    seen = set()
    cause = exc.__cause__
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(getattr(cause, "sqlstate", None), str):
            return cause
        cause = cause.__cause__
    return None


def _callers_mistake(exc: BaseException) -> Optional[Tuple[int, str]]:
    """`(status, reason)` when the record database refused what the caller sent.

    None for an outage, which is the common case and the default.
    """
    cause = _driver_error(exc)
    state = getattr(cause, "sqlstate", None)
    if state == _UNIQUE_VIOLATION:
        return 409, CONFLICT
    if state and state.startswith(_DATA_EXCEPTION):
        # The database's own primary message: one sentence about the value, with no
        # statement, host or constraint name in it. Those are in `str(exc)`.
        reason = getattr(getattr(cause, "diag", None), "message_primary", None)
        return 400, reason or _BAD_VALUE
    return None


def _handler(name: str, answer: str):
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, LiveTargetRefused):
            # The suite's guard refusing a live database. A quiet 502 would let a test
            # that reached one pass green, so it goes on to the test client instead.
            # The guard only refuses under pytest; no production request carries this.
            raise exc
        # With the traceback: a route makes several reads, and the message alone does
        # not say which one failed. The client still gets only the fixed sentence.
        logger.error("%s database failure on %s %s: %s", name, request.method,
                     request.url.path, exc, exc_info=exc)
        return JSONResponse(status_code=502, content={"detail": answer})

    return handle


def _record_handler(name: str, answer: str):
    outage = _handler(name, answer)

    async def handle(request: Request, exc: Exception) -> JSONResponse:
        mistake = None if isinstance(exc, LiveTargetRefused) else _callers_mistake(exc)
        if mistake is None:
            return await outage(request, exc)
        status, reason = mistake
        # A warning, not an error: the database is fine and nobody needs paging.
        # The full text is still here, because a 400 from a bug of ours (a value
        # we built wrongly) looks exactly like one from a caller's typo.
        logger.warning("%s database refused %s %s with %s: %s", name, request.method,
                       request.url.path, status, exc)
        return JSONResponse(status_code=status, content={"detail": reason})

    return handle


def install(app: FastAPI) -> None:
    """Answer for a database error no route caught: 502, or 4xx for the caller's own."""
    for error, name, answer in _DATABASES:
        make = _record_handler if error is RecordDatabaseError else _handler
        app.add_exception_handler(error, make(name, answer))


def visit_db_unavailable(exc: BaseException) -> HTTPException:
    """The 503 for a visit database that is not configured or cannot be reached.

    Raise it from the `except VisitDatabaseError` around `get_visit_db()` or the
    first read. The driver's text goes to the log; the screen gets
    `VISIT_UNAVAILABLE`, which names what to check and not where the database is.
    """
    if isinstance(exc, LiveTargetRefused):
        raise exc  # as in `_handler`: under pytest the guard's refusal must stay loud
    logger.error("The CRM visit database is unavailable: %s", exc, exc_info=exc)
    return HTTPException(status_code=503, detail=VISIT_UNAVAILABLE)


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

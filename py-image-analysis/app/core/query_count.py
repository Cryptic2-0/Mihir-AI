"""How many database queries one request ran, by database.

The proof the fast-screens work asks for: a list screen that opens with no CRM
query at all. A middleware in `app/main.py` starts a count for each request and
writes the totals onto the response as `X-CRM-Queries` and `X-Record-Queries`.
`scripts/time_screens.py` reads those headers.

The count is one mutable dict held in a context variable. Starlette copies the
context into the endpoint's task and into `run_in_threadpool` workers, so a
query run in either adds to the same dict. Work started outside a request -- the
watcher, a script, a background task -- has no count, and `add` does nothing.
"""
from contextvars import ContextVar, Token
from typing import Dict, Optional

_counts: ContextVar[Optional[Dict[str, int]]] = ContextVar("query_counts", default=None)


def start() -> Token:
    """Begin counting for the current request. Hand the token to `stop`."""
    return _counts.set({"crm": 0, "record": 0})


def stop(token: Token) -> None:
    _counts.reset(token)


def current() -> Optional[Dict[str, int]]:
    """The running totals, or None when nothing is counting."""
    return _counts.get()


def add(kind: str, n: int = 1) -> None:
    counts = _counts.get()
    if counts is not None:
        counts[kind] = counts.get(kind, 0) + n

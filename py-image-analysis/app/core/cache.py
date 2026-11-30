"""An in-process cache in front of the screens' counts, breakdowns and lookups.

The CRM panel is quick partly because its heavy reads sit behind a cache. Ours
recomputed every count on every page and every filter change. This is the same
read-through idea, with one rule the CRM's does not need: every write our own
process makes clears the prefix it changed (`invalidate`), so a count is never
stale after a verdict, an intake row or a pipeline step was saved here.
The expiry is only a safety net for writes made by a separate process, such as
`scripts/refill_last_uploads.py`.

**In this process's memory, not Redis.** Prod has no Redis, so stage keeps none
either (2026-11-30): one cache, behaving the same everywhere. The API runs one
uvicorn worker (deploy/stage/README.md), so its own writes clear everything it
cached. A second task or worker would keep its own copy, and could show a count
up to `CACHE_TTL_S` old after the other one wrote.

**Bounded.** At most `MAX_ENTRIES` values; past that the oldest goes. The values
are counts and small lists, so the whole cache is a few megabytes at most.

Values are kept as JSON text, so only plain data is cached -- counts, lists, dicts
of ids and names -- and every read hands back a fresh copy a caller may change.
A value that is not plain data is returned but not kept.

Keys are `<area>:<detail>`. The area is the invalidation prefix:
`compare:`, `verdictboard:`, `intake:`, `pipeline:`, `ladder:`, `stats:`, `crm:`.

**`verdictboard:` is the one area the queues do not clear** (2026-11-30). It
holds the Verdict screen's whole-table menus and counters, which on prod read
every one of 689k pairs -- about 5 s a load. The verdict queue writes a pair every
few seconds, so cleared on each write they were never warm. They now live for
`BOARD_TTL_S` whatever the queue does; a head office ruling or approval, which a
reviewer expects to see at once, still clears them.
"""
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Optional, Tuple

from app.config import get_settings

logger = logging.getLogger(__name__)

# How many values are kept at once. The oldest written goes first.
MAX_ENTRIES = 2000

# How long the Verdict screen's menus and counters live (`verdictboard:`).
BOARD_TTL_S = 60

_entries: "OrderedDict[str, Tuple[float, str]]" = OrderedDict()
_lock = threading.Lock()


def _now() -> float:
    return time.monotonic()


def _enabled() -> bool:
    return bool(get_settings().cache_enabled)


def ttl() -> int:
    """The default expiry, `CACHE_TTL_S`."""
    return int(get_settings().cache_ttl_s or 60)


def key(parts: Any) -> str:
    """A short, stable key for a filter. Hashed rather than inlined: a dealer
    name can resolve to hundreds of account numbers."""
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


_MISS = object()


def _read(name: str) -> Any:
    """The cached value, or `_MISS`."""
    if not _enabled():
        return _MISS
    with _lock:
        found = _entries.get(name)
        if found is None:
            return _MISS
        expires, raw = found
        if expires <= _now():
            del _entries[name]
            return _MISS
    return json.loads(raw)


def _write(name: str, value: Any, seconds: Optional[int]) -> None:
    if not _enabled():
        return
    try:
        raw = json.dumps(value)
    except (TypeError, ValueError) as exc:
        # Not plain data. A programming error, but not the screen's problem.
        logger.warning("Not caching %s: %s", name, exc)
        return
    expires = _now() + int(seconds or ttl())
    with _lock:
        _entries.pop(name, None)
        _entries[name] = (expires, raw)
        while len(_entries) > MAX_ENTRIES:
            _entries.popitem(last=False)


def cached(name: str, seconds: Optional[int], compute: Callable[[], Any]) -> Any:
    """The value under `name`, computing and storing it on a miss.

    `compute` is called as it is, so a blocking one is called from a thread
    (`run_in_threadpool`), as the reads it fronts are. `cached_async` is the
    form for an awaitable."""
    hit = _read(name)
    if hit is not _MISS:
        return hit
    value = compute()
    _write(name, value, seconds)
    return value


async def cached_async(name: str, seconds: Optional[int], compute: Callable[[], Awaitable[Any]]) -> Any:
    """`cached` for a value that is itself awaited."""
    hit = _read(name)
    if hit is not _MISS:
        return hit
    value = await compute()
    _write(name, value, seconds)
    return value


def invalidate(*prefixes: str) -> None:
    """Clear every key under each prefix. Never raises."""
    with _lock:
        for name in [one for one in _entries if one.startswith(prefixes)]:
            del _entries[name]


def clear() -> None:
    """Forget everything. Used by tests."""
    with _lock:
        _entries.clear()


# Which cached areas a write to each table makes stale. Read by
# `invalidate_tables`, which the database layer calls after every write -- so a
# new store that writes one of these tables is covered without remembering to.
# `stats:` is cleared by every write, so it is not listed. `verdictboard:` is
# cleared only by what a person does (a ruling, an approval, a rule or dealer
# change), never by the queues' own writes -- see the module docstring.
TABLE_PREFIXES = {
    "image_comparisons": ("compare:",),
    "image_approvals": ("compare:", "verdictboard:"),
    "image_intake": ("intake:",),
    "image_intake_challenges": ("intake:",),
    "image_intake_photos": ("intake:",),
    "image_pipeline": ("pipeline:", "intake:", "compare:"),
    # The Verdict screen counts and labels the head office queue too.
    "image_reviews": ("pipeline:", "review:", "compare:", "verdictboard:"),
    "image_tamper_checks": ("pipeline:", "review:"),
    "image_verdicts": ("compare:",),
    "verdict_rule_versions": ("compare:", "verdictboard:"),
    "image_workflow": ("pipeline:",),
    "construction_stages": ("ladder:",),
    "stage_prompt_versions": ("ladder:",),
    "floor_readings": ("stage:",),
    "crm_dealers": ("crm:", "compare:", "verdictboard:", "intake:"),
    "crm_users": ("crm:",),
    "crm_projects": ("crm:",),
}


def invalidate_tables(tables) -> None:
    """Clear what a write to these tables made stale. Never raises."""
    tables = {str(one).lower() for one in tables if one}
    if not tables:
        return
    prefixes = {"stats:"}
    for table in tables:
        prefixes.update(TABLE_PREFIXES.get(table, ()))
    invalidate(*sorted(prefixes))

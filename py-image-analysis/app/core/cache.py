"""A Redis cache in front of the screens' counts, breakdowns and lookups.

The CRM panel is quick partly because its heavy reads sit behind Redis. Ours
recomputed every count on every page and every filter change. This is the same
read-through idea, with one rule the CRM's does not need: every write our own
process makes clears the prefix it changed (`invalidate`), so a count is never
stale after a verdict, an intake row, a pipeline step or a decoy was saved here.
The expiry is only a safety net for writes made by a separate process, such as
`scripts/refill_last_uploads.py`.

**A cache, never a dependency.** `REDIS_URL` empty means no cache, and a Redis
that is down costs a screen nothing: the value is computed exactly as it would
have been, and Redis is left alone for `_BACKOFF_S` so a dead server does not
cost every call a connect timeout. The server is the stage Redis every service
shares (config-manager `redis.server.url`), so this service keeps to its own
database, `REDIS_DB` (4), whenever the URL does not name one.

Values are JSON, so only plain data is cached -- counts, lists, dicts of ids and
names -- never models or rows with dates as objects (`default=str` would turn
those into strings that read back as strings).

Keys are `pia:<area>:<detail>`. The area is the invalidation prefix:
`compare:`, `intake:`, `pipeline:`, `decoy:`, `ladder:`, `stats:`, `crm:`.
"""
import hashlib
import json
import logging
import time
from typing import Any, Awaitable, Callable, Optional

from app.config import get_settings

logger = logging.getLogger(__name__)

KEY_PREFIX = "pia:"

# How long to leave Redis alone after it failed, in seconds.
_BACKOFF_S = 30.0

# A marker for "cached as None", so a None value is still a hit.
_NONE = "__pia_none__"

_redis = None
_redis_url: Optional[str] = None
_down_until = 0.0


def target(url: str, db: int) -> str:
    """`url` with this service's database on it, unless the URL already names one.

    The shared `redis.server.url` names none, and a URL without one is database 0
    -- another service's.
    """
    from urllib.parse import urlsplit, urlunsplit

    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.path.strip("/"):
        return url
    return urlunsplit(parts._replace(path=f"/{int(db)}"))


def _client():
    """The Redis client for `REDIS_URL`, or None when no cache is configured."""
    global _redis, _redis_url
    settings = get_settings()
    url = target(getattr(settings, "redis_url", "") or "", getattr(settings, "redis_db", 4))
    if not url:
        return None
    if _redis is None or _redis_url != url:
        import redis

        # Short timeouts on purpose: a cache that waits seconds for an answer
        # is slower than the query it was meant to save.
        _redis = redis.Redis.from_url(
            url, socket_connect_timeout=0.5, socket_timeout=0.5, decode_responses=True,
        )
        _redis_url = url
    return _redis


def _usable():
    if time.monotonic() < _down_until:
        return None
    return _client()


def _failed(exc: Exception) -> None:
    global _down_until
    _down_until = time.monotonic() + _BACKOFF_S
    logger.warning("Redis cache unavailable, reading through for %.0fs: %s", _BACKOFF_S, exc)


def ttl() -> int:
    """The default expiry, `CACHE_TTL_S`."""
    return int(getattr(get_settings(), "cache_ttl_s", 60) or 60)


def key(parts: Any) -> str:
    """A short, stable key for a filter. Hashed rather than inlined: a dealer
    name can resolve to hundreds of account numbers."""
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


_MISS = object()


def _read(name: str) -> Any:
    """The cached value, or `_MISS`. Never raises."""
    client = _usable()
    if client is None:
        return _MISS
    try:
        raw = client.get(KEY_PREFIX + name)
    except Exception as exc:  # noqa: BLE001 -- the cache must never fail a read
        _failed(exc)
        return _MISS
    if raw is None:
        return _MISS
    return None if raw == _NONE else json.loads(raw)


def _write(name: str, value: Any, seconds: Optional[int]) -> None:
    client = _usable()
    if client is None:
        return
    try:
        raw = _NONE if value is None else json.dumps(value)
        client.set(KEY_PREFIX + name, raw, ex=int(seconds or ttl()))
    except (TypeError, ValueError) as exc:
        # Not plain data. A programming error, but not the screen's problem.
        logger.warning("Not caching %s: %s", name, exc)
    except Exception as exc:  # noqa: BLE001
        _failed(exc)


def cached(name: str, seconds: Optional[int], compute: Callable[[], Any]) -> Any:
    """The value under `name`, computing and storing it on a miss.

    Blocking: call it from a thread (`run_in_threadpool`), as the reads it
    fronts are. `cached_async` is the form for an awaitable."""
    hit = _read(name)
    if hit is not _MISS:
        return hit
    value = compute()
    _write(name, value, seconds)
    return value


async def cached_async(name: str, seconds: Optional[int], compute: Callable[[], Awaitable[Any]]) -> Any:
    """`cached` for a value that is itself awaited. The Redis calls run in the
    threadpool, so a slow Redis never stalls the event loop."""
    from starlette.concurrency import run_in_threadpool

    hit = await run_in_threadpool(_read, name)
    if hit is not _MISS:
        return hit
    value = await compute()
    await run_in_threadpool(_write, name, value, seconds)
    return value


def invalidate(*prefixes: str) -> None:
    """Clear every key under each prefix. Never raises."""
    client = _usable()
    if client is None:
        return
    try:
        for prefix in prefixes:
            keys = list(client.scan_iter(match=f"{KEY_PREFIX}{prefix}*", count=500))
            for start in range(0, len(keys), 500):
                client.delete(*keys[start:start + 500])
    except Exception as exc:  # noqa: BLE001
        _failed(exc)


# Which cached areas a write to each table makes stale. Read by
# `invalidate_tables`, which the database layer calls after every write -- so a
# new store that writes one of these tables is covered without remembering to.
# `stats:` is cleared by every write, so it is not listed.
TABLE_PREFIXES = {
    "image_comparisons": ("compare:",),
    "image_approvals": ("compare:",),
    "image_intake": ("intake:",),
    "image_intake_challenges": ("intake:",),
    "image_intake_photos": ("intake:",),
    "image_pipeline": ("pipeline:", "intake:", "compare:"),
    # The Verdict screen counts and labels the head office queue too.
    "image_reviews": ("pipeline:", "review:", "compare:"),
    "image_tamper_checks": ("pipeline:", "review:"),
    "image_verdicts": ("compare:",),
    "verdict_rule_versions": ("compare:",),
    "image_workflow": ("pipeline:",),
    "decoy_uploads": ("decoy:",),
    "auto_watcher_runs": ("decoy:",),
    "construction_stages": ("ladder:",),
    "stage_prompt_versions": ("ladder:",),
    "floor_readings": ("stage:",),
    "project_floors": ("stage:",),
    "crm_dealers": ("crm:", "compare:", "intake:"),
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


def available() -> bool:
    """Whether a cache is configured and answering. For `/health`."""
    client = _usable()
    if client is None:
        return False
    try:
        return bool(client.ping())
    except Exception as exc:  # noqa: BLE001
        _failed(exc)
        return False

"""Queue on/off switches and daily caps, read live from config-manager.

config-manager is otherwise read once at boot into os.environ. These are read
again every `ttl_s` (30 s) so an operator can stop or start a queue without a
deploy. A switch is on for true/1/yes/on (any case); unset or anything else is
off. On an outage the last value read is kept ("stale"); a value never read is
off, reported as "unreachable" so a screen can tell it from "off".

No `[kvstore]` line is printed per read -- that would be one every 30 s per key.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable, Dict, Optional, Tuple

import httpx

from app.core import config_manager
from app.core.log_limit import RateLimitedWarning

log = logging.getLogger(__name__)

KEYS: Dict[str, Tuple[str, Optional[str]]] = {
    "intake": ("queueIntakeEnabled", "queueIntakeDailyCapInr"),
    "verdict": ("queueVerdictEnabled", "queueVerdictDailyCapInr"),
    "stage": ("queueStageEnabled", None),
}
DEFAULT_CAPS_INR: Dict[str, float] = {"intake": 400.0, "verdict": 1000.0}

_ON = {"true", "1", "yes", "on"}

# Short on purpose: a lookup tries up to three scopes, so a hung config-manager
# costs at most 3 x (connect + read) per key, not 3 x the boot-time 5 s.
REQUEST_TIMEOUT = httpx.Timeout(connect=1.0, read=2.0, write=2.0, pool=1.0)
# A read slower than this is logged: nothing else records a slow config-manager.
SLOW_READ_S = 1.0
# `peek` calls a value older than this many TTLs `stale`: the workers re-read every
# TTL, so a value that old is one nothing has refreshed.
PEEK_STALE_TTLS = 2


class QueueSwitches:
    """Live switches and caps.

    `enabled()`, `cap_inr()` and `state()` are synchronous and may block on a
    network read for up to the bounded REQUEST_TIMEOUT (a few seconds, once per key
    per TTL, worst case during an outage). From async code call them through
    `asyncio.to_thread` (or `run_in_executor`), never directly on the event loop.
    `peek()` is the status screen's read: it returns what was last read and only
    blocks for a key that has never been read.
    """

    def __init__(
        self,
        *,
        url: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
        ttl_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._url = url
        self._transport = transport
        self._ttl = ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        # key -> (last attempt, value, source). source is "config-manager" for a
        # fresh read, "stale" for a kept one, "unreachable" if never read.
        self._seen: Dict[str, Tuple[float, Optional[str], str]] = {}
        # An outage makes every read slow: one line a minute, with a count.
        self._slow = RateLimitedWarning(log, clock=lambda: self._clock())

    def _offline(self) -> bool:
        return self._transport is None and os.environ.get("CONFIG_FROM_ENV") == "true"

    def _read(self, key: str) -> Tuple[Optional[str], str]:
        """(raw value or None, source) for one key, re-read at most once per TTL."""
        if self._offline():
            return None, "unset"
        with self._lock:
            now = self._clock()
            hit = self._seen.get(key)
        if hit is not None and now - hit[0] < self._ttl:
            return hit[1], hit[2]
        # The network call runs outside the lock: two threads may both refresh an
        # expired key, which is harmless; one slow call must not queue the rest.
        try:
            with httpx.Client(
                base_url=self._url or config_manager.base_url(),
                timeout=REQUEST_TIMEOUT,
                transport=self._transport,
            ) as client:
                value = config_manager.lookup(key, client=client)
            result = (now, value, "config-manager")
        except Exception as exc:  # noqa: BLE001 -- a switch read reports, never raises
            log.debug("queue switch %s: config-manager read failed (%s)", key, exc)
            if hit is not None and hit[2] != "unreachable":
                result = (now, hit[1], "stale")
            else:
                result = (now, None, "unreachable")
        took = self._clock() - now
        if took > SLOW_READ_S:
            self._slow.warning("queue switch %s: config-manager read took %.1f s (%s)",
                               key, took, result[2])
        with self._lock:
            self._seen[key] = result
        return result[1], result[2]

    def _peek(self, key: str) -> Tuple[Optional[str], str]:
        """The last value read for one key. No network call once there is one.

        Only a key never read at all goes to `_read`. A value older than
        `PEEK_STALE_TTLS` x TTL is reported `stale`.
        """
        if self._offline():
            return None, "unset"
        with self._lock:
            now = self._clock()
            hit = self._seen.get(key)
        if hit is None:
            return self._read(key)
        at, value, source = hit
        if source == "config-manager" and now - at >= PEEK_STALE_TTLS * self._ttl:
            source = "stale"
        return value, source

    def enabled(self, step: str) -> bool:
        return self.state(step)["enabled"]

    def _cap(self, step: str, read: Callable[[str], Tuple[Optional[str], str]]) -> Optional[float]:
        cap_key = KEYS[step][1]
        if cap_key is None:
            return None
        raw, _ = read(cap_key)
        try:
            cap = float(raw) if raw is not None else None
        except ValueError:
            cap = None
        return cap if cap is not None and cap >= 0 else DEFAULT_CAPS_INR[step]

    def cap_inr(self, step: str) -> Optional[float]:
        return self._cap(step, self._read)

    def _state(self, step: str, read: Callable[[str], Tuple[Optional[str], str]]) -> dict:
        raw, source = read(KEYS[step][0])
        if source == "config-manager" and raw is None:
            source = "unset"
        on = raw is not None and raw.strip().lower() in _ON
        return {"enabled": on, "source": source, "cap_inr": self._cap(step, read)}

    def state(self, step: str) -> dict:
        return self._state(step, self._read)

    def peek(self, step: str) -> dict:
        """`state` for a status screen: what was last read, never waiting on the network.

        The workers keep the values fresh (every tick, and `keep_switches_warm`
        every 30 s). Only a key never read at all is read live.
        """
        return self._state(step, self._peek)


_switches: Optional[QueueSwitches] = None


def get_queue_switches() -> QueueSwitches:
    global _switches
    if _switches is None:
        _switches = QueueSwitches()
    return _switches


def reset_queue_switches() -> None:
    global _switches
    _switches = None

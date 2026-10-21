"""One WARNING line a minute for a warning that repeats, with a count of the rest.

A slow config-manager, a short connection pool or a held event loop tends to
happen many times in a row. Logging each one buries the log; logging none hides
the stall. So the first is logged, the next ones within `every_s` are counted,
and the next line logged says how many were held back.

One instance per kind of warning, holding its own clock so a test can move it.
"""
import logging
import threading
import time
from typing import Callable

__all__ = ["RateLimitedWarning"]


class RateLimitedWarning:
    def __init__(
        self,
        logger: logging.Logger,
        every_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._logger = logger
        self._every_s = float(every_s)
        self._clock = clock
        self._lock = threading.Lock()
        self._last = float("-inf")
        self._held = 0

    def warning(self, message: str, *args) -> bool:
        """Log `message % args` unless one was logged in the last `every_s`.

        Returns whether it was logged.
        """
        with self._lock:
            now = self._clock()
            if now - self._last < self._every_s:
                self._held += 1
                return False
            held, self._held, self._last = self._held, 0, now
        if held:
            message = f"{message} ({held} more like this since the last one were not logged)"
        self._logger.warning(message, *args)
        return True

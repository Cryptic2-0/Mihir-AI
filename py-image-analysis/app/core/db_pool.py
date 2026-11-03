"""The one connection pool behind the record, stage and CRM stores.

`record_db`, `stage_db` and `visit_db` each carried their own copy of this, and
a fix landed in one copy and not the others. The driver is not this module's
business: each store hands in how to open a connection, how to prove one alive,
how to tell one is already closed, and the error it raises when the pool is
exhausted, so every caller still meets the store's own exception.

**LIFO.** The connection used most recently is the one least likely to have
been closed by the server underneath us, so reusing it first keeps the
probe-and-reconnect path cold.

**A semaphore, not a counter.** One permit per connection a caller may hold,
taken on borrow and given back by a release *or* a discard, so a connection
that died frees capacity for whoever is waiting. With a plain counter the
waiter is parked on the queue, which only a release ever feeds, and a batch of
simultaneous failures parks it forever. The wait is bounded for the same
reason: better to tell a caller the pool is exhausted than to hold a threadpool
worker for the life of the process.

**Probed only when idle.** A connection idle at least `max_idle_s` is proved
alive before it is lent; one used a moment ago is not, because a probe on every
borrow doubled the round trips of every query. One older than `max_age_s` is
retired without a probe, before the server's own timeout can close it under a
caller.
"""
import queue
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Tuple

__all__ = ["ConnectionPool"]


def _close_quietly(connection) -> None:
    try:
        connection.close()
    except Exception:  # pragma: no cover - closing a dead socket
        pass


class ConnectionPool:
    def __init__(
        self,
        open: Callable[[], Any],
        size: int,
        *,
        max_idle_s: float,
        max_age_s: Optional[float],
        is_alive: Callable[[Any], bool],
        exhausted: Callable[[], Exception],
        wait_s: float,
        is_closed: Optional[Callable[[Any], bool]] = None,
        on_wait: Optional[Callable[[float], None]] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """`is_closed` is checked on every reuse (a cheap attribute, no round
        trip); `on_wait` hears how long each borrow waited for its permit;
        `clock` is read at call time, so a store can hand in one a test moves."""
        self._open = open
        self._size = max(1, int(size))
        self._max_idle_s = float(max_idle_s)
        self._max_age_s = float(max_age_s) if max_age_s is not None else None
        self._is_alive = is_alive
        self._is_closed = is_closed
        self._exhausted = exhausted
        self._wait_s = wait_s
        self._on_wait = on_wait
        self._clock = clock
        # Each entry is (connection, opened_at, last_used_at) on `clock`.
        self._idle: "queue.LifoQueue[Tuple[Any, float, float]]" = queue.LifoQueue(
            maxsize=self._size)
        self._slots = threading.Semaphore(self._size)

    @property
    def size(self) -> int:
        return self._size

    @property
    def idle(self) -> int:
        """How many connections sit in the pool, not lent to anyone."""
        return self._idle.qsize()

    @contextmanager
    def borrow(self) -> Iterator[Any]:
        """Lend a live connection, and take it back.

        A connection whose body raised is closed rather than returned: after a
        failed statement its state is unknown, and one extra handshake costs
        nothing against handing the next caller a session in an aborted
        transaction. `BaseException`, not `Exception`: a Ctrl-C or a cancelled
        task mid-body must still hand the slot back, or enough of them is a pool
        that never lends again.
        """
        connection, opened = self._take()
        try:
            yield connection
        except BaseException:
            self._discard(connection)
            raise
        self._release(connection, opened)

    def close(self) -> None:
        """Close every idle connection. Used on shutdown and by tests.

        The permits are left alone: an idle connection holds none, and one still
        lent belongs to the caller holding it, who will give it back.
        """
        while True:
            try:
                connection, _, _ = self._idle.get_nowait()
            except queue.Empty:
                break
            _close_quietly(connection)

    # --- the slot and the connection ------------------------------------------

    def _take(self) -> Tuple[Any, float]:
        """A live connection and when it was opened, plus the permit to hold it."""
        asked = self._clock()
        if not self._slots.acquire(timeout=self._wait_s):
            raise self._exhausted()
        try:
            if self._on_wait is not None:
                self._on_wait(self._clock() - asked)
            now = self._clock()
            try:
                connection, opened, used = self._idle.get_nowait()
            except queue.Empty:
                # No idle connection, but the permit says there is room for one.
                return self._open(), now

            if self._max_age_s is not None and now - opened >= self._max_age_s:
                _close_quietly(connection)
                return self._open(), now
            try:
                if self._is_closed is not None and self._is_closed(connection):
                    raise ConnectionError("connection closed")
                if now - used >= self._max_idle_s and not self._is_alive(connection):
                    raise ConnectionError("connection failed its probe")
            except Exception:
                _close_quietly(connection)
                return self._open(), now
            return connection, opened
        except BaseException:
            # Left empty-handed, so the permit is not ours to keep. Without this
            # a server that is down burns one permit per attempt and the pool is
            # dead even after the server comes back.
            self._slots.release()
            raise

    def _release(self, connection, opened: float) -> None:
        try:
            self._idle.put_nowait((connection, opened, self._clock()))
        except queue.Full:  # pragma: no cover - only if the pool over-filled
            _close_quietly(connection)
        finally:
            self._slots.release()

    def _discard(self, connection) -> None:
        _close_quietly(connection)
        self._slots.release()

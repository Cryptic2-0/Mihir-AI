"""The database this service owns and writes: `uzi_image_analysis`.

Two logs live here -- `image_urls` (every link submitted to ingest) and
`image_matches` (every candidate a check considered). Both were CSV files
written in a dialect MySQL's `LOAD DATA` could read; the file was always a
staging post on the way to a table, and this module is the table arriving.

**Not the visit database.** `app/core/visit_db.py` reads one column of
`dealerhistory`, a table this service does not own, with an account that holds
`SELECT` and nothing else. This one is ours: we created it, we write it, and
the account is scoped to it alone. They are configured separately (`RECORD_DB_*`
against `DB_*`) because conflating them is how a read-only credential ends up
being asked to write, or a writable one ends up pointed at production.

**Blank host disables it.** An install with no database still starts, still
ingests and still matches -- it simply keeps no record of having done so. That
is the same bargain the CSV made when the disk was read-only, and it is why
every caller treats a write failure as a warning rather than an error.

**Pooled, because of the shape of an ingest.** A run writes one row per URL
with `batch_concurrency` in flight, and against a remote MySQL the TCP handshake
plus authentication is most of the cost of the write. Connections are therefore
kept and handed round. Every borrow pings first with `reconnect=True`, so a
connection the server dropped on `wait_timeout` is rebuilt rather than handed
out dead -- which is the failure a naive pool has, and it only shows up after
the pool has been idle for hours, which is to say in production and not in
tests.
"""
import logging
import queue
import threading
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence

from app.config import get_settings

logger = logging.getLogger(__name__)

__all__ = [
    "RecordDatabaseError",
    "RecordDatabase",
    "get_record_db",
    "reset_record_db",
    "record_db_enabled",
]


class RecordDatabaseError(RuntimeError):
    """The record database could not be reached, or refused a statement."""


class RecordDatabase:
    """A small pooled connection to `uzi_image_analysis`.

    Deliberately not an ORM and not a migration framework. Two tables with
    fixed columns, written by two modules, read by a handful of queries -- the
    schema lives in `scripts/mysql_init.sql` and in the `CREATE_TABLE_SQL` of
    each record module, and this class is the thing that runs SQL against it.
    """

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        if not self.settings.record_db_host:
            raise RecordDatabaseError(
                "RECORD_DB_HOST is not set, so there is no record database. "
                "Set RECORD_DB_HOST/RECORD_DB_USER/RECORD_DB_PASSWORD in .env, "
                "and create the schema with scripts/mysql_init.sql."
            )
        self.database = self.settings.record_db_name
        size = max(1, int(self.settings.record_db_pool_size))
        # LIFO: the connection used most recently is the one least likely to
        # have been closed by the server underneath us, so reusing it first
        # keeps the ping-and-reconnect path cold.
        self._pool: "queue.LifoQueue" = queue.LifoQueue(maxsize=size)
        self._size = size
        self._opened = 0
        self._lock = threading.Lock()
        # Its own lock, and not `self._lock`: ensure_table runs a statement
        # while holding it, and running a statement borrows a connection, which
        # takes `self._lock`. One non-reentrant lock for both would deadlock on
        # the first table ever created.
        self._schema_lock = threading.Lock()
        # Tables this instance has already checked for. Checked once per
        # process, not per write: CREATE TABLE IF NOT EXISTS is cheap but it is
        # not free, and an ingest run would otherwise pay for it 59,000 times.
        self._ensured: set = set()

    # --- connections ---------------------------------------------------------

    def _connect(self):
        """A new connection. Imported here so the driver is only a dependency
        of the code paths that actually talk to a database."""
        try:
            import pymysql
            from pymysql.cursors import DictCursor
        except ImportError as exc:  # pragma: no cover - environment problem
            raise RecordDatabaseError(
                "PyMySQL is not installed; `pip install -r requirements.txt`"
            ) from exc

        settings = self.settings
        try:
            return pymysql.connect(
                host=settings.record_db_host,
                port=int(settings.record_db_port),
                user=settings.record_db_user,
                password=settings.record_db_password,
                database=self.database,
                connect_timeout=int(settings.record_db_connect_timeout),
                read_timeout=int(settings.record_db_read_timeout),
                write_timeout=int(settings.record_db_read_timeout),
                charset="utf8mb4",
                cursorclass=DictCursor,
                # Every statement stands alone. The one place that needs more
                # than that -- writing all the rows of one check -- takes the
                # `transaction()` helper below, which turns this off for the
                # duration.
                autocommit=True,
            )
        except Exception as exc:
            raise RecordDatabaseError(
                f"Could not connect to {settings.record_db_host}:{settings.record_db_port}"
                f"/{self.database}: {exc}"
            ) from exc

    @contextmanager
    def connection(self):
        """Borrow a live connection, and give it back.

        A connection that raised is closed rather than returned: after a failed
        statement its state is unknown, and the cost of one extra handshake is
        nothing against the cost of handing the next caller a session sitting in
        an aborted transaction.
        """
        connection = self._borrow()
        try:
            yield connection
        except Exception:
            self._discard(connection)
            raise
        else:
            self._release(connection)

    def _borrow(self):
        try:
            connection = self._pool.get_nowait()
        except queue.Empty:
            with self._lock:
                if self._opened < self._size:
                    self._opened += 1
                    room = True
                else:
                    room = False
            if room:
                try:
                    return self._connect()
                except Exception:
                    with self._lock:
                        self._opened -= 1
                    raise
            # The pool is at its ceiling, so wait for one to come back rather
            # than opening an unbounded number under load.
            connection = self._pool.get()

        try:
            # Cheap round trip that rebuilds the session if the server has
            # closed it. Without this a pool that has been idle past
            # wait_timeout hands out sockets that fail on first use.
            connection.ping(reconnect=True)
        except Exception:
            try:
                connection.close()
            except Exception:  # pragma: no cover - closing a dead socket
                pass
            return self._connect()
        return connection

    def _release(self, connection) -> None:
        try:
            self._pool.put_nowait(connection)
        except queue.Full:  # pragma: no cover - only if _opened drifted
            self._discard(connection)

    def _discard(self, connection) -> None:
        try:
            connection.close()
        except Exception:  # pragma: no cover - closing a dead socket
            pass
        with self._lock:
            self._opened = max(0, self._opened - 1)

    def close(self) -> None:
        """Close every pooled connection. Used on shutdown and by tests."""
        while True:
            try:
                connection = self._pool.get_nowait()
            except queue.Empty:
                break
            try:
                connection.close()
            except Exception:  # pragma: no cover - closing a dead socket
                pass
        with self._lock:
            self._opened = 0

    # --- statements ----------------------------------------------------------

    def select(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(sql, tuple(params))
                    return list(cursor.fetchall())
            except Exception as exc:
                raise RecordDatabaseError(f"Query failed: {exc}") from exc

    def select_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self.select(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        """The first column of the first row -- COUNT(*), SUM(...) and friends."""
        row = self.select_one(sql, params)
        if not row:
            return default
        value = next(iter(row.values()), default)
        return default if value is None else value

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    return cursor.execute(sql, tuple(params))
            except Exception as exc:
                raise RecordDatabaseError(f"Statement failed: {exc}") from exc

    def execute_many(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        """One statement, many rows -- the shape a match check writes in."""
        if not rows:
            return 0
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    return cursor.executemany(sql, [tuple(row) for row in rows])
            except Exception as exc:
                raise RecordDatabaseError(f"Bulk statement failed: {exc}") from exc

    @contextmanager
    def transaction(self):
        """All of it or none of it, for callers that write more than one row.

        Yields a cursor. `begin()` suspends autocommit for the duration and the
        commit or rollback ends it, so the connection goes back into the pool in
        the state the next borrower expects.
        """
        with self.connection() as connection:
            connection.begin()
            try:
                with connection.cursor() as cursor:
                    yield cursor
            except Exception:
                try:
                    connection.rollback()
                except Exception:  # pragma: no cover - rollback on a dead socket
                    pass
                raise
            else:
                connection.commit()

    # --- schema --------------------------------------------------------------

    def ensure_table(self, table: str, create_sql: str) -> None:
        """Create a table if it is not there. Once per process, per table.

        `scripts/mysql_init.sql` is the authority and is meant to be run by an
        admin before the service starts. This is the safety net for a fresh
        install, a test database and the case where somebody dropped a table --
        `CREATE TABLE IF NOT EXISTS` against an existing table is a no-op, so
        running both is not a conflict.
        """
        if table in self._ensured:
            return
        with self._schema_lock:
            if table in self._ensured:
                return
            self.execute(create_sql)
            self._ensured.add(table)

    def forget_schema(self) -> None:
        """Drop the memo of which tables were checked. Used by tests that wipe."""
        with self._schema_lock:
            self._ensured.clear()


_record_db: Optional[RecordDatabase] = None
_record_db_lock = threading.Lock()


def record_db_enabled(settings=None) -> bool:
    """Whether a record database is configured at all."""
    return bool((settings or get_settings()).record_db_host)


def get_record_db() -> RecordDatabase:
    global _record_db
    if _record_db is None:
        with _record_db_lock:
            if _record_db is None:
                _record_db = RecordDatabase()
    return _record_db


def reset_record_db() -> None:
    """Drop the cached handle and close its pool. Used by tests and on config change."""
    global _record_db
    with _record_db_lock:
        if _record_db is not None:
            _record_db.close()
        _record_db = None

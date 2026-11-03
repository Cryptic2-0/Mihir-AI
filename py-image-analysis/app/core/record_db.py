"""The database this service owns and writes: `uzi_image_analysis`, on PostgreSQL.

Three logs live here -- `image_urls` (every link submitted to ingest),
`image_matches` (every candidate a check considered) and `image_scenes` (what
the vision model said about each image). All three were CSV files once, written
in a dialect a bulk loader could read; the file was always a staging post on the
way to a table, and this module is the table arriving.

**Not the visit database.** `app/core/visit_db.py` reads one column of
`dealerhistory`, a MySQL table this service does not own, with an account that
holds `SELECT` and nothing else. That one stays on MySQL because it is not ours
to move. This one is ours: we created it, we write it, and the account is scoped
to it alone. They are configured separately (`RECORD_DB_*` against `DB_*`)
because conflating them is how a read-only credential ends up being asked to
write, or a writable one ends up pointed at production.

**Blank host means no logs at all.** There is no second backend and no local
file: PostgreSQL or nothing. The service still starts, still ingests and still
matches with `RECORD_DB_HOST` unset, it simply keeps no record of having done
so. That is the same bargain the CSV made when the disk was read-only, and it is
why every caller treats a write failure as a warning rather than an error.

There was a SQLite fallback here once, translating these statements into
SQLite's dialect for an install with no server. It is gone: a second dialect is
a second schema to keep in step, and the divergence would show up as a log that
is subtly the wrong shape rather than as a failure. `uzi_image_analysis` is the
store.

**Pooled, because of the shape of an ingest.** A run writes one row per URL
one after another, and against a remote server the TCP handshake
plus authentication is most of the cost of the write. Connections are therefore
kept and handed round. Every borrow probes first, so a connection the server
dropped is rebuilt rather than handed out dead -- which is the failure a naive
pool has, and it only shows up after the pool has been idle for hours, which is
to say in production and not in tests.
"""
import logging
import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.config import get_settings
from app.core import query_count
from app.core.db_guard import LiveTargetRefused, live_target_refusal
from app.core.db_pool import ConnectionPool
from app.core.log_limit import RateLimitedWarning

logger = logging.getLogger(__name__)

# A pooled connection idle at least this long is proved alive with `SELECT 1`
# before it is handed out. One used more recently is not: the probe on every
# borrow doubled the round trips of every query.
_IDLE_PROBE_S = 30.0
# A borrow that waits longer than this for a free connection is logged.
_SLOW_BORROW_S = 1.0


# --- what a write touched, for the cache ---------------------------------------
#
# Every write goes through `execute`, `execute_many` or `transaction` here, so
# this is the one place that can clear what a write made stale without each
# store having to remember to. The table is read off the statement itself.

_WRITTEN = re.compile(
    r"^\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+\"?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def written_table(sql: str) -> Optional[str]:
    """The table a write statement changes, or None for anything else."""
    found = _WRITTEN.match(sql or "")
    return found.group(1).lower() if found else None


def _cleared(tables) -> None:
    """Clear the cache areas these tables feed. Never raises."""
    try:
        from app.core.cache import invalidate_tables

        invalidate_tables(tables)
    except Exception:  # pragma: no cover - the cache must never fail a write
        logger.debug("Cache invalidation skipped", exc_info=True)


class _RecordingCursor:
    """A cursor that notes the table of every write run through it."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.tables = set()

    def execute(self, sql, *args, **kwargs):
        table = written_table(sql)
        if table:
            self.tables.add(table)
        return self._cursor.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        table = written_table(sql)
        if table:
            self.tables.add(table)
        return self._cursor.executemany(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def __iter__(self):
        return iter(self._cursor)

__all__ = [
    "RecordDatabaseError",
    "RecordDatabase",
    "get_record_db",
    "reset_record_db",
    "record_db_enabled",
    "split_statements",
]


class RecordDatabaseError(RuntimeError):
    """The record database could not be reached, or refused a statement."""


class RecordTargetRefused(LiveTargetRefused, RecordDatabaseError):
    """`db_guard` refused a live target under pytest. Still a `RecordDatabaseError`."""


def _answers(connection) -> bool:
    """A round trip that proves the session is still there, paid only by a
    connection that sat idle: without it a pool idle past the server's timeout
    hands out sockets that fail on first use."""
    connection.execute("SELECT 1")
    return True


def split_statements(sql: str) -> List[str]:
    """One DDL string as the statements it holds.

    PostgreSQL declares a table's secondary indexes as their own `CREATE INDEX`
    statements rather than inside the table, so every `CREATE_TABLE_SQL` in this
    package is a table followed by its indexes. The driver's extended query
    protocol takes one statement per `execute`, so they are separated here.

    Split at depth zero: a semicolon cannot appear inside `DECIMAL(9,6)` but it
    can inside a quoted default, and counting parentheses and quotes is cheaper
    than being wrong about it.
    """
    statements: List[str] = []
    current = ""
    depth = 0
    quoted = False
    for character in sql:
        if character == "'":
            quoted = not quoted
        elif not quoted:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
            elif character == ";" and depth == 0:
                statements.append(current)
                current = ""
                continue
        current += character
    statements.append(current)
    return [statement.strip() for statement in statements if statement.strip()]


class RecordDatabase:
    """A small pooled connection to `uzi_image_analysis`.

    Deliberately not an ORM and not a migration framework. Three tables with
    fixed columns, written by three modules, read by a handful of queries -- the
    schema lives in `scripts/postgres_init.sql` and in the `CREATE_TABLE_SQL` of
    each record module, and this class is the thing that runs SQL against it.
    """

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        if not self.settings.record_db_host:
            raise RecordDatabaseError(
                "RECORD_DB_HOST is not set, so there is no record database. "
                "Set RECORD_DB_HOST/RECORD_DB_USER/RECORD_DB_PASSWORD in .env, "
                "and create the schema with scripts/postgres_init.sql."
            )
        self.database = self.settings.record_db_name
        size = max(1, int(self.settings.record_db_pool_size))
        timeout = max(1, int(self.settings.record_db_connect_timeout))
        # LIFO, a permit per connection, probed only when idle: see
        # app/core/db_pool.py. `_connect` and `_clock` are read at call time,
        # so a test that swaps either on the instance moves the pool too.
        self._pool = ConnectionPool(
            lambda: self._connect(), size,
            max_idle_s=_IDLE_PROBE_S, max_age_s=None,
            is_alive=_answers, is_closed=lambda connection: connection.closed,
            exhausted=lambda: RecordDatabaseError(
                f"No record database connection came free within {timeout}s "
                f"(pool size {size}). Every connection is in use, or a "
                "caller is holding one without giving it back."
            ),
            wait_s=timeout, on_wait=self._waited, clock=lambda: self._clock(),
        )
        # Its own lock, and not `self._lock`: ensure_table runs a statement
        # while holding it, and running a statement borrows a connection, which
        # takes `self._lock`. One non-reentrant lock for both would deadlock on
        # the first table ever created.
        self._schema_lock = threading.Lock()
        # Tables this instance has already checked for. Checked once per
        # process, not per write: CREATE TABLE IF NOT EXISTS is cheap but it is
        # not free, and an ingest run would otherwise pay for it 59,000 times.
        self._ensured: set = set()
        # What `ensure_once` set up, and what each setup answered.
        self._prepared: Dict[str, Any] = {}
        self._clock = time.monotonic
        # A short pool stays short for a while: one line a minute, with a count.
        # Read through `self._clock` at call time, so a test that swaps it moves this too.
        self._slow_borrow = RateLimitedWarning(logger, clock=lambda: self._clock())

    # --- connections ---------------------------------------------------------

    def _connect(self):
        """A new connection. Imported here so the driver is only a dependency
        of the code paths that actually talk to a database."""
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - environment problem
            raise RecordDatabaseError(
                "psycopg is not installed; `pip install -r requirements.txt`"
            ) from exc

        settings = self.settings
        # Only passed when set, so an install pointing at the container keeps
        # libpq's own default and this is a no-op for it. See
        # `record_db_sslmode` in app/config.py on why a cloud target must not be
        # left to that default.
        extra = {}
        sslmode = (settings.record_db_sslmode or "").strip()
        if sslmode:
            extra["sslmode"] = sslmode
        options = f"-c statement_timeout={int(settings.record_db_read_timeout) * 1000}"
        # JIT off. The review filters' correlated EXISTS has a planner cost in the
        # billions, which clears `jit_above_cost` on a 23k-row table: the Decided
        # list spent ~610 ms of 715 compiling and ran in 110 ms without it, with
        # the same rows (stage, 2026-11-02). Nothing here is long enough to repay it.
        options += " -c jit=off"
        schema = (settings.record_db_schema or "").strip()
        if schema:
            options += f" -c search_path={schema}"
        refusal = live_target_refusal(self.database, schema)
        if refusal:
            raise RecordTargetRefused(refusal)
        try:
            return psycopg.connect(
                host=settings.record_db_host,
                port=int(settings.record_db_port),
                user=settings.record_db_user,
                password=settings.record_db_password,
                dbname=self.database,
                connect_timeout=int(settings.record_db_connect_timeout),
                **extra,
                # libpq has no read timeout, so the equivalent is asked of the
                # server: a statement that runs longer than this is cancelled
                # there rather than leaving the client blocked on a socket.
                options=options,
                row_factory=dict_row,
                # Every statement stands alone. The one place that needs more
                # than that -- writing all the rows of one check -- takes the
                # `transaction()` helper below, which opens a real one for the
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

        A connection that raised is closed rather than returned, and its slot
        freed: on PostgreSQL a session left in an aborted transaction answers
        every later statement with "current transaction is aborted" until it is
        rolled back. See `ConnectionPool.borrow`.
        """
        with self._pool.borrow() as connection:
            query_count.add("record")
            yield connection

    def _waited(self, waited: float) -> None:
        # Nothing else records a pool running short until it runs out.
        if waited > _SLOW_BORROW_S:
            self._slow_borrow.warning(
                "Waited %.1f s for a record database connection (pool size %s)",
                waited, self._pool.size)

    def close(self) -> None:
        """Close every idle connection. Used on shutdown and by tests. A
        connection still lent belongs to the caller holding it."""
        self._pool.close()

    # --- statements ----------------------------------------------------------

    def select(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    # None rather than an empty tuple: with no parameters the
                    # driver sends the text unparsed, so a literal `%` in a
                    # statement that binds nothing is not mistaken for a
                    # placeholder.
                    cursor.execute(sql, tuple(params) or None)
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
                    cursor.execute(sql, tuple(params) or None)
                    count = max(0, cursor.rowcount)
            except Exception as exc:
                raise RecordDatabaseError(f"Statement failed: {exc}") from exc
        table = written_table(sql)
        if table:
            _cleared({table})
        return count

    def execute_many(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        """One statement, many rows -- the shape a match check writes in."""
        if not rows:
            return 0
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.executemany(sql, [tuple(row) for row in rows])
                    count = max(0, cursor.rowcount)
            except Exception as exc:
                raise RecordDatabaseError(f"Bulk statement failed: {exc}") from exc
        table = written_table(sql)
        if table:
            _cleared({table})
        return count

    @contextmanager
    def transaction(self):
        """All of it or none of it, for callers that write more than one row.

        Yields a cursor. The driver's own transaction block issues the BEGIN and
        ends it with a commit or a rollback even though the connection is in
        autocommit, so the connection goes back into the pool in the state the
        next borrower expects.

        Driver errors are re-raised as `RecordDatabaseError` like every other
        method here, so a caller that wrote `except RecordDatabaseError` around a
        log write never meets a bare `psycopg.errors.*` and never turns a
        warn-and-continue into a 500.
        """
        recording = None
        try:
            with self.connection() as connection:
                with connection.transaction():
                    with connection.cursor() as cursor:
                        recording = _RecordingCursor(cursor)
                        yield recording
        except RecordDatabaseError:
            raise
        except Exception as exc:
            raise RecordDatabaseError(f"Transaction failed: {exc}") from exc
        if recording is not None and recording.tables:
            _cleared(recording.tables)

    # --- schema --------------------------------------------------------------

    def ensure_table(self, table: str, create_sql: str) -> None:
        """Create a table and its indexes if they are not there. Once per process.

        `scripts/postgres_init.sql` is the authority and is meant to be run by an
        admin before the service starts. This is the safety net for a fresh
        install, a test database and the case where somebody dropped a table --
        every statement is `IF NOT EXISTS`, so running both is not a conflict.
        """
        if table in self._ensured:
            return
        with self._schema_lock:
            if table in self._ensured:
                return
            for statement in split_statements(create_sql):
                self.execute(statement)
            self._ensured.add(table)

    def ensure_once(self, key: str, setup: Callable[[], Any]) -> Any:
        """Run `setup()` once per process and keep what it returned.

        For schema work `IF NOT EXISTS` cannot express -- the pgvector column,
        whose answer is which schema the extension is in, or none. A setup that
        raises is not kept, so the next caller tries again.
        """
        if key in self._prepared:
            return self._prepared[key]
        with self._schema_lock:
            if key not in self._prepared:
                self._prepared[key] = setup()
            return self._prepared[key]

    def forget_schema(self) -> None:
        """Drop the memo of which tables were checked. Used by tests that wipe."""
        with self._schema_lock:
            self._ensured.clear()
            self._prepared.clear()


_record_db: Optional[RecordDatabase] = None
_record_db_lock = threading.Lock()


def record_db_enabled(settings=None) -> bool:
    """Whether a record database is configured at all."""
    resolved = settings or get_settings()
    return bool(resolved.record_db_host)


def get_record_db():
    """The record database. Raises when `RECORD_DB_HOST` is unset.

    Callers check `record_db_enabled()` first: with no host there is no store to
    hand back, and returning something that silently swallowed writes is how a
    run reports "logged" for rows that went nowhere.
    """
    global _record_db
    if _record_db is None:
        with _record_db_lock:
            if _record_db is None:
                settings = get_settings()
                if not settings.record_db_host:
                    raise RecordDatabaseError(
                        "RECORD_DB_HOST is not set, so there is no record database. "
                        "Create the schema with scripts/postgres_init.sql and point "
                        "RECORD_DB_HOST at it."
                    )
                _record_db = RecordDatabase(settings)
    return _record_db


def reset_record_db() -> None:
    """Drop the cached handle and close its pool. Used by tests and on config change."""
    global _record_db
    with _record_db_lock:
        if _record_db is not None:
            _record_db.close()
        _record_db = None

"""The stage-detection database: `uzi_stage_detection`, on PostgreSQL.

A database of its own, not a table in the record database. Per-floor stage
detection writes here — the reading of each photograph, the CRM lookup behind
each dealer, and the headline that ties them together. Nothing in this module
reads or writes the record database (`uzi_image_analysis`) or the CRM MySQL;
it is plumbed to its own server, its own credentials, and its own schema.

**Why a separate database.** The record database is this service's audit log:
URL submissions, match candidates, scene readings, verdicts. Stage detection
is a different kind of output — a timeline of a building rather than a check
of a photograph — and it is written by a different pipeline at a different
cadence. Putting it in the same database means the record database's retention
policy, its backup window and its disk budget now carry a second workload that
was never sized into them, and the only coupling between the two is that both
happen to be PostgreSQL. A second database is the honest answer.

**Blank host means no persistence at all.** Stage readings are still computed
and returned to the caller; they are simply not kept. This is the same bargain
`record_db` makes when `RECORD_DB_HOST` is unset, and it is why every caller
treats a write failure as a warning rather than an error. An unconfigured host
must never raise at import, at `get_settings()`, or on a request — it is a
deployment choice, not a mistake.

**Pooled, for the same reason `record_db` is.** A run writes one row per
image one after another, and against a remote server the TCP handshake plus
authentication is most of the cost of the write. Connections are kept and
handed round. Every borrow probes first, so a connection the server dropped is
rebuilt rather than handed out dead.

**Credentials fall back to the record database's.** An install that already
has `RECORD_DB_HOST` / `RECORD_DB_USER` / `RECORD_DB_PASSWORD` set and only
wants a second database on the same server sets `STAGE_DB_NAME` alone. The
fallback is in `app/config.py`, not here — this module reads `stage_db_host`
and does not know where it came from.
"""
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence

from app.config import get_settings
from app.core import query_count
from app.core.db_guard import LiveTargetRefused, live_target_refusal
from app.core.db_pool import ConnectionPool
from app.core.record_db import _IDLE_PROBE_S, _answers, _cleared, _RecordingCursor, written_table

logger = logging.getLogger(__name__)

__all__ = [
    "StageDatabaseError",
    "StageDatabase",
    "get_stage_db",
    "reset_stage_db",
    "stage_db_enabled",
    "split_statements",
]


class StageDatabaseError(RuntimeError):
    """The stage database could not be reached, or refused a statement.

    Every driver exception is re-raised as this, so no caller ever meets a bare
    `psycopg.errors.*` and no upstream handler has to import psycopg to catch
    what a write threw. The same rule `RecordDatabaseError` follows, and for
    the same reason: a `warn-and-continue` that catches the wrong type becomes
    a 500 that reaches the user.
    """


class StageTargetRefused(LiveTargetRefused, StageDatabaseError):
    """`db_guard` refused a live target under pytest. Still a `StageDatabaseError`."""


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


class StageDatabase:
    """A small pooled connection to `uzi_stage_detection`.

    Deliberately not an ORM and not a migration framework. Two tables with
    fixed columns, written by two stores in `app/core/floor_stage_record.py`,
    and this class is the thing that runs SQL against them.

    The surface — `select`, `select_one`, `scalar`, `execute`, `execute_many`,
    `transaction`, `ensure_table` — is identical to `RecordDatabase`, so every
    store written against one can be pointed at the other with no change. That
    is deliberate: one pool shape, one exception hierarchy, one set of patterns
    a caller has to know.
    """

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        if not self.settings.stage_db_host:
            raise StageDatabaseError(
                "STAGE_DB_HOST is not set, so there is no stage database. "
                "Set STAGE_DB_HOST/STAGE_DB_USER/STAGE_DB_PASSWORD in .env, "
                "and create the schema with scripts/stage_init.sql."
            )
        self.database = self.settings.stage_db_name
        # Its own size, not the record pool's: see `stage_db_pool_size`.
        size = max(1, int(self.settings.stage_db_pool_size))
        timeout = max(1, int(self.settings.record_db_connect_timeout))
        # The record pool's shape exactly: see app/core/db_pool.py.
        self._pool = ConnectionPool(
            lambda: self._connect(), size,
            max_idle_s=_IDLE_PROBE_S, max_age_s=None,
            is_alive=_answers, is_closed=lambda connection: connection.closed,
            exhausted=lambda: StageDatabaseError(
                f"No stage database connection came free within {timeout}s "
                f"(pool size {size}). Every connection is in use, or a "
                "caller is holding one without giving it back."
            ),
            wait_s=timeout, clock=lambda: self._clock(),
        )
        # Its own lock, and not `self._lock`: ensure_table runs a statement
        # while holding it, and running a statement borrows a connection, which
        # takes `self._lock`. One non-reentrant lock for both would deadlock on
        # the first table ever created.
        self._schema_lock = threading.Lock()
        # Tables this instance has already checked for. Checked once per
        # process, not per write: CREATE TABLE IF NOT EXISTS is cheap but it is
        # not free, and a run would otherwise pay for it on every row.
        self._ensured: set = set()
        self._clock = time.monotonic

    # --- connections ---------------------------------------------------------

    def _connect(self):
        """A new connection. Imported here so the driver is only a dependency
        of the code paths that actually talk to a database."""
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - environment problem
            raise StageDatabaseError(
                "psycopg is not installed; `pip install -r requirements.txt`"
            ) from exc

        settings = self.settings
        schema = (settings.stage_db_schema or "").strip()
        refusal = live_target_refusal(self.database, schema)
        if refusal:
            raise StageTargetRefused(refusal)
        # Only passed when set, so an install pointing at the container keeps
        # libpq's own default and this is a no-op for it. The record database
        # has the same pattern and the same comment about cloud targets.
        extra = {}
        sslmode = (settings.record_db_sslmode or "").strip()
        if sslmode:
            extra["sslmode"] = sslmode
        options = f"-c statement_timeout={int(settings.record_db_read_timeout) * 1000}"
        if schema:
            options += f" -c search_path={schema}"
        try:
            return psycopg.connect(
                host=settings.stage_db_host,
                port=int(settings.stage_db_port),
                user=settings.stage_db_user,
                password=settings.stage_db_password,
                dbname=self.database,
                connect_timeout=int(settings.record_db_connect_timeout),
                **extra,
                # libpq has no read timeout, so the equivalent is asked of the
                # server: a statement that runs longer than this is cancelled
                # there rather than leaving the client blocked on a socket.
                options=options,
                row_factory=dict_row,
                # Every statement stands alone. The one place that needs more
                # than that — writing all the rows of one check — takes the
                # `transaction()` helper below, which opens a real one for the
                # duration.
                autocommit=True,
            )
        except Exception as exc:
            raise StageDatabaseError(
                f"Could not connect to {settings.stage_db_host}:{settings.stage_db_port}"
                f"/{self.database}: {exc}"
            ) from exc

    @contextmanager
    def connection(self):
        """Borrow a live connection, and give it back.

        A connection that raised is closed rather than returned, and its slot
        freed: see `ConnectionPool.borrow`.
        """
        with self._pool.borrow() as connection:
            query_count.add("record")
            yield connection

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
                raise StageDatabaseError(f"Query failed: {exc}") from exc

    def select_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self.select(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        """The first column of the first row — COUNT(*), SUM(...) and friends."""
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
                raise StageDatabaseError(f"Statement failed: {exc}") from exc
        table = written_table(sql)
        if table:
            _cleared({table})
        return count

    def execute_many(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        """One statement, many rows — the shape a batch write takes."""
        if not rows:
            return 0
        with self.connection() as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.executemany(sql, [tuple(row) for row in rows])
                    count = max(0, cursor.rowcount)
            except Exception as exc:
                raise StageDatabaseError(f"Bulk statement failed: {exc}") from exc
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

        Driver errors are re-raised as `StageDatabaseError` like every other
        method here, so a caller that wrote `except StageDatabaseError` around a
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
        except StageDatabaseError:
            raise
        except Exception as exc:
            raise StageDatabaseError(f"Transaction failed: {exc}") from exc
        if recording is not None and recording.tables:
            _cleared(recording.tables)

    # --- schema --------------------------------------------------------------

    def ensure_table(self, table: str, create_sql: str) -> None:
        """Create a table and its indexes if they are not there. Once per process.

        `scripts/stage_init.sql` is the authority and is meant to be run by an
        admin before the service starts. This is the safety net for a fresh
        install, a test database and the case where somebody dropped a table —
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

    def forget_schema(self) -> None:
        """Drop the memo of which tables were checked. Used by tests that wipe."""
        with self._schema_lock:
            self._ensured.clear()


_stage_db: Optional[StageDatabase] = None
_stage_db_lock = threading.Lock()


def stage_db_enabled(settings=None) -> bool:
    """Whether a stage database is configured at all.

    An unconfigured `STAGE_DB_HOST` means the readings are computed and not
    kept — exactly as `record_db_enabled` behaves. Never an exception at import
    and never a 500: unconfigured is a deployment choice.
    """
    resolved = settings or get_settings()
    return bool(resolved.stage_db_host)


def get_stage_db():
    """The stage database. Raises when `STAGE_DB_HOST` is unset.

    Callers check `stage_db_enabled()` first: with no host there is no store to
    hand back, and returning something that silently swallowed writes is how a
    run reports "logged" for rows that went nowhere.
    """
    global _stage_db
    if _stage_db is None:
        with _stage_db_lock:
            if _stage_db is None:
                settings = get_settings()
                if not settings.stage_db_host:
                    raise StageDatabaseError(
                        "STAGE_DB_HOST is not set, so there is no stage database. "
                        "Create the schema with scripts/stage_init.sql and point "
                        "STAGE_DB_HOST at it."
                    )
                _stage_db = StageDatabase(settings)
    return _stage_db


def reset_stage_db() -> None:
    """Drop the cached handle and close its pool. Used by tests and on config change."""
    global _stage_db
    with _stage_db_lock:
        if _stage_db is not None:
            _stage_db.close()
        _stage_db = None

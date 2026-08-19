"""The same three logs, in a local SQLite file, for an install with no PostgreSQL.

`uzi_image_analysis` may be hosted nowhere yet, and until it is, every check
runs, answers, and is forgotten -- `record_match` finds no database, warns, and
returns no `match_id`. That is a correct bargain for a service that cannot reach
its database and a poor one for a laptop that simply has not been given a
server, so this is the second backend: the same tables, the same statements, one
file.

**PostgreSQL wins whenever it is configured.** `RECORD_DB_HOST` set means the
server's tables are the record and this module is not used at all. It is the
fallback, not a choice -- the point is that the log exists now and moves to the
server later without a caller changing, which is why this class answers the same
method surface as `RecordDatabase` and nothing above it knows which one it holds.

**The stores keep speaking PostgreSQL.** `app/core/url_record.py`,
`app/core/match_record.py` and `app/core/scene_record.py` are the authority on
the schema and on every query, and they are written for the server. Duplicating
them in SQLite's dialect would be schemas that drift, so instead this translates
on the way through -- and there is almost nothing left to translate. SQLite
takes `ON CONFLICT ... DO UPDATE SET x = EXCLUDED.x` natively, resolves
`VARCHAR(2048)`, `SMALLINT`, `BIGINT`, `DECIMAL(16,8)` and `TIMESTAMP` to the
affinity each column wants, and accepts `CREATE INDEX IF NOT EXISTS` verbatim.
Two rewrites are left, and `translate` documents both.

**One connection per thread.** Every caller reaches this through
`run_in_threadpool`, and a SQLite connection belongs to the thread that opened it.
WAL is on so a reader is never blocked by the writer, and `busy_timeout` covers
the one case WAL does not: two writers, which an ingest run at
`batch_concurrency` in flight genuinely is.
"""
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence

from app.config import get_settings
from app.core.record_db import RecordDatabaseError, split_statements

logger = logging.getLogger(__name__)

__all__ = ["LocalRecordDatabase", "translate"]


# --- translating the stores' PostgreSQL ---------------------------------------

# PostgreSQL's "no limit" idiom, for an OFFSET asked for without a LIMIT.
# SQLite spells the same thing `LIMIT -1`.
_NO_LIMIT = "LIMIT ALL"


def translate(sql: str) -> str:
    """One statement the stores wrote for PostgreSQL, as SQLite takes it.

    Two rewrites, and nothing else:

    * `LIMIT ALL` becomes `LIMIT -1`. Both mean "every remaining row"; SQLite
      does not spell it the first way.
    * `%s` placeholders become `?`. Neither store uses a literal `%`, so this is
      a plain substitution rather than a parse.

    Everything else -- the upsert, the DDL, the column types, `ORDER BY x IS
    NULL`, `SUM(CASE WHEN ...)` -- SQLite already understands as written.
    """
    return sql.replace(_NO_LIMIT, "LIMIT -1").replace("%s", "?")


# --- the database ------------------------------------------------------------


class LocalRecordDatabase:
    """`RecordDatabase`'s method surface, over one SQLite file.

    Deliberately the same names and the same `RecordDatabaseError`, so the three
    record stores, the API and the tests cannot tell the difference. The pooling
    the server class needs is not needed here -- there is no handshake to
    amortise and no idle timeout to survive -- so this keeps one connection per
    thread and nothing else.
    """

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        path = (self.settings.record_db_path or "").strip()
        if not path:
            raise RecordDatabaseError(
                "RECORD_DB_PATH is blank and RECORD_DB_HOST is not set, so there "
                "is no record database at all. Set one of them."
            )
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._local = threading.local()
        self._schema_lock = threading.Lock()
        self._ensured: set = set()
        # Opened once here so a bad path fails at construction, where the caller
        # is still in a position to report it, rather than on the first write
        # inside a batch of 250.
        self._configure(self._connection())
        logger.info("Record database: local SQLite at %s", self.path)

    # --- connections ---------------------------------------------------------

    def _connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            try:
                connection = sqlite3.connect(
                    self.path,
                    # Autocommit, matching the server class: every statement
                    # stands alone unless `transaction()` says otherwise.
                    isolation_level=None,
                    timeout=float(self.settings.record_db_connect_timeout),
                )
            except Exception as exc:
                raise RecordDatabaseError(
                    f"Could not open the local record database at {self.path}: {exc}"
                ) from exc
            # Rows as mappings, which is what the server's row factory gives the
            # stores.
            connection.row_factory = sqlite3.Row
            self._local.connection = connection
        return connection

    def _configure(self, connection: sqlite3.Connection) -> None:
        # WAL so a read never blocks on the writer, and a busy timeout for the
        # one thing WAL does not solve: two writers, which an ingest run is.
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute(f"PRAGMA busy_timeout={int(self.settings.record_db_read_timeout) * 1000}")

    @contextmanager
    def connection(self):
        connection = self._connection()
        self._configure(connection)
        yield connection

    def close(self) -> None:
        """Close this thread's connection. Used on shutdown and by tests.

        Only this thread's: a connection belonging to another one cannot be
        closed from here, and SQLite closes them when the process ends anyway.
        """
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except Exception:  # pragma: no cover - closing a closed handle
                pass
            self._local.connection = None

    # --- statements ----------------------------------------------------------

    def select(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        try:
            cursor = self._connection().execute(translate(sql), tuple(params))
            return [dict(row) for row in cursor.fetchall()]
        except Exception as exc:
            raise RecordDatabaseError(f"Query failed: {exc}") from exc

    def select_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self.select(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        row = self.select_one(sql, params)
        if not row:
            return default
        value = next(iter(row.values()), default)
        return default if value is None else value

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        try:
            cursor = self._connection().execute(translate(sql), tuple(params))
            return max(0, cursor.rowcount)
        except Exception as exc:
            raise RecordDatabaseError(f"Statement failed: {exc}") from exc

    def execute_many(self, sql: str, rows: Sequence[Sequence[Any]]) -> int:
        if not rows:
            return 0
        try:
            cursor = self._connection().executemany(
                translate(sql), [tuple(row) for row in rows]
            )
            return max(0, cursor.rowcount)
        except Exception as exc:
            raise RecordDatabaseError(f"Bulk statement failed: {exc}") from exc

    @contextmanager
    def transaction(self):
        """All of it or none of it. Yields a cursor, like the server class."""
        connection = self._connection()
        connection.execute("BEGIN")
        cursor = connection.cursor()
        try:
            yield _TranslatingCursor(cursor)
        except Exception:
            try:
                connection.execute("ROLLBACK")
            except Exception:  # pragma: no cover
                pass
            raise
        else:
            connection.execute("COMMIT")

    # --- schema --------------------------------------------------------------

    def ensure_table(self, table: str, create_sql: str) -> None:
        """Create the table and its indexes if they are not there. Once per process."""
        if table in self._ensured:
            return
        with self._schema_lock:
            if table in self._ensured:
                return
            connection = self._connection()
            try:
                for statement in split_statements(create_sql):
                    connection.execute(translate(statement))
            except Exception as exc:
                raise RecordDatabaseError(f"Could not create {table}: {exc}") from exc
            self._ensured.add(table)

    def forget_schema(self) -> None:
        with self._schema_lock:
            self._ensured.clear()


class _TranslatingCursor:
    """A cursor that translates on the way through, for `transaction()` callers.

    The one caller that takes a cursor writes the same SQL as everything else,
    and it must not have to know which backend it landed on.
    """

    def __init__(self, cursor: sqlite3.Cursor):
        self._cursor = cursor

    def execute(self, sql: str, params: Sequence[Any] = ()):
        return self._cursor.execute(translate(sql), tuple(params))

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]):
        return self._cursor.executemany(translate(sql), [tuple(row) for row in rows])

    def fetchall(self) -> List[Dict[str, Any]]:
        return [dict(row) for row in self._cursor.fetchall()]

    def fetchone(self) -> Optional[Dict[str, Any]]:
        row = self._cursor.fetchone()
        return dict(row) if row is not None else None

    def __getattr__(self, name):
        return getattr(self._cursor, name)

"""Numbered schema migrations, applied once at API start.

Every table this service owns is made in one place: `migrations/record/`, a
folder of numbered steps, `NNNN_name.sql` or `NNNN_name.py` (a `.py` step defines
`up(cursor)`, for a data move SQL cannot say). `apply` runs the ones a database
has not had yet, in order, each in its own transaction, and records each in
`schema_migrations` with a checksum of its text.

**Why, rather than each store creating its table on first use.** That is how
it was: 43 `ensure_table` sites and 26 `ALTER TABLE`s across the modules. A
table's shape depended on which code reached it first, an older deploy
overlapping a newer one could re-key a table mid-request (`image_reviews`, 26
October), and no one place showed a schema change for review.

**Once, under a lock.** Two tasks start together through a deploy. Each takes
`pg_advisory_lock(hashtext('uzi-migrations'))` first, so one applies and the
other waits, then finds nothing pending. The lock is the session's, held on one
borrowed connection for the whole run and released at the end (or with the
connection, if it dies).

**An applied step is never re-read differently.** Its checksum is kept, and a
step whose text has changed since it was applied refuses start-up: the database
would otherwise claim a schema the file no longer describes. Line endings do not
count -- a Windows checkout and the Linux image hash the same file alike.
"""
import hashlib
import importlib.util
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = ["MigrationError", "RECORD_MIGRATIONS", "Step", "apply", "apply_at_start", "steps"]

# py-image-analysis/migrations/record
RECORD_MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "record"

LOCK_SQL = "SELECT pg_advisory_lock(hashtext('uzi-migrations'))"
UNLOCK_SQL = "SELECT pg_advisory_unlock(hashtext('uzi-migrations'))"

TABLE_SQL = ("CREATE TABLE IF NOT EXISTS schema_migrations "
             "(version TEXT PRIMARY KEY, name TEXT, checksum CHAR(64), applied_at TIMESTAMP)")

_STEP_NAME = re.compile(r"^(\d{4})_([A-Za-z0-9_]+)\.(sql|py)$")


class MigrationError(RuntimeError):
    """A step failed, or an applied step's file no longer matches what was applied."""


@dataclass(frozen=True)
class Step:
    version: str
    name: str
    path: Path

    @property
    def text(self) -> str:
        return self.path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def steps(folder) -> List[Step]:
    """The steps in `folder`, in version order. Other files are ignored."""
    folder = Path(folder)
    if not folder.is_dir():
        raise MigrationError(f"No migrations folder at {folder}")
    found: Dict[str, Step] = {}
    for path in sorted(folder.iterdir()):
        match = _STEP_NAME.match(path.name)
        if not match:
            continue
        version, name, _kind = match.groups()
        if version in found:
            raise MigrationError(f"Two steps numbered {version}: {found[version].path.name}, {path.name}")
        found[version] = Step(version, name, path)
    return [found[version] for version in sorted(found)]


def _run(step: Step, cursor) -> None:
    if step.path.suffix == ".sql":
        # No parameters, so the driver sends the text as one simple query and
        # every statement in it runs, DO blocks included.
        cursor.execute(step.text)
        return
    spec = importlib.util.spec_from_file_location(f"uzi_migration_{step.version}", step.path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    up = getattr(module, "up", None)
    if not callable(up):
        raise MigrationError(f"{step.path.name} defines no up(cursor)")
    up(cursor)


def apply(db, folder=RECORD_MIGRATIONS) -> List[str]:
    """Apply the steps `db` has not had, in order. Returns the versions applied.

    `db` is a `RecordDatabase` or a `StageDatabase`: anything whose `connection()`
    lends a psycopg connection with dict rows in autocommit. A step that fails is
    rolled back and stops the run; the steps before it stay applied.
    """
    wanted = steps(folder)
    applied: List[str] = []
    with db.connection() as connection:
        # The pool's statement_timeout (120 s) would cancel a long step, and the wait
        # for another process's lock, on every restart: start-up would be refused
        # again each time and the step could never land. A migration has no timeout;
        # the session's own is put back before the connection returns to the pool.
        previous = connection.execute(
            "SELECT current_setting('statement_timeout') AS value").fetchone()["value"]
        connection.execute("SET statement_timeout = 0")
        locked = False
        try:
            connection.execute(LOCK_SQL)
            locked = True
            connection.execute(TABLE_SQL)
            done = {
                row["version"]: row["checksum"]
                for row in connection.execute("SELECT version, checksum FROM schema_migrations").fetchall()
            }
            for step in wanted:
                recorded = done.get(step.version)
                if recorded is not None and recorded.strip() != step.checksum:
                    raise MigrationError(
                        f"Migration {step.version} ({step.path.name}) has changed since it was "
                        f"applied: checksum {step.checksum} here, {recorded.strip()} recorded. "
                        "An applied step is never edited; write a new one.")
            unknown = sorted(set(done) - {step.version for step in wanted})
            if unknown:
                logger.warning("The database has migrations this code does not know: %s "
                               "(a newer deploy applied them)", ", ".join(unknown))
            for step in wanted:
                if step.version in done:
                    continue
                started = time.monotonic()
                try:
                    with connection.transaction():
                        with connection.cursor() as cursor:
                            _run(step, cursor)
                            cursor.execute(
                                "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                                "VALUES (%s, %s, %s, CURRENT_TIMESTAMP)",
                                (step.version, step.name, step.checksum))
                except MigrationError:
                    raise
                except Exception as exc:
                    raise MigrationError(
                        f"Migration {step.version} ({step.path.name}) failed and was rolled "
                        f"back: {exc}") from exc
                applied.append(step.version)
                logger.info("Applied migration %s (%s) in %.1f s", step.version, step.path.name,
                            time.monotonic() - started)
        finally:
            _let_go(connection, previous, locked)
    return applied


def _let_go(connection, previous: str, locked: bool) -> None:
    """Give back the lock and the session's timeout, or close the connection that cannot.

    A connection that kept the lock, or the zero timeout, must not go back to the
    pool: the next deploy would wait on a lock nobody owns, or a screen's query would
    run with no limit. Closing it frees the lock (a session lock dies with its
    connection), and the pool replaces a closed connection on its next borrow.
    """
    try:
        if locked:
            connection.execute(UNLOCK_SQL)
        connection.execute("SELECT set_config('statement_timeout', %s, false)", (previous,))
    except Exception:  # noqa: BLE001 -- a dead connection took the lock with it
        logger.warning("Could not release the migration lock or restore the session's "
                       "statement timeout; closing the connection", exc_info=True)
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass


def _target(settings, prefix: str) -> Tuple[str, int, str, str]:
    return (str(getattr(settings, f"{prefix}_host") or ""), int(getattr(settings, f"{prefix}_port")),
            str(getattr(settings, f"{prefix}_name") or ""),
            str(getattr(settings, f"{prefix}_schema") or "").strip())


def apply_at_start(settings=None, folder=RECORD_MIGRATIONS) -> Dict[str, List[str]]:
    """What the API runs before its queues start: every configured database, once.

    The stage store falls back to the record database, and then there is one
    database and one run. A stage database of its own gets the same steps.
    """
    from app.config import get_settings

    settings = settings or get_settings()
    result: Dict[str, List[str]] = {}
    if not settings.record_db_host:
        return result
    from app.core.record_db import get_record_db

    result["record"] = apply(get_record_db(), folder)
    stage: Optional[Tuple[str, int, str, str]] = (
        _target(settings, "stage_db") if settings.stage_db_host else None)
    if stage is not None and stage != _target(settings, "record_db"):
        from app.core.stage_db import get_stage_db

        result["stage"] = apply(get_stage_db(), folder)
    return result

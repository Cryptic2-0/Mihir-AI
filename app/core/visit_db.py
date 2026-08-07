"""The visit database, read one column wide.

The corpus this service indexes is the selfie a field user takes when they log
a dealer visit. Those photographs live in S3 and the links to them live in one
column of one table -- `dealerhistory.selfieimage_s3`. Until now the links
reached the pipeline by way of a CSV export (`test data/Visit images 1.csv`);
this module is the direct connection that replaces it, so a run indexes what
the database holds *now* rather than what somebody exported in July.

**One column, and only one.** The same row carries `latitude`, `longitude`,
`dealer_id`, `post_user` and `entry_timestamp`, and none of them are selected.
That is a deliberate boundary, not an oversight: the pipeline's job is to read
the picture, and everything it needs is in the picture.

Two of those columns are *named*, in ORDER BY and in WHERE: `db_order_column`
so that "the latest 20 images" means something and so a run can be narrowed to
a date window, and `db_user_column` so it can be narrowed to one field user.
Naming a column in a predicate is not the same as selecting it -- the caller
supplies the value and the database answers with links, so neither column's
contents ever cross into this process. The boundary that matters is what comes
back, and what comes back is still one column of URLs.

**Read-only by construction, at three layers.** The account holds `SELECT` on
this one table and nothing else, so a write cannot succeed even if one were
attempted. Only SELECT statements are built here. And the table and column
names, which cannot be passed as query parameters, are matched against
`_IDENTIFIER` before being interpolated -- so a name from configuration cannot
carry SQL with it.

The connection is opened per call and closed again. A run fetches its whole
work list in one query at the start and then spends minutes in Gemini and
Pinecone; a connection held open across that would be dropped by the server's
`wait_timeout` long before it was next used.
"""
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, List, Optional, Tuple

from app.config import get_settings

logger = logging.getLogger(__name__)

__all__ = [
    "VisitDatabaseError",
    "VisitDatabase",
    "window_date",
    "get_visit_db",
    "reset_visit_db",
]


class VisitDatabaseError(RuntimeError):
    """The visit database could not be read."""


# Table and column names are interpolated into SQL because MySQL will not take
# an identifier as a bound parameter. Anything that is not a bare identifier is
# refused rather than quoted, so there is no escaping to get wrong.
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")


def _identifier(value: Optional[str], field: str) -> str:
    if not value or not _IDENTIFIER.match(value):
        raise VisitDatabaseError(
            f"{field} must be a bare SQL identifier (letters, digits, underscore); got {value!r}"
        )
    return value


def window_date(value, field: str) -> date:
    """One end of the window, as a date.

    Parsed here rather than passed through as a string so a typo is a 400 from
    the caller's own request instead of a window that silently matches nothing.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise VisitDatabaseError(f"{field} must be a date as YYYY-MM-DD; got {value!r}") from None


class VisitDatabase:
    """Reads selfie URLs out of the visit table. Nothing else, in either direction."""

    def __init__(self, settings=None):
        self.settings = settings or get_settings()
        if not self.settings.db_host:
            raise VisitDatabaseError(
                "DB_HOST is not set, so there is no visit database to read. "
                "Set DB_HOST/DB_USER/DB_PASSWORD/DB_NAME in .env."
            )
        self.table = _identifier(self.settings.db_table, "DB_TABLE")
        self.url_column = _identifier(self.settings.db_url_column, "DB_URL_COLUMN")
        self.order_column = _identifier(self.settings.db_order_column, "DB_ORDER_COLUMN")
        self.user_column = _identifier(self.settings.db_user_column, "DB_USER_COLUMN")
        self.database = _identifier(self.settings.db_name, "DB_NAME")

    # --- the window ----------------------------------------------------------

    def _window(
        self,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        post_user: Optional[str] = None,
    ) -> Tuple[str, List[Any]]:
        """The WHERE clause and its bound parameters.

        Every value is bound, never interpolated; only the column names are
        interpolated, and those were matched against `_IDENTIFIER` at
        construction. So a `post_user` of `' OR 1=1 --` is a user id that
        matches nothing, which is the correct answer to it.

        `date_to` is compared with `<` against the day *after* the one asked
        for, so a window given as two dates includes both of them whether the
        order column is a DATE or a DATETIME. `BETWEEN` on a DATETIME silently
        drops everything after midnight on the closing day, which for a table
        of timestamps means losing almost all of it.
        """
        clauses = [f"`{self.url_column}` IS NOT NULL", f"`{self.url_column}` <> ''"]
        params: List[Any] = []

        if date_from:
            clauses.append(f"`{self.order_column}` >= %s")
            params.append(window_date(date_from, "date_from"))
        if date_to:
            clauses.append(f"`{self.order_column}` < %s")
            params.append(window_date(date_to, "date_to") + timedelta(days=1))
        if post_user is not None and str(post_user).strip():
            clauses.append(f"`{self.user_column}` = %s")
            params.append(str(post_user).strip())

        return " AND ".join(clauses), params

    # --- connection ----------------------------------------------------------

    def _connect(self):
        """A fresh connection. Imported here so the driver is only a dependency
        of the code paths that actually talk to the database."""
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover - environment problem
            raise VisitDatabaseError(
                "PyMySQL is not installed; `pip install -r requirements.txt`"
            ) from exc

        settings = self.settings
        try:
            return pymysql.connect(
                host=settings.db_host,
                port=int(settings.db_port),
                user=settings.db_user,
                password=settings.db_password,
                database=self.database,
                connect_timeout=int(settings.db_connect_timeout),
                # Separate from the connect timeout and much larger on purpose:
                # reaching the host takes milliseconds, but COUNT(*) over 3.3M
                # rows does not, and a read timeout tuned for the handshake
                # would abort it.
                read_timeout=int(settings.db_read_timeout),
                charset="utf8mb4",
            )
        except Exception as exc:
            raise VisitDatabaseError(
                f"Could not connect to {settings.db_host}:{settings.db_port}/{self.database}: {exc}"
            ) from exc

    # --- reads ---------------------------------------------------------------

    def latest_urls(
        self,
        limit: int,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        post_user: Optional[str] = None,
    ) -> List[str]:
        """The `limit` most recent non-empty selfie links, newest first.

        The three optional arguments narrow which rows are eligible, not how
        many come back: `limit` still counts rows after the window is applied.

        Duplicates are dropped in order of first appearance, so the same
        photograph linked twice is ingested once. That makes the returned list
        shorter than `limit` rather than padding it out with an extra query:
        "the latest 20 rows" and "20 distinct pictures" are different requests,
        and silently turning one into the other would misreport what was read.
        """
        if limit <= 0:
            return []

        where, params = self._window(date_from, date_to, post_user)
        sql = (
            f"SELECT `{self.url_column}` FROM `{self.table}` "
            f"WHERE {where} "
            f"ORDER BY `{self.order_column}` DESC "
            f"LIMIT %s"
        )
        rows = self._select(sql, tuple(params) + (int(limit),))

        urls: List[str] = []
        seen = set()
        for row in rows:
            url = (row[0] or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            urls.append(url)

        dropped = len(rows) - len(urls)
        if dropped:
            logger.info("Dropped %d duplicate link(s) from the latest %d rows", dropped, len(rows))
        return urls

    def count(
        self,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        post_user: Optional[str] = None,
    ) -> int:
        """How many rows hold a link at all -- the size of the ingestable corpus.

        With a window, how many hold one *inside it*: the number the Ingest
        screen puts next to "links matching this window", which is what the
        cost estimate underneath it is multiplied by.
        """
        where, params = self._window(date_from, date_to, post_user)
        sql = f"SELECT COUNT(*) FROM `{self.table}` WHERE {where}"
        rows = self._select(sql, tuple(params))
        return int(rows[0][0]) if rows else 0

    def _select(self, sql: str, params) -> List[tuple]:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                return list(cursor.fetchall())
        except Exception as exc:
            raise VisitDatabaseError(f"Query failed: {exc}") from exc
        finally:
            try:
                connection.close()
            except Exception:  # pragma: no cover - closing a dead socket
                pass


_visit_db: Optional[VisitDatabase] = None


def get_visit_db() -> VisitDatabase:
    global _visit_db
    if _visit_db is None:
        _visit_db = VisitDatabase()
    return _visit_db


def reset_visit_db() -> None:
    """Drop the cached handle. Used by tests and on config change."""
    global _visit_db
    _visit_db = None

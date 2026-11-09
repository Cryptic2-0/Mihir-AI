"""The visit database: the selfie links, and the visits they belong to.

The corpus this service indexes is the selfie a field user takes when they log
a dealer visit. Those photographs live in S3 and the links to them live in one
column of one table -- `dealerhistory.selfieimage_s3`. Until now the links
reached the pipeline by way of a CSV export (`test data/Visit images 1.csv`);
this module is the direct connection that replaces it, so a run indexes what
the database holds *now* rather than what somebody exported in July.

**Ingestion still reads one column, and only one.** `latest_urls` selects
`selfieimage_s3` and nothing else. The pipeline's job is to read the picture,
and everything it needs is in the picture.

**A match reads the whole visit.** `details_for_urls` is the second read, and it
exists because a similarity score on its own is not a finding. Two photographs
scoring 0.97 is either the same visit photographed once and logged twice, or one
photograph reused across two visits three weeks and forty kilometres apart --
and those are a filing error and a fraud respectively. The row already holds
what separates them: `date`, `entry_timestamp`, `latitude`, `longitude`,
`dealer_id`, `post_user` and `location`. So the match asks for them, keyed by
the link it already has.

It is a read of the same table by the same SELECT-only account, and it is
bounded twice over. `db_detail_max_urls` caps the IN list, so no one request can
turn into an unbounded clause; and every answer is cached, because
`selfieimage_s3` carries no index and each lookup is therefore a ~4s full scan of
somebody else's production MySQL. A visit row is written once and does not
change, so scanning the table again for the same link is pure waste -- and it is
waste paid in load on a database that is not ours. Nothing is written back, in
either direction.

**Read-only by construction, at three layers.** The account holds `SELECT` on
this one table and nothing else, so a write cannot succeed even if one were
attempted. Only SELECT statements are built here. And the table and column
names, which cannot be passed as query parameters, are matched against
`_IDENTIFIER` before being interpolated -- so a name from configuration cannot
carry SQL with it.

Connections come from a small pool and go back to it after each query. A new
one costs a TCP handshake and a MySQL login, and a screen used to pay that four
to nine times. A query borrows for its own duration only, so a run that spends
minutes in Gemini between queries never holds one -- and a connection that sat
idle is pinged before it is reused, and one that is old is replaced, so the
server's `wait_timeout` cannot hand a caller a dead socket.
"""
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import get_settings
from app.core import query_count
from app.core.db_guard import LiveTargetRefused, crm_refusal
from app.core.db_pool import ConnectionPool

logger = logging.getLogger(__name__)

__all__ = [
    "VisitDatabaseError",
    "VisitDatabase",
    "VisitDetail",
    "DealerOption",
    "DealerProfile",
    "DealerType",
    "MASTER_PROFILE_COLUMNS",
    "declared_running_sites",
    "median_fix",
    "parse_remarks",
    "window_date",
    "get_visit_db",
    "reset_visit_db",
]


class VisitDatabaseError(RuntimeError):
    """The visit database could not be read."""


class VisitTargetRefused(LiveTargetRefused, VisitDatabaseError):
    """`db_guard` refused the CRM under pytest. Still a `VisitDatabaseError`."""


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


def _to_float(value: Any) -> Optional[float]:
    """A coordinate as a number, or None.

    `latitude` and `longitude` are `varchar(25)` in this table, so every one of
    them arrives as text and some of them are not numbers at all -- blank, "0",
    "null", whatever the handset wrote when it had no fix. A row that will not
    parse has no location, which is a fact about the visit and not an error.
    """
    if value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    # 0,0 is in the Gulf of Guinea. It is what a device with no fix writes, and
    # taken literally it puts thousands of Indian site visits on one spot off
    # west Africa -- every pair of them a few metres apart.
    if number == 0.0:
        return None
    return number


def _to_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# --- the remarks column ------------------------------------------------------
#
# `dealerhistory.remarks` is not prose. The CRM app writes a form's answers into
# it as HTML wrapping `Key(Value)` pairs:
#
#   <b>Discussion:&nbsp;</b>No Of Running Sites(3), Others Discussion(Quality
#   Rate Services ...), Probable Date Of Activation(24-09-2026)<br>
#   <b>Action Plan:&nbsp;</b>Others Plan(follow up)
#
# Measured over the 20,000 most recent visits that carry a selfie, 37 distinct
# keys appear. Two matter to this service and both are *reported* figures a field
# user typed, which is what makes them worth reading: they can be set against
# what the photographs show.
#
#   No Of Running Sites(N)   5,562 rows -- how many sites the account has going
#   Progress Stage(...)      5,423 rows -- Visited, Order Placed, KYC Done,
#                            Converted. This is the SALES funnel, not
#                            construction. Never confuse the two: a site at
#                            `Progress Stage(Converted)` has sold steel, not
#                            finished a roof.
_HTML_TAG = re.compile(r"<[^>]+>")
_REMARK_PAIR = re.compile(r"([A-Za-z][A-Za-z0-9 /&'\.\-]{2,60}?)\(([^()]{0,200})\)")


def parse_remarks(remarks: Optional[str]) -> Dict[str, str]:
    """The `Key(Value)` pairs in one visit's remarks, keys as written.

    Tags are stripped and `&nbsp;` folded to a space before matching, because
    the keys sit immediately after a `</b>` and would otherwise carry it. A key
    written twice keeps the first value: the form does not repeat a field, so a
    repeat is a user typing a bracket inside free text, and the earlier pair is
    the one the form wrote.

    Returns an empty dict for prose, for blank, and for a remark whose brackets
    do not pair up. Nothing here raises -- this is one optional column of a
    row that is already being read for something else.
    """
    if not remarks:
        return {}
    text = _HTML_TAG.sub(" ", str(remarks)).replace("&nbsp;", " ")
    found: Dict[str, str] = {}
    for key, value in _REMARK_PAIR.findall(text):
        name = " ".join(key.split())
        if name and name not in found:
            found[name] = " ".join(value.split())
    return found


def declared_running_sites(remarks: Optional[str]) -> Optional[int]:
    """`No Of Running Sites(3)` as the number 3, or None if it was not asked.

    None and 0 are different answers and both occur: the field is absent on
    three visits in four, and a user who answered `0` said the account has no
    site running. Values are written `3` and also `04`, so the leading zero is
    parsed rather than matched.
    """
    value = parse_remarks(remarks).get("No Of Running Sites")
    if value is None:
        return None
    number = _to_int(value)
    return number if number is not None and number >= 0 else None


def median_fix(details: Iterable["VisitDetail"]) -> Optional[Tuple[float, float]]:
    """The middle of a dealer's visits, as (latitude, longitude), or None.

    The median of each coordinate, taken independently -- not the mean, and the
    difference is the whole reason this function exists. A dealer's visits are
    logged by handsets, and a handset with a poor fix writes a coordinate tens
    of kilometres out. One of those drags a mean across the district and the
    circle drawn around it contains nothing; the median ignores it, and keeps
    ignoring it until half the fixes are wrong.

    Taken per axis rather than as a geometric median: this is a centre for a
    radius of a few hundred metres over visits to one shop, where the two
    coincide to well inside the radius, and the geometric median is an iterative
    solve for no gain at that scale.

    None when no visit carries a usable fix, which is a real state -- a dealer
    whose visits were all logged without GPS has no location to search around,
    and inventing one would draw a circle in the Gulf of Guinea.
    """
    fixes = [(d.latitude, d.longitude) for d in details if d.has_fix]
    if not fixes:
        return None
    latitudes = sorted(float(lat) for lat, _ in fixes)
    longitudes = sorted(float(lon) for _, lon in fixes)
    return _median(latitudes), _median(longitudes)


def _median(values: List[float]) -> float:
    """The middle of a sorted list; the mean of the middle two when even."""
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2.0


@dataclass
class VisitDetail:
    """The visit a selfie link belongs to.

    One row of `dealerhistory`, narrowed to the columns that say *when and where*
    -- which is what turns a similarity score into a finding. Every field is
    optional because every one of them is optional in the source: a visit logged
    without a GPS fix is a real row, and reporting it as an error rather than as
    a visit with no location would drop it from the answer.
    """

    source_url: str
    visit_date: Optional[str] = None
    entry_timestamp: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    dealer_id: Optional[str] = None
    post_user: Optional[str] = None
    location: Optional[str] = None
    # --- filled in only by the queries that ask for them ---------------------
    #
    # They default to None so every existing construction of this class -- the
    # area search, every test fixture -- is unchanged. A None here means "this
    # row was read by a query that did not ask for the column", which is why
    # `selfie_status` is not defaulted to 0: 0 is a real value of that column
    # and means Pending.
    #
    # `dh_id` is filled by BOTH `site_visits` and `details_for_urls`: the
    # progress reader needs it to tell two visits filed on one date apart, and
    # the intake record keeps it as the link back to the CRM row. The other
    # three are read by the progress reader and by nothing else.
    dh_id: Optional[int] = None
    visit_call: Optional[str] = None
    selfie_status: Optional[int] = None
    remarks: Optional[str] = None

    @property
    def has_fix(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def selfie_rejected(self) -> bool:
        """Whether a reviewer in the CRM has already thrown this selfie out.

        `selfie_status` is documented in the column comment as 1-approved,
        2-Rejected, 0-Pending, and 677,912 of the 3.17M rows are Rejected. That
        is the CRM's own judgement on the photograph, made by a person, and it
        is a better reason to keep an image out of a progress reading than
        anything this service could infer -- so `site_progress` gives a
        rejected selfie no weight.
        """
        return self.selfie_status == 2

    @property
    def declared_running_sites(self) -> Optional[int]:
        """`No Of Running Sites(N)` off this visit's remarks, or None."""
        return declared_running_sites(self.remarks)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_url": self.source_url,
            "visit_date": self.visit_date,
            "entry_timestamp": self.entry_timestamp,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "dealer_id": self.dealer_id,
            "post_user": self.post_user,
            "location": self.location,
        }


@dataclass
class FieldUser:
    """One field employee: who they are, and how much they have filed.

    `emp_id` is `dealerhistory.post_user`, which is the only identity a visit
    carries. Everything else is from `employee_tbl` and is therefore optional --
    an id that has logged visits but has no employee row is a real case, and the
    visits still belong to somebody.

    `visits` and the two dates are filled by `users_matching` and by
    `field_users`, which count over the indexed `post_user` column; they are 0
    and None on an object built from the employee table alone.
    """

    emp_id: int
    name: Optional[str] = None
    code: Optional[str] = None
    active: Optional[bool] = None
    visits: int = 0
    first_visit: Optional[str] = None
    last_visit: Optional[str] = None

    @property
    def label(self) -> str:
        """What to call them on screen. A NAME, never a number, and never empty.

        `emp_code` is the second choice because it is still a person's name --
        `Ajhar_Tanbir` -- rather than an id. Only when the CRM has neither does
        this say so in words: an employee number on screen is a thing a reviewer
        has to go and look up, which is the whole reason these screens resolve
        names at all.
        """
        return self.name or self.code or "name not on record"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "emp_id": self.emp_id,
            "name": self.name,
            "code": self.code,
            "active": self.active,
            "label": self.label,
            "visits": self.visits,
            "first_visit": self.first_visit,
            "last_visit": self.last_visit,
        }


@dataclass
class DealerType:
    """One row of `account_type_tbl`: what a dealer *is*, and how many are it.

    Dealer, Sub Dealer, Mason/Contractor, IHB Owner, Petty Contractor, Engineer,
    Distributor. Not `dealer_master.dealer_type`, which is the account's
    standing -- Active, Dormant, Rejected -- rather than its kind.
    """

    account_type_id: int
    account_title: str
    short_name: Optional[str] = None
    dealers: int = 0


@dataclass
class DealerOption:
    """One dealer of a chosen type, offered as something to search around."""

    dealer_id: str
    dealer_name: Optional[str] = None
    dealer_code: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dealer_id": self.dealer_id,
            "dealer_name": self.dealer_name,
            "dealer_code": self.dealer_code,
        }


# The `dealer_master` columns the progress and brand readers need beyond the
# four already configurable as DB_MASTER_*. They are literals rather than
# settings on purpose, and the reason is worth stating: a setting exists so a
# deployment against a differently-named column can be made to work, and there
# is exactly one of this database. Twelve settings nobody will ever change are
# twelve more ways for a typo to become a runtime SQL error. They still go
# through `_identifier` before being interpolated, so the guard that makes the
# configurable names safe covers these too.
#
# `latitude`/`longitude` here are the dealer's *registered* position -- where
# the account says it is -- which is a different fact from the handset fix on a
# visit. 318,642 of 565,689 rows carry one. For an IHB OWNER, the largest
# account type at 351,080 rows, that registered position is the house being
# built, which is the closest thing this database has to a site address.
MASTER_PROFILE_COLUMNS: Tuple[str, ...] = (
    "dealer_type",
    "latitude",
    "longitude",
    "location",
    "area",
    "city",
    "pin_no",
    "state_id",
    "region",
    "other_brand",
    "steel_req",
    "d_status",
)


@dataclass
class DealerProfile:
    """What `dealer_master` says about one account.

    The half of a site's identity that `dealerhistory` cannot supply. Two fields
    earn their place beyond the name:

      * `account_type_id` -- 10 is IHB OWNER, 4 is Mason/Contractor, 1 is
        Dealer. It is what says whether a construction timeline is even the
        right question: an IHB owner is one house being built, a mason works
        many sites at once, and a dealer is a shop.
      * `other_brand` -- the brand a field user recorded that this account says
        it carries: 1,535 rows of `TATA`, 831 of `Kamdhenu`. It is a *declared*
        answer, and setting it against the brands read off the photographs is a
        comparison neither source can make alone.
    """

    dealer_id: str
    dealer_name: Optional[str] = None
    dealer_code: Optional[str] = None
    account_type_id: Optional[int] = None
    account_title: Optional[str] = None
    dealer_type: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location: Optional[str] = None
    area: Optional[str] = None
    city: Optional[str] = None
    pin_no: Optional[str] = None
    state_id: Optional[int] = None
    region: Optional[int] = None
    other_brand: Optional[str] = None
    steel_req: Optional[str] = None
    d_status: Optional[int] = None

    @property
    def has_fix(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def deleted(self) -> bool:
        """`d_status` is documented 0 = not deleted, 1 = deleted."""
        return self.d_status == 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dealer_id": self.dealer_id,
            "dealer_name": self.dealer_name,
            "dealer_code": self.dealer_code,
            "account_type_id": self.account_type_id,
            "account_title": self.account_title,
            "dealer_type": self.dealer_type,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "location": self.location,
            "area": self.area,
            "city": self.city,
            "pin_no": self.pin_no,
            "state_id": self.state_id,
            "region": self.region,
            "other_brand": self.other_brand,
            "steel_req": self.steel_req,
            "deleted": self.deleted,
        }


class VisitDatabase:
    """Reads the visit table. Never writes it, by construction."""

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
        self.lat_column = _identifier(self.settings.db_lat_column, "DB_LAT_COLUMN")
        self.lon_column = _identifier(self.settings.db_lon_column, "DB_LON_COLUMN")
        self.date_column = _identifier(self.settings.db_date_column, "DB_DATE_COLUMN")
        self.dealer_column = _identifier(self.settings.db_dealer_column, "DB_DEALER_COLUMN")
        self.location_column = _identifier(self.settings.db_location_column, "DB_LOCATION_COLUMN")
        self.database = _identifier(self.settings.db_name, "DB_NAME")
        self.master_table = _identifier(self.settings.db_master_table, "DB_MASTER_TABLE")
        self.master_dealer_column = _identifier(
            self.settings.db_master_dealer_column, "DB_MASTER_DEALER_COLUMN"
        )
        self.master_name_column = _identifier(
            self.settings.db_master_name_column, "DB_MASTER_NAME_COLUMN"
        )
        self.master_code_column = _identifier(
            self.settings.db_master_code_column, "DB_MASTER_CODE_COLUMN"
        )
        self.master_account_type_column = _identifier(
            self.settings.db_master_account_type_column, "DB_MASTER_ACCOUNT_TYPE_COLUMN"
        )
        self.account_type_table = _identifier(
            self.settings.db_account_type_table, "DB_ACCOUNT_TYPE_TABLE"
        )
        self.account_type_id_column = _identifier(
            self.settings.db_account_type_id_column, "DB_ACCOUNT_TYPE_ID_COLUMN"
        )
        self.account_type_title_column = _identifier(
            self.settings.db_account_type_title_column, "DB_ACCOUNT_TYPE_TITLE_COLUMN"
        )
        self.account_type_short_column = _identifier(
            self.settings.db_account_type_short_column, "DB_ACCOUNT_TYPE_SHORT_COLUMN"
        )
        # Who `post_user` IS. That column is an `employee_tbl.emp_id`, verified:
        # 747 of the 748 distinct ids that have logged a visit since the June
        # 2025 floor resolve to a row there, and the one that does not is an id
        # with no employee record -- which is why every read of this table is a
        # LEFT JOIN and a missing name is rendered as the bare id rather than
        # dropping the visits.
        #
        # Defaulted rather than required, like the floor-estimate tables: an
        # install without this grant loses the names on one screen and reads
        # every other route perfectly well.
        self.employee_table = _identifier(
            self.settings.db_employee_table,
            "DB_EMPLOYEE_TABLE",
        )
        self.employee_id_column = _identifier(
            self.settings.db_employee_id_column,
            "DB_EMPLOYEE_ID_COLUMN",
        )
        self.employee_name_column = _identifier(
            self.settings.db_employee_name_column,
            "DB_EMPLOYEE_NAME_COLUMN",
        )
        self.employee_code_column = _identifier(
            self.settings.db_employee_code_column,
            "DB_EMPLOYEE_CODE_COLUMN",
        )
        # The three tables behind the floor estimate. See `floor_estimates_for`.
        # Defaulted rather than required: an install with no IHB projects reads
        # every other route here perfectly well, and a missing floor estimate
        # costs a reading its "of N" and nothing else.
        self.project_table = _identifier(
            self.settings.db_project_table,
            "DB_PROJECT_TABLE",
        )
        self.project_account_table = _identifier(
            self.settings.db_project_account_table,
            "DB_PROJECT_ACCOUNT_TABLE",
        )
        self.construction_stage_table = _identifier(
            self.settings.db_construction_stage_table,
            "DB_CONSTRUCTION_STAGE_TABLE",
        )
        # Parsed at construction rather than per query, so a malformed
        # DB_MIN_DATE is a startup failure and not a window that quietly
        # matches everything.
        floor = str(self.settings.db_min_date or "").strip()
        self.min_date: Optional[date] = window_date(floor, "DB_MIN_DATE") if floor else None
        # The only kind of account this service reads. 0 reads every kind. See
        # `_kind` below, and `ACCOUNT_TYPE_ID` in app/config.py for why it is
        # enforced at each door rather than once at the top.
        self.account_kind: int = int(self.settings.account_type_id or 0)
        # The CRM's stage vocabulary, read once. Ten static rows that two of its
        # own columns point at -- see `construction_stages`.
        self._stages: Optional[Dict[int, Dict[str, Any]]] = None
        # link -> the visit, or None for "asked, and there is no row". Insertion
        # ordered, so eviction is oldest-first. See `details_for_urls`.
        self._cache: "OrderedDict[str, Optional[VisitDetail]]" = OrderedDict()
        # The pool, the record pool's shape plus an age limit: one older than
        # `visit_db_pool_max_age_s` is replaced before the server's wait_timeout
        # can close it under a caller. See app/core/db_pool.py.
        size = max(1, int(self.settings.visit_db_pool_size or 1))
        timeout = max(1, int(self.settings.db_connect_timeout))
        max_age = float(self.settings.visit_db_pool_max_age_s)
        self._pool = ConnectionPool(
            lambda: self._connect(), size,
            max_idle_s=float(self.settings.visit_db_pool_idle_ping_s),
            max_age_s=max_age if max_age > 0 else None,
            is_alive=_pinged,
            exhausted=lambda: VisitDatabaseError(
                f"No CRM connection came free within {timeout}s (pool size "
                f"{size}). Every connection is in use."
            ),
            wait_s=timeout, clock=lambda: self._clock(),
        )
        self._clock = time.monotonic

    # --- the window ----------------------------------------------------------

    def _floor(self, alias: str = "") -> Tuple[List[str], List[Any]]:
        """The clause that keeps every selection at or after `DB_MIN_DATE`.

        Held in one place and added by each of the reads below, so a new read
        cannot forget it: the floor is a property of what this service is
        allowed to look at, not of the ingest window that happens to name a
        date. `dealerhistory` reaches back to 2022 and those rows are a
        different corpus -- other handsets, other app versions, and links S3
        no longer serves -- so they are excluded in SQL rather than left to
        whoever fills in a date field.

        Two clauses: when the row was filed, and the visit's own date. The
        filing time alone stopped holding on 2026-10-13, when the stage CRM
        rewrote `entry_timestamp` to that afternoon on rows filed back to 2023;
        684,697 older visits then passed it. A visit with no date is outside.

        `details_for_urls` deliberately does not use it. That one is a lookup
        of links already chosen; filtering it would strip the date and distance
        off a match rather than narrow anything.
        """
        if self.min_date is None:
            return [], []
        prefix = f"{alias}." if alias else ""
        return (
            [f"{prefix}`{self.order_column}` >= %s", f"{prefix}`{self.date_column}` >= %s"],
            [self.min_date, self.min_date],
        )

    def _kind(self, alias: str = "") -> Tuple[List[str], List[Any]]:
        """The clause that keeps every selection to one kind of account.

        `ACCOUNT_TYPE_ID`, 10 being IHB OWNER. Held in one place and added by
        each read below so a new one cannot forget it -- the same argument
        `_floor` makes, and for a stronger reason: the floor keeps out old rows,
        this keeps out photographs the service has decided are not its business,
        and one forgotten door lets them all back in.

        An `EXISTS` against `dealer_master`, not a JOIN: the master's key is
        unique so a join could not duplicate rows, but `EXISTS` says what is
        meant -- narrow these rows, do not fetch anything from over there --
        and it lets the planner stop at the first match. `dealerhistory.
        dealer_id` is indexed and `dealer_master.dealer_id` is the primary key,
        so this is a lookup per candidate row rather than a scan.

        A visit whose account has no `dealer_master` row is excluded. Its kind
        cannot be established, and the filter would otherwise leak exactly where
        the data is worst -- see `ACCOUNT_TYPE_ID` in app/config.py.
        """
        if self.account_kind <= 0:
            return [], []
        # **The outer column MUST be qualified.** `dealer_master` has a
        # `dealer_id` of its own, so a bare `dealer_id` inside this subquery
        # resolves to the INNER table's -- the condition becomes
        # `k.dealer_id = k.dealer_id`, which is true for every row, and the
        # EXISTS passes the whole table through while looking like a filter.
        # Measured: it returned all 819,356 visits and every account kind.
        # Falling back to the table name rather than to "" is what stops that.
        outer = alias or self.table
        return (
            [
                f"EXISTS (SELECT 1 FROM `{self.master_table}` k "
                f"WHERE k.`{self.master_dealer_column}` = `{outer}`.`{self.dealer_column}` "
                f"AND k.`{self.master_account_type_column}` = %s)"
            ],
            [self.account_kind],
        )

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

        `DB_MIN_DATE` is the floor under all of it. A `date_from` below it is
        *raised* to it rather than refused, because the reviewer asked for
        "everything from here" and the honest answer is everything this service
        looks at from here; a `date_to` below it leaves a window that matches
        nothing, which is also the truth.
        """
        clauses = [f"`{self.url_column}` IS NOT NULL", f"`{self.url_column}` <> ''"]
        params: List[Any] = []

        start = window_date(date_from, "date_from") if date_from else None
        if self.min_date is not None and (start is None or start < self.min_date):
            start = self.min_date
        if start is not None:
            clauses.append(f"`{self.order_column}` >= %s")
            params.append(start)
        if date_to:
            clauses.append(f"`{self.order_column}` < %s")
            params.append(window_date(date_to, "date_to") + timedelta(days=1))
        if post_user is not None and str(post_user).strip():
            clauses.append(f"`{self.user_column}` = %s")
            params.append(str(post_user).strip())

        # Last, so the cheap equality and range tests narrow the row set before
        # the per-row lookup into `dealer_master` runs.
        kind_clauses, kind_params = self._kind()
        clauses += kind_clauses
        params += kind_params

        return " AND ".join(clauses), params

    # --- connection ----------------------------------------------------------

    def _connect(self):
        """A fresh connection. Imported here so the driver is only a dependency
        of the code paths that actually talk to the database."""
        refusal = crm_refusal()
        if refusal:
            raise VisitTargetRefused(refusal)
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
                # Off, the first SELECT opens a REPEATABLE READ transaction that
                # nothing here ends, and a pooled connection kept reading that
                # snapshot until `visit_db_pool_max_age_s` replaced it: a re-filed
                # visit's new photo stayed invisible for up to ten minutes.
                autocommit=True,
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

    def details_for_urls(self, urls: Iterable[str]) -> Dict[str, VisitDetail]:
        """The visit behind each link, keyed by the link.

        One `IN (...)` rather than one query per URL: a match asks about its
        query link and every candidate at once, and against a remote MySQL the
        round trip dominates -- twenty-one lookups would be twenty-one of them
        for one screen.

        **Cached, and that is not an optimisation.** `selfieimage_s3` carries no
        index, so this query is a full scan of 3.3M rows -- about four seconds,
        and four seconds of load on the CRM's production MySQL, which is not our
        database to hammer. Uncached, every press of the button on the Match
        screen would scan the table again to re-read rows that have not changed:
        a visit is written once when the field user logs it, and the date and
        coordinates of a visit that happened last March are not going to move.
        So a link is looked up once per process and remembered, and a screen
        being worked through candidate by candidate scans once rather than once
        per click.

        A miss is remembered too, as `None`. "This link has no row in
        `dealerhistory`" is a stable answer as well, and not caching it would
        mean every ingested-from-elsewhere image re-scanned the table forever --
        which is the expensive case, not the cheap one.

        Keyed by the *exact* string given, which is the same notion of "one link"
        the URL log is keyed by and `_same_link` compares on, so all three agree
        about what a duplicate URL is.

        The list of links still to be *fetched* is capped at
        `db_detail_max_urls`. Beyond that the extra ones are dropped rather than
        the query refused: the distance is supporting evidence on a screen that
        is already showing the match, and losing it on candidate 65 is not a
        reason to fail the request.
        """
        wanted: List[str] = []
        answer: Dict[str, VisitDetail] = {}
        seen = set()
        for url in urls:
            link = (url or "").strip()
            if not link or link in seen:
                continue
            seen.add(link)
            if link in self._cache:
                cached = self._cache[link]
                if cached is not None:
                    answer[link] = cached
                continue
            wanted.append(link)

        # Our own location index first: it holds these same fields for every
        # visit the area search may return, found by an indexed link in
        # milliseconds. Only the links it does not hold -- an older visit, one
        # with no fix, another kind of account -- are scanned for on the CRM.
        if wanted:
            from app.core.visit_index import details_for_links

            held = details_for_links(wanted)
            for link, detail in held.items():
                self._remember(link, detail)
                answer[link] = detail
            wanted = [link for link in wanted if link not in held]

        cap = int(self.settings.db_detail_max_urls)
        if cap > 0 and len(wanted) > cap:
            logger.info(
                "Looking up %d of %d uncached link(s) in %s; DB_DETAIL_MAX_URLS is %d",
                cap, len(wanted), self.table, cap,
            )
            wanted = wanted[:cap]
        if not wanted:
            return answer

        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
            # The row's own key. Selected here and not only by `site_visits`
            # because the intake record keeps it as the link back to the CRM
            # row, and `_visit_identity` reads it off exactly this lookup --
            # left out, that read is a `getattr` on a field this query never
            # filled, so it was silently None on every check.
            #
            # A literal rather than a configured identifier, like the one in
            # `site_visits`: `dh_id` is the primary key of `dealerhistory` and
            # is not one of the columns the deployment gets to rename.
            "dh_id",
        )
        selected = ", ".join(f"`{name}`" for name in columns)
        placeholders = ", ".join(["%s"] * len(wanted))
        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE `{self.url_column}` IN ({placeholders})"
        )
        rows = self._select(sql, tuple(wanted))

        found: Dict[str, VisitDetail] = {}
        for row in rows:
            link = _to_text(row[0])
            if not link:
                continue
            detail = VisitDetail(
                source_url=link,
                visit_date=_to_text(row[1]),
                entry_timestamp=_to_text(row[2]),
                latitude=_to_float(row[3]),
                longitude=_to_float(row[4]),
                dealer_id=_to_text(row[5]),
                post_user=_to_text(row[6]),
                location=_to_text(row[7]),
                dh_id=_to_int(row[8]),
            )
            # The same link can appear on more than one visit row. Whichever has
            # a fix wins, because a distance is the thing being asked for and a
            # row without one answers nothing; otherwise the first is kept, so
            # the result does not depend on the order the server returned.
            existing = found.get(link)
            if existing is None or (detail.has_fix and not existing.has_fix):
                found[link] = detail

        # Every link that was asked for, including the ones with no row -- see the
        # docstring on why a miss is worth remembering.
        for link in wanted:
            self._remember(link, found.get(link))
        answer.update(found)
        return answer

    def fixes_for_dealer(self, dealer_id: str, limit: int = 0) -> List[VisitDetail]:
        """Every visit logged against one dealer that carries a link.

        The first half of the area search: a dealer number is not a place, and
        this is what turns it into one -- the visits filed under it, each with
        whatever coordinates the handset recorded. `median_fix` below reduces
        them to a centre.

        `dealer_id` is unindexed in `dealerhistory` exactly as `selfieimage_s3`
        is, so this is another full scan of 3.3M rows -- one per area search,
        taken once at the start, which is the same bargain `details_for_urls`
        strikes. It is paid whether or not the caller typed in coordinates: a
        centre is only half of what this returns, and the other half is the
        dealer's own photographs, which are what the area is scored against and
        which nothing else can supply.

        Rows with no usable fix come back too. They are visits, they count
        towards "how many has this dealer had", and dropping them here would
        make the centre look better attested than it is; `has_fix` separates
        them and `median_fix` ignores them.
        """
        wanted = str(dealer_id or "").strip()
        if not wanted:
            raise VisitDatabaseError("Supply a dealer number")

        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
        )
        selected = ", ".join(f"`{name}`" for name in columns)
        floor_clauses, floor_params = self._floor()
        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE `{self.dealer_column}` = %s "
            f"AND `{self.url_column}` IS NOT NULL AND `{self.url_column}` <> ''"
            + "".join(f" AND {clause}" for clause in floor_clauses)
            + f" ORDER BY `{self.order_column}` DESC"
        )
        params: Tuple[Any, ...] = (wanted, *floor_params)
        if limit and int(limit) > 0:
            sql += " LIMIT %s"
            params = params + (int(limit),)
        return self._details(self._select(sql, params))

    # --- one person's or one dealer's history --------------------------------
    #
    # Both subjects are looked up on an INDEXED column, which is what makes this
    # screen affordable at all. `SHOW INDEX FROM dealerhistory` lists indexes on
    # `post_user` and on `dealer_id`, and EXPLAIN confirms both are used: a
    # lookup by either reads its own rows rather than scanning the table. That
    # is the opposite of `selfieimage_s3`, which carries no index and costs a
    # ~4s scan per link -- so nothing here may be keyed by a URL.

    def users_matching(self, query: str, limit: int = 50) -> List["FieldUser"]:
        """Field employees a search box's text refers to, by ID or by NAME.

        **Which one is decided by the text, not by matching both** -- the rule
        `dealers_matching` learned the hard way: a box that tried both returned,
        for "33", people whose id does not contain 33 at all, because the digits
        turned up inside somebody's name. All digits is an id and is matched as a
        prefix; anything else is a name and is matched anywhere inside it.

        Counted per person over `post_user`, so the list can be ordered by who
        has filed the most and a reviewer starts with the people who have
        actually been out. The count respects `DB_MIN_DATE`: it is how many
        visits this service will look at, not how many exist.

        The employee table is 4,135 rows -- a name search over it is trivial next
        to the 566,934-row master scan `dealers_matching` accepts.
        """
        text = str(query or "").strip()
        if not text:
            return []

        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if text.isdigit():
            clause = f"CAST(e.`{self.employee_id_column}` AS CHAR) LIKE %s"
            pattern = f"{escaped}%"
        else:
            clause = f"e.`{self.employee_name_column}` LIKE %s"
            pattern = f"%{escaped}%"

        floor_clauses, floor_params = self._floor("d")
        # A correlated count rather than a GROUP BY join: the employee side is
        # the small table and the subquery runs once per candidate name against
        # an index, where a join would build a 3.3M-row intermediate and group
        # it.
        counted = (
            f"(SELECT COUNT(*) FROM `{self.table}` d "
            f"WHERE d.`{self.user_column}` = e.`{self.employee_id_column}`"
            + "".join(f" AND {clause}" for clause in floor_clauses)
            + ")"
        )
        sql = (
            f"SELECT e.`{self.employee_id_column}`, e.`{self.employee_name_column}`, "
            f"e.`{self.employee_code_column}`, {counted} AS visits "
            f"FROM `{self.employee_table}` e WHERE {clause} "
            f"ORDER BY visits DESC, e.`{self.employee_name_column}` ASC LIMIT %s"
        )
        # Bound in the order the placeholders appear in the statement TEXT,
        # which is the only order the driver knows: the counting subquery sits
        # in the SELECT list, so the floor's parameters come before the WHERE
        # clause's pattern.
        params = [*floor_params, pattern, max(1, int(limit))]

        found: List[FieldUser] = []
        for row in self._select(sql, tuple(params)):
            emp_id = _to_int(row[0])
            if emp_id is None:
                continue
            found.append(
                FieldUser(
                    emp_id=emp_id,
                    name=_to_text(row[1]),
                    code=_to_text(row[2]),
                    visits=int(row[3] or 0),
                )
            )
        return found

    def field_user(self, emp_id: int) -> Optional["FieldUser"]:
        """One field employee, with their visit count and their first and last.

        Returns a `FieldUser` even when the employee table has no row for the
        id, provided the id has filed a visit: the visits are real and belong to
        somebody, and refusing to open the page would hide them. None only when
        there is neither an employee row nor a single visit.
        """
        wanted = _to_int(emp_id)
        if wanted is None:
            raise VisitDatabaseError("Supply a numeric field-employee id")

        floor_clauses, floor_params = self._floor()
        row = self._select(
            f"SELECT COUNT(*), MIN(`{self.date_column}`), MAX(`{self.date_column}`) "
            f"FROM `{self.table}` WHERE `{self.user_column}` = %s"
            + "".join(f" AND {clause}" for clause in floor_clauses),
            (wanted, *floor_params),
        )
        visits = int(row[0][0] or 0) if row else 0
        first = _to_text(row[0][1]) if row else None
        last = _to_text(row[0][2]) if row else None

        named = self._select(
            f"SELECT `{self.employee_name_column}`, `{self.employee_code_column}`, `active` "
            f"FROM `{self.employee_table}` WHERE `{self.employee_id_column}` = %s LIMIT 1",
            (wanted,),
        )
        if not named and not visits:
            return None
        name = _to_text(named[0][0]) if named else None
        code = _to_text(named[0][1]) if named else None
        active = bool(named[0][2]) if named and named[0][2] is not None else None
        return FieldUser(
            emp_id=wanted, name=name, code=code, active=active,
            visits=visits, first_visit=first, last_visit=last,
        )

    def visits_for_user(
        self,
        emp_id: int,
        limit: int = 50,
        offset: int = 0,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        **narrow: Any,
    ) -> List[VisitDetail]:
        """One field employee's visits, newest first, one page at a time.

        Every visit, not only the ones carrying a photograph: a person who filed
        forty visits and a photograph on three of them is exactly what somebody
        opens this screen to see, and filtering to rows with a link would hide
        it. `VisitDetail.source_url` is empty on those rows.

        `narrow` is the screen's filters -- see `_narrow`.
        """
        wanted = _to_int(emp_id)
        if wanted is None:
            raise VisitDatabaseError("Supply a numeric field-employee id")
        return self._page(
            f"`{self.user_column}` = %s", [wanted], limit, offset, date_from, date_to,
            **narrow,
        )

    def visits_for_dealer(
        self,
        dealer_id: str,
        limit: int = 50,
        offset: int = 0,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        **narrow: Any,
    ) -> List[VisitDetail]:
        """One dealer's visits, newest first, one page at a time.

        The paged sibling of `fixes_for_dealer`, which answers a different
        question -- that one wants every fix at once to find a centre, this one
        wants a screenful in date order. Both read the same indexed column.
        """
        wanted = str(dealer_id or "").strip()
        if not wanted:
            raise VisitDatabaseError("Supply a dealer number")
        return self._page(
            f"`{self.dealer_column}` = %s", [wanted], limit, offset, date_from, date_to,
            **narrow,
        )

    # --- the breakdown behind the rail and the month strip --------------------
    #
    # Three reads, all bounded by the SAME indexed subject column the history
    # itself is keyed on, so none of them is a scan of 3.3M rows. They answer
    # the two questions the page asks that one page of visits cannot: which
    # counterparts this subject deals with and how much, and when the filing
    # happened. Both are aggregates over the subject's WHOLE filing, which is
    # why they cannot be computed in the browser from the fifty rows on screen.

    def visits_by_counterpart(
        self,
        *,
        emp_id: Optional[int] = None,
        dealer_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 500,
    ) -> List[Tuple[str, int]]:
        """Visits per counterpart, largest first. `(counterpart_id, visits)`.

        The other axis of whichever subject was asked for: for a field employee
        the DEALERS they filed against, and for a dealer the PEOPLE who filed.
        One `GROUP BY` under an indexed equality, so the work is proportional to
        the subject's own filing rather than to the table.

        Not `dealers_visited`, which answers "which ones" for a name search and
        deliberately carries no counts. This one is the rail.
        """
        subject, params, other = self._axes(emp_id, dealer_id)
        window, window_params = self._history_window(date_from, date_to)
        rows = self._select(
            f"SELECT `{other}`, COUNT(*) AS filed FROM `{self.table}` "
            f"WHERE {' AND '.join([subject] + window)} "
            f"GROUP BY `{other}` ORDER BY filed DESC LIMIT %s",
            tuple(params + window_params + [max(1, int(limit))]),
        )
        out: List[Tuple[str, int]] = []
        for row in rows:
            key = _to_text(row[0])
            if key:
                out.append((key, int(row[1] or 0)))
        return out

    def visits_by_month(
        self,
        *,
        emp_id: Optional[int] = None,
        dealer_id: Optional[str] = None,
        counterpart: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> List[Tuple[str, int]]:
        """Visits per calendar month, oldest first. `("YYYY-MM", visits)`.

        `YEAR()` and `MONTH()` rather than `DATE_FORMAT`: the format string would
        carry a literal `%`, which the driver reads as a placeholder marker in a
        parameterised statement, and the doubling that fixes it is the kind of
        detail that survives one edit and not the next.

        Months with no filing at all are NOT returned -- a month the subject did
        not work is absent, not zero -- and the caller fills the gaps, because
        only the caller knows which range the strip is meant to span.
        """
        subject, params, other = self._axes(emp_id, dealer_id)
        clauses, params = [subject], list(params)
        # One counterpart's months rather than the subject's. The rail beside the
        # strip is NOT narrowed the same way -- a rail that shrank to the one row
        # that was clicked could not be clicked out of again.
        chosen = str(counterpart or "").strip()
        if chosen:
            clauses.append(f"`{other}` = %s")
            params.append(_to_int(chosen) if other == self.user_column else chosen)
        window, window_params = self._history_window(date_from, date_to)
        column = f"`{self.order_column}`"
        rows = self._select(
            f"SELECT YEAR({column}) AS y, MONTH({column}) AS m, COUNT(*) AS filed "
            f"FROM `{self.table}` WHERE {' AND '.join(clauses + window)} "
            f"GROUP BY y, m ORDER BY y, m",
            tuple(params + window_params),
        )
        out: List[Tuple[str, int]] = []
        for row in rows:
            year, month = _to_int(row[0]), _to_int(row[1])
            if year and month:
                out.append((f"{year:04d}-{month:02d}", int(row[2] or 0)))
        return out

    def placement_of_urls(
        self,
        urls: Iterable[str],
        *,
        emp_id: Optional[int] = None,
        dealer_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> Dict[str, Tuple[Optional[str], Optional[str]]]:
        """Where each of these photographs was filed: `url -> (counterpart, month)`.

        **This is the only honest way to attribute one of our findings to a
        dealer.** `image_intake.dealer_id` is whatever the caller passed, and of
        1,008 rows carrying both a dealer and a `dh_id`, 558 name a different
        dealer than the photograph's own visit -- see `history.coverage_for`.
        Grouping our own refusals by that column would put another account's
        findings on this rail.

        `selfieimage_s3` carries no index, so this is a scan -- but it is a scan
        of the SUBJECT's rows, bounded by the indexed equality in front of it,
        which is a few thousand rows rather than 3.3 million. The same bargain
        `_narrow(urls=...)` already makes for "only what we examined".
        """
        wanted = [str(one) for one in urls if one]
        if not wanted:
            return {}
        subject, params, other = self._axes(emp_id, dealer_id)
        # The SAME window the counts beside these findings were taken under. A
        # placement read under a wider one would attribute a finding to a dealer
        # whose visit total on the rail does not include it.
        window, window_params = self._history_window(date_from, date_to)
        marks = ", ".join(["%s"] * len(wanted))
        column = f"`{self.order_column}`"
        rows = self._select(
            f"SELECT `{self.url_column}`, `{other}`, YEAR({column}), MONTH({column}) "
            f"FROM `{self.table}` "
            f"WHERE {' AND '.join([subject] + window)} "
            f"AND `{self.url_column}` IN ({marks})",
            tuple(params + window_params + wanted),
        )
        out: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        for row in rows:
            link = _to_text(row[0])
            if not link:
                continue
            year, month = _to_int(row[2]), _to_int(row[3])
            out[link] = (
                _to_text(row[1]),
                f"{year:04d}-{month:02d}" if year and month else None,
            )
        return out

    def _axes(
        self, emp_id: Optional[int], dealer_id: Optional[str]
    ) -> Tuple[str, List[Any], str]:
        """The subject clause, its parameters, and the column of the OTHER axis.

        One place, because the three reads above would otherwise each decide for
        themselves which column is the subject and which is the counterpart --
        and a read that got that backwards would answer confidently with the
        wrong axis rather than fail.
        """
        if emp_id is not None:
            wanted = _to_int(emp_id)
            if wanted is None:
                raise VisitDatabaseError("Supply a numeric field-employee id")
            return f"`{self.user_column}` = %s", [wanted], self.dealer_column
        number = str(dealer_id or "").strip()
        if not number:
            raise VisitDatabaseError("Supply a field-employee id or a dealer number")
        return f"`{self.dealer_column}` = %s", [number], self.user_column

    def user_names(self, emp_ids: Iterable[Any]) -> Dict[str, str]:
        """Names for a page's worth of `post_user` ids. One indexed lookup.

        The sibling of `dealer_names`, and it exists for the same reason: every
        record this service writes stores the bare id, so a screen that wants to
        show a person's NAME would otherwise ask once per row.

        An id with no employee row is absent from the answer rather than mapped
        to a placeholder -- the caller decides what to draw for it, and the one
        such id in the corpus is a real case rather than an error.
        """
        wanted: List[int] = []
        for one in emp_ids:
            number = _to_int(one)
            if number is not None and number not in wanted:
                wanted.append(number)
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        found: Dict[str, str] = {}
        # The code is asked for as well as the name, and used when the name is
        # blank. All 4,135 employee rows carry a name today, so this changes
        # nothing observable -- it is here because a row whose name is empty
        # would otherwise be dropped from the answer and be indistinguishable
        # from an id with no row at all, and the screen would say "name not on
        # record" about somebody the CRM can perfectly well identify.
        for row in self._select(
            f"SELECT `{self.employee_id_column}`, `{self.employee_name_column}`, "
            f"`{self.employee_code_column}` "
            f"FROM `{self.employee_table}` WHERE `{self.employee_id_column}` IN ({marks})",
            tuple(wanted),
        ):
            number = _to_text(row[0])
            name = _to_text(row[1]) or _to_text(row[2])
            if number and name:
                found[number] = name
        return found

    def project_names(self, project_ids: Iterable[Any]) -> Dict[str, str]:
        """Names for a page's worth of CRM project ids. One primary-key lookup.

        **The name lives in `ihb_name`, not `project_name`.** `project_name` is
        empty on every row checked -- the 31 projects this service holds a floor
        reading for all have it blank -- while `ihb_name` carries what a person
        would call the site: `SHYAMALI MANDAL`, `MALLU JI STADIUM NAWADA`. So
        `project_name` is preferred where it is filled and `ihb_name` is what
        actually answers.

        `project_id` is the primary key of `recomend_project_tbl`, so this is an
        indexed read of 382,189 rows rather than a scan.
        """
        wanted: List[int] = []
        for one in project_ids:
            number = _to_int(one)
            if number is not None and number not in wanted:
                wanted.append(number)
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        found: Dict[str, str] = {}
        for row in self._select(
            f"SELECT `project_id`, `project_name`, `ihb_name` "
            f"FROM `{self.project_table}` WHERE `project_id` IN ({marks})",
            tuple(wanted),
        ):
            number = _to_text(row[0])
            name = _to_text(row[1]) or _to_text(row[2])
            if number and name:
                found[number] = name
        return found

    def construction_stages(self) -> Dict[int, Dict[str, Any]]:
        """`stages_construction_tbl`, the CRM's own stage vocabulary, by id.

        Ten rows, static, read once per process. Two columns of this service
        already point at it -- `recomend_project_tbl.total_floor` and
        `proCurrentStatus` -- and both stored the id and showed the number.

        **`status = 1` means the CRM has retired that stage.** All four retired
        rows are the ones that name an actual construction stage:

            1  Foundation      retired
            2  Brickwork       retired
            3  Shuttering      retired
            8  Roof Casting    retired

        and every LIVE row is a floor count wearing a stage's name:

            4  Ground Floor        1 Floor[G]        floor 1
            5  1st Floor (G+1)     2 Floors[G+1]     floor 2
            6  2nd Floor (G+2)     3 Floors[G+2]     floor 3
            7  3rd Floor (G+3)     4 Floors[G+3]     floor 4
            9  4th Floor (G+4)     5 Floors[G+4]     floor 5
           10  5th Floor (G+5)     6 Floors[G+5]     floor 6

        That is worth knowing before reading a declaration: a field employee who
        picks id 7 has said "the build is at its 3rd floor, so four floors", not
        "the stage is 3rd Floor". `floor` is the count on the row and is what
        `floor_estimate_candidates` already resolves `total_floor` through.

        `redundant` is on every entry so a caller can say "the CRM has retired
        this answer" rather than drawing a stage nobody may choose any more.
        """
        if self._stages is None:
            found: Dict[int, Dict[str, Any]] = {}
            for row in self._select(
                f"SELECT `id`, `stages`, `stages_name`, `stages_name_app`, `floor`, `status` "
                f"FROM `{self.construction_stage_table}` ORDER BY `id`",
                (),
            ):
                key = _to_int(row[0])
                if key is None:
                    continue
                found[key] = {
                    "id": key,
                    # `stages_name` is the fuller of the two -- "1st Floor (G+1)"
                    # against "1st Floor" -- and is what a person reads.
                    "stage": _to_text(row[2]) or _to_text(row[1]) or "",
                    "short": _to_text(row[1]) or "",
                    "app_label": _to_text(row[3]) or "",
                    "floors": _to_int(row[4]),
                    "redundant": bool(_to_int(row[5])),
                }
            self._stages = found
        return dict(self._stages)

    def construction_stage(self, stage_id: Any) -> Optional[Dict[str, Any]]:
        """One row of the CRM's stage vocabulary, or None for an id it has lost.

        None is a real answer: `proCurrentStatus` is a number typed against a
        table that has been edited, so an id with no row is a declaration whose
        meaning the CRM itself can no longer supply.
        """
        key = _to_int(stage_id)
        if key is None:
            return None
        return self.construction_stages().get(key)

    def project_sites(self, project_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """What the IHB project creation says a site IS: its area and its floors.

        The two numbers the TMT requirement is worked out from -- see
        `app/core/tmt.py`. One primary-key read for a whole page.

        **The plot area is `areaSQFT`.** `plot_size` and `builtuparea` look like
        the column and are empty on every one of the 31 projects this service
        holds a floor reading for; `areaSQFT` is filled on 30 of them and carries
        the figures a person would recognise (1,200, 1,500, 2,200, 6,500).

        **The floor count is the JOIN, not `total_floor`.** That column is a
        foreign key into `stages_construction_tbl` whose value set is exactly
        that table's id set, and `noofFloor` is not the count either -- 93,120
        rows carry `total_floor = 4` (one floor) beside `noofFloor = 4`. The
        joined `floor` is the count, which is what `floor_estimate_candidates`
        already resolves and what `floors_estimated` means everywhere else here.
        """
        wanted: List[int] = []
        for one in project_ids:
            number = _to_int(one)
            if number is not None and number not in wanted:
                wanted.append(number)
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        found: Dict[str, Dict[str, Any]] = {}
        for row in self._select(
            f"SELECT p.`project_id`, p.`project_name`, p.`ihb_name`, p.`areaSQFT`, "
            f"       s.`floor`, p.`total_floor`, p.`steel_reqrd` "
            f"FROM `{self.project_table}` p "
            f"LEFT JOIN `{self.construction_stage_table}` s ON s.`id` = p.`total_floor` "
            f"WHERE p.`project_id` IN ({marks})",
            tuple(wanted),
        ):
            number = _to_text(row[0])
            if not number:
                continue
            found[number] = {
                "project_id": _to_int(row[0]),
                "name": _to_text(row[1]) or _to_text(row[2]) or "",
                "area_sqft": _to_float(row[3]),
                "floors_estimated": _to_int(row[4]),
                "total_floor_raw": _to_int(row[5]),
                # The CRM's OWN steel figure, carried through untouched and
                # never used in a calculation. It does not agree with the
                # specification's arithmetic -- project 371817 reads 4,112 kg
                # against 33 MT for its 2,200 sq ft and 5 floors -- so whatever
                # it counts, it is not this. Reported so the difference can be
                # looked at rather than discovered later.
                "crm_steel_kg": _to_float(row[6]),
            }
        return found

    def projects_of_dealers(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """The CRM project behind each account, keyed by dealer number.

        Two indexed reads for a whole page: `rec_project_account_tbl` is indexed
        on `account_id`, and the names come back through `project_names` on the
        primary key.

        **One project per account, measured** -- every one of the 33 accounts
        found in the map for a 60-account sample had exactly one. Where an
        account somehow has several the newest wins and `projects` says how many
        there are, so a screen can say "1 of 3" rather than quietly pick one.

        An account absent from the map is absent from the answer. That is the
        ordinary case rather than an error: 27 of those 60 are dealers and
        masons with no IHB project at all, and a screen must show them nothing
        rather than an empty project.
        """
        wanted: List[str] = []
        for one in dealer_ids:
            text = str(one or "").strip()
            if text and text not in wanted:
                wanted.append(text)
        if not wanted:
            return {}

        marks = ", ".join(["%s"] * len(wanted))
        by_account: Dict[str, List[int]] = {}
        for row in self._select(
            f"SELECT `account_id`, `project_id` FROM `{self.project_account_table}` "
            f"WHERE `account_id` IN ({marks}) ORDER BY `project_id` DESC",
            tuple(wanted),
        ):
            account = _to_text(row[0])
            project = _to_int(row[1])
            if account and project is not None:
                by_account.setdefault(account, []).append(project)
        if not by_account:
            return {}

        names = self.project_names(
            [group[0] for group in by_account.values() if group]
        )
        answer: Dict[str, Dict[str, Any]] = {}
        for account, projects in by_account.items():
            newest = projects[0]
            answer[account] = {
                "project_id": newest,
                "name": names.get(str(newest)) or "",
                "projects": len(projects),
            }
        return answer

    def dealers_visited(
        self,
        *,
        emp_id: Optional[int] = None,
        dealer_id: Optional[str] = None,
        limit: int = 2000,
    ) -> List[str]:
        """The distinct dealers one subject has actually visited.

        The cheap half of searching a history by dealer NAME. Matching a name in
        the master table costs a scan of 566,934 rows -- measured at 37 seconds,
        which is not a search box -- while this is a lookup on the indexed
        subject column, and `dealer_names` then resolves the few hundred numbers
        it returns through an indexed `IN (...)`.

        It also asks the better question. "Every dealer in the country whose name
        contains NITU" is not what somebody typing into a history wants; "the
        ones THIS person visited" is.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if emp_id is not None:
            clauses.append(f"`{self.user_column}` = %s")
            params.append(_to_int(emp_id))
        if dealer_id is not None:
            clauses.append(f"`{self.dealer_column}` = %s")
            params.append(str(dealer_id).strip())
        if not clauses:
            raise VisitDatabaseError("Supply a field-employee id or a dealer number")
        floor_clauses, floor_params = self._floor()
        rows = self._select(
            f"SELECT DISTINCT `{self.dealer_column}` FROM `{self.table}` "
            f"WHERE {' AND '.join(clauses + floor_clauses)} LIMIT %s",
            tuple(params + floor_params + [max(1, int(limit))]),
        )
        return [text for text in (_to_text(row[0]) for row in rows) if text]

    def visit_count(
        self,
        *,
        emp_id: Optional[int] = None,
        dealer_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        **narrow: Any,
    ) -> int:
        """How many visits match, for the pager. The same clauses as the page.

        Built from the same `_narrow` as `_page` on purpose: a count that applied
        fewer filters than the rows would page somebody into empty screens, which
        is the classic way a filtered list breaks.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if emp_id is not None:
            clauses.append(f"`{self.user_column}` = %s")
            params.append(_to_int(emp_id))
        if dealer_id is not None:
            clauses.append(f"`{self.dealer_column}` = %s")
            params.append(str(dealer_id).strip())
        if not clauses:
            raise VisitDatabaseError("Supply a field-employee id or a dealer number")

        window, window_params = self._history_window(date_from, date_to)
        extra, extra_params = self._narrow(**narrow)
        sql = (
            f"SELECT COUNT(*) FROM `{self.table}` "
            f"WHERE {' AND '.join(clauses + window + extra)}"
        )
        rows = self._select(sql, tuple(params + window_params + extra_params))
        return int(rows[0][0] or 0) if rows else 0

    def _narrow(
        self,
        text: Optional[str] = None,
        dealer_ids: Optional[Iterable[str]] = None,
        post_users: Optional[Iterable[Any]] = None,
        has_photo: Optional[bool] = None,
        urls: Optional[Iterable[str]] = None,
        without_urls: bool = False,
    ) -> Tuple[List[str], List[Any]]:
        """The screen's filters as SQL, on top of the subject and the window.

        `text` follows the one-field-one-meaning rule the searches here already
        follow: all digits is a DEALER NUMBER matched as a prefix, and anything
        else is a NAME, resolved to dealer numbers by the caller and passed as
        `dealer_ids`. A box that tried both returned, for "33", rows whose dealer
        number does not contain 33 -- the digits were in somebody's name.

        **Not the location column.** That was the obvious place to match text and
        it is dead: `location` is empty or the literal `NA` on every one of the
        4,066 rows in the sample checked, so a location search would have matched
        nothing on any input and looked like a broken filter.

        `has_photo` is free: the link column is on every row already.

        **`urls` is not free and is the one filter here that costs anything.**
        `selfieimage_s3` carries no index, so restricting by it is a scan of the
        subject's rows -- which is bounded by the indexed subject clause, so it
        is a scan of a few thousand rows and not of 3.3 million. That is what
        makes "only what we examined" affordable at all, and why it is expressed
        as one bounded `IN (...)` rather than a lookup per link. `without_urls`
        inverts it for "only what we have never looked at".

        An EMPTY `urls` list is meaningful and is not ignored: with
        `without_urls` false it means "we hold nothing for this subject", whose
        honest answer is no rows.
        """
        clauses: List[str] = []
        params: List[Any] = []

        wanted = str(text or "").strip()
        if wanted and wanted.isdigit():
            escaped = wanted.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(f"CAST(`{self.dealer_column}` AS CHAR) LIKE %s")
            params.append(f"{escaped}%")

        if dealer_ids is not None:
            listed = [str(one).strip() for one in dealer_ids if str(one).strip()]
            if not listed:
                # A name that matches no dealer matches no visit. Said in SQL
                # rather than by returning early, so the count and the page agree.
                clauses.append("1 = 0")
            else:
                marks = ", ".join(["%s"] * len(listed))
                clauses.append(f"`{self.dealer_column}` IN ({marks})")
                params.extend(listed)

        if post_users is not None:
            # The mirror of `dealer_ids`, for a dealer's history narrowed to one
            # of the people who file against it. Exact, never a prefix: an
            # employee id is a whole number and "33" must not also mean 331.
            people = [_to_int(one) for one in post_users]
            people = [one for one in people if one is not None]
            if not people:
                clauses.append("1 = 0")
            else:
                marks = ", ".join(["%s"] * len(people))
                clauses.append(f"`{self.user_column}` IN ({marks})")
                params.extend(people)

        if has_photo is True:
            clauses.append(f"`{self.url_column}` IS NOT NULL")
            clauses.append(f"`{self.url_column}` <> ''")
        elif has_photo is False:
            clauses.append(f"(`{self.url_column}` IS NULL OR `{self.url_column}` = '')")

        if urls is not None:
            listed = [str(one) for one in urls if one]
            if not listed:
                # "Only what we examined" with nothing examined is no rows;
                # "only what we have not" with nothing examined is everything.
                if not without_urls:
                    clauses.append("1 = 0")
            else:
                marks = ", ".join(["%s"] * len(listed))
                verb = "NOT IN" if without_urls else "IN"
                clauses.append(f"`{self.url_column}` {verb} ({marks})")
                params.extend(listed)

        return clauses, params

    def _history_window(
        self, date_from: Optional[str], date_to: Optional[str]
    ) -> Tuple[List[str], List[Any]]:
        """The date window for a history read.

        Not `_window`: that one also requires a link and applies the account-kind
        narrowing through `dealer_master`, both of which are wrong here. A visit
        with no photograph is still this person's visit, and the subject is
        already one id -- re-checking what kind of account it is would drop a
        person's visits to accounts this service does not index, which is a
        silent hole in exactly the history somebody is auditing.
        """
        clauses, params = self._floor()
        start = window_date(date_from, "date_from") if date_from else None
        if start is not None:
            if self.min_date is not None and start < self.min_date:
                start = self.min_date
            clauses.append(f"`{self.order_column}` >= %s")
            params.append(start)
        if date_to:
            clauses.append(f"`{self.order_column}` < %s")
            params.append(window_date(date_to, "date_to") + timedelta(days=1))
        return clauses, params

    def _page(
        self,
        subject: str,
        subject_params: List[Any],
        limit: int,
        offset: int,
        date_from: Optional[str],
        date_to: Optional[str],
        **narrow: Any,
    ) -> List[VisitDetail]:
        """One page of visits for a subject clause. Shared by both histories."""
        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
            "dh_id",
        )
        selected = ", ".join(f"`{name}`" for name in columns)
        window, window_params = self._history_window(date_from, date_to)
        extra, extra_params = self._narrow(**narrow)
        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE {' AND '.join([subject] + window + extra)} "
            f"ORDER BY `{self.order_column}` DESC, `dh_id` DESC "
            f"LIMIT %s OFFSET %s"
        )
        params = (
            *subject_params, *window_params, *extra_params,
            max(1, min(int(limit or 50), 200)), max(0, int(offset or 0)),
        )
        found: List[VisitDetail] = []
        for row in self._select(sql, params):
            detail = VisitDetail(
                source_url=_to_text(row[0]) or "",
                visit_date=_to_text(row[1]),
                entry_timestamp=_to_text(row[2]),
                latitude=_to_float(row[3]),
                longitude=_to_float(row[4]),
                dealer_id=_to_text(row[5]),
                post_user=_to_text(row[6]),
                location=_to_text(row[7]),
                dh_id=_to_int(row[8]),
            )
            found.append(detail)
        return found

    def visits_in_box(
        self,
        min_lat: float,
        max_lat: float,
        min_lon: float,
        max_lon: float,
        limit: int = 0,
    ) -> List[VisitDetail]:
        """Every visit whose fix falls inside a latitude/longitude box.

        **The CAST is not optional.** `latitude` and `longitude` are
        `varchar(25)` in this table, so `latitude BETWEEN 22.4 AND 22.7` is a
        *string* comparison -- under which '8.9' is greater than '22.1' and a
        box across a digit boundary silently returns the wrong rows. Casting to
        `DECIMAL` compares the numbers, which is what a bounding box means.

        The cost of that is an unindexed scan, and it would be one anyway:
        neither column is indexed, and even if they were, a function on the
        column would not use it. One ~4s scan per search, and the box is what
        keeps the *result* small -- a 500m box over India returns a handful of
        rows out of 3.3M, and it is those the caller then measures exactly.

        A row whose coordinates are not numbers casts to 0 rather than raising,
        which puts it at 0,0 in the Gulf of Guinea -- outside any box this
        service is asked about, so it drops out on its own. `_to_float` refuses
        0,0 a second time when the row is read back.
        """
        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
        )
        selected = ", ".join(f"`{name}`" for name in columns)
        floor_clauses, floor_params = self._floor()
        kind_clauses, kind_params = self._kind()
        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE `{self.url_column}` IS NOT NULL AND `{self.url_column}` <> '' "
            f"AND CAST(`{self.lat_column}` AS DECIMAL(12,8)) BETWEEN %s AND %s "
            f"AND CAST(`{self.lon_column}` AS DECIMAL(12,8)) BETWEEN %s AND %s"
            + "".join(f" AND {clause}" for clause in floor_clauses + kind_clauses)
        )
        params: Tuple[Any, ...] = (
            float(min_lat), float(max_lat), float(min_lon), float(max_lon),
            *floor_params, *kind_params,
        )
        if limit and int(limit) > 0:
            sql += f" ORDER BY `{self.order_column}` DESC LIMIT %s"
            params = params + (int(limit),)
        return self._details(self._select(sql, params))

    # --- what the visit location index is built from --------------------------
    #
    # `visits_in_box` above is a scan of the whole table on every search --
    # measured at 1.97 s over a warm connection on 2026-10-13 -- because the two
    # coordinate columns are text and unindexed. `app/core/visit_index.py` keeps
    # our own indexed copy of the visits that search may return, and these two
    # reads are what fill it. They narrow exactly as `visits_in_box` does: a
    # photograph link, the date floor and the account kind.

    def _eligible(self) -> Tuple[str, List[Any]]:
        floor_clauses, floor_params = self._floor()
        kind_clauses, kind_params = self._kind()
        where = (
            f"`{self.url_column}` IS NOT NULL AND `{self.url_column}` <> ''"
            + "".join(f" AND {clause}" for clause in floor_clauses + kind_clauses)
        )
        return where, [*floor_params, *kind_params]

    def eligible_bounds(self) -> Tuple[Optional[int], Optional[int]]:
        """`(first eligible dh_id, newest dh_id in the table)`.

        The range the index has to cover. The first is found by a scan -- about
        five seconds, once per build -- and the second off the primary key.
        """
        where, params = self._eligible()
        rows = self._select(
            f"SELECT (SELECT MIN(`dh_id`) FROM `{self.table}` WHERE {where}), "
            f"(SELECT MAX(`dh_id`) FROM `{self.table}`)",
            tuple(params),
        )
        if not rows:
            return None, None
        return _to_int(rows[0][0]), _to_int(rows[0][1])

    def newest_dh_id(self) -> Optional[int]:
        """The newest `dh_id` in the table, off the primary key."""
        rows = self._select(f"SELECT MAX(`dh_id`) FROM `{self.table}`", ())
        return _to_int(rows[0][0]) if rows else None

    def eligible_between(self, after_dh_id: int, upto_dh_id: int) -> List[VisitDetail]:
        """The eligible visits with `after_dh_id < dh_id <= upto_dh_id`, in order.

        A range read on the primary key, so a chunk costs what its rows cost and
        never a scan. A visit with no usable position is left out: it can never
        be inside a circle.
        """
        columns = (
            self.url_column, self.date_column, self.order_column, self.lat_column,
            self.lon_column, self.dealer_column, self.user_column, self.location_column,
        )
        selected = ", ".join(f"`{name}`" for name in columns)
        where, params = self._eligible()
        rows = self._select(
            f"SELECT `dh_id`, {selected} FROM `{self.table}` "
            f"WHERE `dh_id` > %s AND `dh_id` <= %s AND {where} ORDER BY `dh_id`",
            (int(after_dh_id), int(upto_dh_id), *params),
        )
        found: List[VisitDetail] = []
        for row in rows:
            link = _to_text(row[1])
            visit = VisitDetail(
                source_url=link or "",
                visit_date=_to_text(row[2]),
                entry_timestamp=_to_text(row[3]),
                latitude=_to_float(row[4]),
                longitude=_to_float(row[5]),
                dealer_id=_to_text(row[6]),
                post_user=_to_text(row[7]),
                location=_to_text(row[8]),
                dh_id=_to_int(row[0]),
            )
            if link and visit.dh_id is not None and visit.has_fix:
                found.append(visit)
        return found

    # --- the visits of one site ----------------------------------------------

    def links_by_user(self, post_user: Any, limit: int = 5000) -> List[str]:
        """Every photo link one field employee filed, newest first.

        For the verdict's `same_user` bucket (`candidates._by_user`), which scores
        these against the upload: the employee filing a visit is the one most
        likely to reuse a picture of their own. Within the floor and on accounts
        of this service's kind, like every read here -- so none of the photos it
        picks is one the account filter would drop afterwards. `post_user` is
        indexed on `dealerhistory`, so this is a lookup and not a scan.
        """
        wanted = _to_int(post_user)
        if wanted is None:
            return []
        clauses = [f"`{self.user_column}` = %s", f"`{self.url_column}` <> ''"]
        params: List[Any] = [wanted]
        floor_clauses, floor_params = self._floor()
        kind_clauses, kind_params = self._kind()
        clauses += floor_clauses + kind_clauses
        params += floor_params + kind_params
        rows = self._select(
            f"SELECT `{self.url_column}` FROM `{self.table}` WHERE {' AND '.join(clauses)} "
            f"ORDER BY `dh_id` DESC LIMIT %s",
            (*params, max(1, int(limit))),
        )
        return [link for link in (_to_text(row[0]) for row in rows) if link]

    def site_visits(
        self,
        dealer_id: str,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 0,
    ) -> List["VisitDetail"]:
        """One account's visits, with the four columns a progress reading needs.

        `fixes_for_dealer` above answers the area search and reads eight
        columns; this reads twelve, and the extra four are the ones that decide
        whether a photograph should count towards what a site looks like:

          * `selfie_status` -- the CRM's own review of the photograph. 2 is
            Rejected, and 677,912 rows are. A reviewer already looked at that
            picture and threw it out; reading it as evidence of a roof would be
            overruling a person with a vision model.
          * `remarks` -- the visit form's answers, including
            `No Of Running Sites(N)`, which is how many sites the account says
            it has going. A *declared* number, to set beside the photographs.
          * `dh_id` -- the row's own key, so two visits filed on one date with
            one link are still two visits.
          * `visit_call` -- 2,855,092 rows are `Visit`, 242,882 are `Call`, and
            169,940 are `Account Created`. A phone call has no site photograph
            worth reading, and this is what lets the caller say so.

        Same unindexed scan as `fixes_for_dealer` -- `dealer_id` *is* indexed on
        `dealerhistory`, so this is an indexed lookup and the wider column list
        costs bytes rather than another scan. Ordered newest first, which is the
        order the timeline is built backwards from.

        Rows with no link come back. A visit logged without a selfie is still a
        visit, it still dates the account's activity, and dropping it here would
        make a site look as though nobody had been for a month.
        """
        wanted = str(dealer_id or "").strip()
        if not wanted:
            raise VisitDatabaseError("Supply a dealer number")

        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
            "dh_id",
            "visit_call",
            "selfie_status",
            "remarks",
        )
        selected = ", ".join(f"`{_identifier(name, 'column')}`" for name in columns)
        clauses = [f"`{self.dealer_column}` = %s"]
        params: List[Any] = [wanted]

        floor_clauses, floor_params = self._floor()
        clauses += floor_clauses
        params += floor_params

        # The window narrows on the same column the floor uses, so a request for
        # "this quarter" cannot reach below DB_MIN_DATE by naming an earlier
        # date -- `_window` raises a `date_from` to the floor and this does the
        # same by keeping both clauses.
        if date_from:
            start = window_date(date_from, "date_from")
            if self.min_date is not None and start < self.min_date:
                start = self.min_date
            clauses.append(f"`{self.order_column}` >= %s")
            params.append(start)
        if date_to:
            clauses.append(f"`{self.order_column}` < %s")
            params.append(window_date(date_to, "date_to") + timedelta(days=1))

        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY `{self.order_column}` DESC, `dh_id` DESC"
        )
        if limit and int(limit) > 0:
            sql += " LIMIT %s"
            params.append(int(limit))

        found: List[VisitDetail] = []
        for row in self._select(sql, tuple(params)):
            found.append(
                VisitDetail(
                    # A row with no link is kept -- see the docstring -- so the
                    # empty string stands in rather than the row being dropped.
                    source_url=_to_text(row[0]) or "",
                    visit_date=_to_text(row[1]),
                    entry_timestamp=_to_text(row[2]),
                    latitude=_to_float(row[3]),
                    longitude=_to_float(row[4]),
                    dealer_id=_to_text(row[5]),
                    post_user=_to_text(row[6]),
                    location=_to_text(row[7]),
                    dh_id=_to_int(row[8]),
                    visit_call=_to_text(row[9]),
                    selfie_status=_to_int(row[10]),
                    remarks=_to_text(row[11]),
                )
            )
        return found

    # --- watching for new rows ------------------------------------------------

    def latest_dh_id(self) -> Optional[int]:
        """The highest `dh_id` currently in the table, or None if it is empty.

        Sets a watermark before the table has ever been polled: without it,
        watching "from now on" has no *now* to start from.
        """
        row = self._select(f"SELECT MAX(`dh_id`) FROM `{self.table}`", ())
        return _to_int(row[0][0]) if row else None

    def newest_upload(self) -> Tuple[Optional[int], Optional[str]]:
        """The newest row carrying a photograph, as (dh_id, entry_timestamp).

        **How a watcher tells "nothing has been filed" from "I am broken".**
        Those two look identical from inside the poll loop -- both are an empty
        result -- and they are completely different situations: one is the CRM
        being quiet, the other is this service having lost its way. Reading when
        the source last received anything separates them, and lets a screen say
        *the CRM has filed nothing since Tuesday* instead of sitting on the word
        "idle" until somebody assumes it is stuck.

        Ordered by `dh_id` and not by `entry_timestamp`: the key is the primary
        key and the timestamp carries no index, so this is an instant read off
        the index rather than the ~4s scan `MAX(entry_timestamp)` would be. The
        two agree here because `dh_id` increases with insert order, which is the
        same assumption `new_since` is built on.
        """
        rows = self._select(
            f"SELECT `dh_id`, `{self.order_column}` FROM `{self.table}` "
            f"WHERE `{self.url_column}` IS NOT NULL AND `{self.url_column}` <> '' "
            f"ORDER BY `dh_id` DESC LIMIT 1",
            (),
        )
        if not rows:
            return None, None
        return _to_int(rows[0][0]), _to_text(rows[0][1])

    def dh_id_back(self, uploads: int) -> Optional[int]:
        """A watermark `uploads` photographs back from the newest one.

        What "catch up on the recent backlog" needs, and it is not a convenience.
        A watcher can only be in one of two states otherwise: watching from now
        -- which sees nothing at all until the next upload arrives, however long
        that is -- or walking the whole table from the beginning, which is
        millions of rows and a bill nobody agreed to. Neither is what somebody
        means by *go and look at what has come in recently*.

        Counted in **uploads** rather than in rows: only rows carrying a
        photograph are work, and offsetting by 500 raw rows on a table where a
        third of them are phone calls would hand back a watermark a third too
        far along.

        `OFFSET` on an indexed descending scan, so it walks that many index
        entries and stops -- cheap for the hundreds this is asked for, and not
        something to hand a million.
        """
        wanted = max(0, int(uploads))
        if wanted <= 0:
            return self.latest_dh_id()
        # Floored, like every read that selects visits: "N uploads ago" must not
        # reach back past `DB_MIN_DATE`, or the watcher started from the answer
        # would be pointed at visits it may not bring in.
        floor_clauses, floor_params = self._floor()
        rows = self._select(
            f"SELECT `dh_id` FROM `{self.table}` "
            f"WHERE `{self.url_column}` IS NOT NULL AND `{self.url_column}` <> ''"
            + "".join(f" AND {clause}" for clause in floor_clauses)
            + " ORDER BY `dh_id` DESC LIMIT 1 OFFSET %s",
            (*floor_params, wanted),
        )
        # Fewer photographs since the floor than were asked for: everything since
        # the floor is the backlog, and 0 is the watermark that says so --
        # `new_since` applies the floor itself, so 0 cannot reach behind it.
        return _to_int(rows[0][0]) if rows else 0

    def new_since(self, dh_id: int, limit: int = 500,
                  upto: Optional[int] = None) -> List["VisitDetail"]:
        """Every row filed after `dh_id`, oldest of the new ones first.

        `dh_id` is the table's own primary key and it *is* indexed, unlike
        `selfieimage_s3` and the coordinates -- so `WHERE dh_id > %s` is a
        range scan off the index rather than the ~4s scans the rest of this
        module has to live with, which is what makes polling this cheap enough
        to run every few seconds.

        Same twelve columns as `site_visits`. The `DB_MIN_DATE` floor IS
        applied. A row that just arrived cannot be behind it, but this walks
        forward from a watermark, and a watermark set back -- by a refill, or
        by starting the watcher from an old upload -- would otherwise hand the
        watcher visits from before the floor, every one of which it ingests.
        At the head of the table the extra clause costs nothing. Only rows
        carrying a selfie link count as an upload; a call or an
        account-created row with no photograph is not one.
        """
        columns = (
            self.url_column,
            self.date_column,
            self.order_column,
            self.lat_column,
            self.lon_column,
            self.dealer_column,
            self.user_column,
            self.location_column,
            "dh_id",
            "visit_call",
            "selfie_status",
            "remarks",
        )
        selected = ", ".join(f"`{_identifier(name, 'column')}`" for name in columns)
        # Floored. This is the auto watcher's feed -- every row it returns is
        # ingested -- so a watermark set back past `DB_MIN_DATE`, by hand or by
        # a refill, must not hand it visits from before the floor.
        floor_clauses, floor_params = self._floor()
        # `upto` closes the range for the feeder's look-back, which re-reads a
        # stretch it has already passed; the forward read leaves it open.
        ceiling = "AND `dh_id` <= %s " if upto is not None else ""
        bounds = (int(dh_id), int(upto)) if upto is not None else (int(dh_id),)
        sql = (
            f"SELECT {selected} FROM `{self.table}` "
            f"WHERE `dh_id` > %s {ceiling}"
            f"AND `{self.url_column}` IS NOT NULL AND `{self.url_column}` <> '' "
            + "".join(f"AND {clause} " for clause in floor_clauses)
            + "ORDER BY `dh_id` ASC "
            "LIMIT %s"
        )
        found: List[VisitDetail] = []
        for row in self._select(sql, (*bounds, *floor_params, max(1, int(limit)))):
            found.append(
                VisitDetail(
                    source_url=_to_text(row[0]) or "",
                    visit_date=_to_text(row[1]),
                    entry_timestamp=_to_text(row[2]),
                    latitude=_to_float(row[3]),
                    longitude=_to_float(row[4]),
                    dealer_id=_to_text(row[5]),
                    post_user=_to_text(row[6]),
                    location=_to_text(row[7]),
                    dh_id=_to_int(row[8]),
                    visit_call=_to_text(row[9]),
                    selfie_status=_to_int(row[10]),
                    remarks=_to_text(row[11]),
                )
            )
        return found

    def filed_between(self, low: int, high: int, limit: int = 500) -> List["VisitDetail"]:
        """Rows with a photograph and `low < dh_id <= high`, oldest first.

        The visit row is filed before its photograph: `history_version_v7_1`
        inserts it and `createFollowUp_v4` writes `selfieimage_s3` afterwards. A
        forward read that passes the row in between never sees the photograph,
        so the feeder re-reads the stretch behind it with this.
        """
        return self.new_since(low, limit, upto=high)

    # --- the dealer master ---------------------------------------------------

    def dealer_profiles(self, dealer_ids: Iterable[str]) -> Dict[str, DealerProfile]:
        """What `dealer_master` says about several accounts, keyed by number.

        One `IN (...)` against the primary key, joined to `account_type_tbl` for
        the type's title. Cheap by the standards of this module and the only
        read here that is: `dealer_id` is the PK and `account_type_id` is
        indexed on both sides, so this is a lookup rather than a scan.

        An id with no row is absent from the answer rather than present with
        empty fields -- `dealerhistory` holds visits against accounts
        `dealer_master` no longer has, and reporting one as an account with no
        name would hide that.
        """
        wanted: List[str] = []
        seen = set()
        for value in dealer_ids:
            number = str(value or "").strip()
            if not number or number in seen:
                continue
            seen.add(number)
            wanted.append(number)
        if not wanted:
            return {}

        extra = tuple(_identifier(name, "MASTER_PROFILE_COLUMNS") for name in MASTER_PROFILE_COLUMNS)
        selected = ", ".join(
            [
                f"m.`{self.master_dealer_column}`",
                f"m.`{self.master_name_column}`",
                f"m.`{self.master_code_column}`",
                f"m.`{self.master_account_type_column}`",
                f"a.`{self.account_type_title_column}`",
            ]
            + [f"m.`{name}`" for name in extra]
        )
        placeholders = ", ".join(["%s"] * len(wanted))
        sql = (
            f"SELECT {selected} FROM `{self.master_table}` m "
            f"LEFT JOIN `{self.account_type_table}` a "
            f"ON a.`{self.account_type_id_column}` = m.`{self.master_account_type_column}` "
            f"WHERE m.`{self.master_dealer_column}` IN ({placeholders})"
        )

        profiles: Dict[str, DealerProfile] = {}
        for row in self._select(sql, tuple(wanted)):
            number = _to_text(row[0])
            if not number:
                continue
            # Positional, and the position is `extra`'s own order -- both the
            # SELECT and this decode walk MASTER_PROFILE_COLUMNS, so the two
            # cannot disagree about which column is which.
            values = dict(zip(extra, row[5:]))
            profiles[number] = DealerProfile(
                dealer_id=number,
                dealer_name=_to_text(row[1]),
                dealer_code=_to_text(row[2]),
                account_type_id=_to_int(row[3]),
                account_title=_to_text(row[4]),
                dealer_type=_to_text(values.get("dealer_type")),
                latitude=_to_float(values.get("latitude")),
                longitude=_to_float(values.get("longitude")),
                location=_to_text(values.get("location")),
                area=_to_text(values.get("area")),
                city=_to_text(values.get("city")),
                pin_no=_to_text(values.get("pin_no")),
                state_id=_to_int(values.get("state_id")),
                region=_to_int(values.get("region")),
                other_brand=_to_text(values.get("other_brand")),
                steel_req=_to_text(values.get("steel_req")),
                d_status=_to_int(values.get("d_status")),
            )
        return profiles

    def office_visits(self, visits: Iterable["VisitDetail"]) -> set:
        """Which of these visits the app marked as an Office visit. Returns `dh_id`s.

        The pick lives in `account_priority_geotag_transactions`
        (`marked_prefer_location_as`: Home, Office, Site, Other), which carries no
        visit id, so a visit is matched on its IHB, employee and date. The rows
        the visit itself wrote (`posted_from = 'Visit'`) outweigh later edits; a
        day with two different picks is not called an office visit. One `IN (...)`
        on the indexed `account_id` for the whole batch. Raises on a failed read.
        """
        keys = {}
        for v in visits:
            key = (str(v.dealer_id or "").strip(), str(v.post_user or "").strip(),
                   str(v.visit_date or "").strip()[:10])
            if all(key):
                keys.setdefault(key, []).append(v.dh_id)
        if not keys:
            return set()
        accounts = sorted({key[0] for key in keys})
        placeholders = ", ".join(["%s"] * len(accounts))
        rows = self._select(
            "SELECT `account_id`, `post_user`, `date`, `marked_prefer_location_as`, "
            "`posted_from` FROM `account_priority_geotag_transactions` "
            f"WHERE `account_id` IN ({placeholders})", tuple(accounts))
        picks: Dict[tuple, List[tuple]] = {}
        for account, user, day, place, source in rows:
            key = (_to_text(account), _to_text(user), (_to_text(day) or "")[:10])
            if key in keys:
                picks.setdefault(key, []).append((_to_text(place) or "", _to_text(source) or ""))
        office = set()
        for key, found in picks.items():
            own = [place for place, source in found if source == "Visit"] or [p for p, _ in found]
            if set(own) == {"Office"}:
                office.update(keys[key])
        return office

    def dealers_of_kind(self, dealer_ids: Iterable[str], account_type_id: int) -> set:
        """Which of these accounts are of one kind. Returns the numbers that are.

        The watcher's filter, and it is asked three times per upload -- of the
        uploads a poll returned, of the neighbours the circle wants to pay to
        ingest, and of the candidates a verdict would be set against. One
        `IN (...)` against `dealer_master`'s primary key each time, so it is a
        lookup and not a scan; `dealer_profiles` would answer the same question
        by reading seventeen columns for rows that are about to be discarded.

        An id `dealer_master` has no row for is **not** in the answer. That is
        deliberate: `dealerhistory` holds visits against accounts the master no
        longer has, and an account whose kind cannot be established is not an
        account of the wanted kind. The alternative -- letting unknowns through
        -- would make the filter leak exactly where the data is worst.

        `account_type_id` of 0 or less means no filter was asked for, and every
        id given comes back, so a caller does not have to branch.
        """
        wanted: List[str] = []
        seen = set()
        for value in dealer_ids:
            number = str(value or "").strip()
            if not number or number in seen:
                continue
            seen.add(number)
            wanted.append(number)
        if not wanted:
            return set()
        try:
            kind = int(account_type_id)
        except (TypeError, ValueError):
            raise VisitDatabaseError(
                f"An account type is one of the ids `account_type_tbl` lists; "
                f"got {account_type_id!r}"
            ) from None
        if kind <= 0:
            return set(wanted)

        placeholders = ", ".join(["%s"] * len(wanted))
        sql = (
            f"SELECT `{self.master_dealer_column}` FROM `{self.master_table}` "
            f"WHERE `{self.master_account_type_column}` = %s "
            f"AND `{self.master_dealer_column}` IN ({placeholders})"
        )
        rows = self._select(sql, (kind, *wanted))
        return {number for number in (_to_text(row[0]) for row in rows) if number}

    def dealers_matching(self, query: str, limit: int = 500) -> List[DealerOption]:
        """Accounts a search box's text refers to, by NUMBER or by NAME.

        **Which one is decided by the text, not by matching both.** All digits is
        a number and is matched as a prefix; anything else is a name and is
        matched anywhere inside it. `dealers_of_type` learned this the hard way
        and says so in its own docstring: a box that tried both returned, for
        "33", dealers whose number does not contain 33 at all -- because the
        digits turned up in somebody's name or code. One field, one meaning.

        A name search is an unindexed scan of 566,934 master rows, which is why
        `limit` is here and is low: it bounds the `IN (...)` the caller builds
        from this, and a name typed as one letter should not return a quarter of
        the table.

        Narrowed to `ACCOUNT_TYPE_ID` like every other read here, so a search
        cannot reach an account the rest of the service will not look at.
        """
        text = str(query or "").strip()
        if not text:
            return []

        # `%` and `_` are escaped, so a search for "50%" is those three
        # characters rather than everything.
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if text.isdigit():
            clause = f"CAST(m.`{self.master_dealer_column}` AS CHAR) LIKE %s"
            pattern = f"{escaped}%"
        else:
            clause = f"m.`{self.master_name_column}` LIKE %s"
            pattern = f"%{escaped}%"

        clauses = [clause]
        params: List[Any] = [pattern]
        if self.account_kind > 0:
            clauses.append(f"m.`{self.master_account_type_column}` = %s")
            params.append(self.account_kind)

        sql = (
            f"SELECT m.`{self.master_dealer_column}`, m.`{self.master_name_column}`, "
            f"m.`{self.master_code_column}` FROM `{self.master_table}` m "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY m.`{self.master_dealer_column}` DESC LIMIT %s"
        )
        params.append(max(1, int(limit)))

        found: List[DealerOption] = []
        for row in self._select(sql, tuple(params)):
            number = _to_text(row[0])
            if number:
                found.append(
                    DealerOption(dealer_id=number, dealer_name=_to_text(row[1]),
                                 dealer_code=_to_text(row[2]))
                )
        return found

    def dealer_names(self, dealer_ids: Iterable[str]) -> Dict[str, str]:
        """Just the names, keyed by number. One indexed lookup for a whole page.

        `dealer_profiles` answers the same question by reading seventeen columns
        and building a dataclass; a screen printing "233107804 · SAI TRADERS"
        wants one string per row.
        """
        wanted: List[str] = []
        seen = set()
        for value in dealer_ids:
            number = str(value or "").strip()
            if not number or number in seen:
                continue
            seen.add(number)
            wanted.append(number)
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT `{self.master_dealer_column}`, `{self.master_name_column}` "
            f"FROM `{self.master_table}` "
            f"WHERE `{self.master_dealer_column}` IN ({placeholders})",
            tuple(wanted),
        )
        names: Dict[str, str] = {}
        for row in rows:
            number, name = _to_text(row[0]), _to_text(row[1])
            if number and name:
                names[number] = name
        return names

    def dealer_types(self) -> List[DealerType]:
        """What a dealer can *be*, and how many of the master are each.

        The first of the two dropdowns on the area screen. A reviewer thinks
        "the masons round here" or "the IHB owners", and until now the screen
        asked for a dealer number, which is the answer to a question they had
        no way to ask.

        `account_type_tbl` joined to the master rather than read on its own,
        because the table lists eighteen types and six of them have no dealers
        at all -- offering "Macaw Contractor" as a choice that can only ever
        return nothing is worse than not offering it. Types with no dealers are
        dropped here; the rest come back commonest first.

        Cheap by the standards of this module: `account_type_id` is indexed on
        both sides, so it is about half a second over 564k rows.
        """
        sql = (
            f"SELECT a.`{self.account_type_id_column}`, a.`{self.account_type_title_column}`, "
            f"a.`{self.account_type_short_column}`, COUNT(m.`{self.master_dealer_column}`) "
            f"FROM `{self.account_type_table}` a "
            f"JOIN `{self.master_table}` m "
            f"ON m.`{self.master_account_type_column}` = a.`{self.account_type_id_column}` "
            f"GROUP BY a.`{self.account_type_id_column}`, a.`{self.account_type_title_column}`, "
            f"a.`{self.account_type_short_column}` "
            f"ORDER BY COUNT(m.`{self.master_dealer_column}`) DESC"
        )
        found: List[DealerType] = []
        for row in self._select(sql, ()):
            title = _to_text(row[1])
            if row[0] is None or not title:
                continue
            # Offer nothing this service will not read. A dropdown listing
            # Mason/Contractor when every search over it comes back empty is
            # worse than a dropdown of one -- it invites a question the service
            # has already decided not to answer.
            if self.account_kind > 0 and int(row[0]) != self.account_kind:
                continue
            found.append(
                DealerType(
                    account_type_id=int(row[0]),
                    account_title=title,
                    short_name=_to_text(row[2]),
                    dealers=int(row[3] or 0),
                )
            )
        return found

    def dealers_of_type(
        self,
        account_type_id: int,
        query: Optional[str] = None,
        limit: int = 200,
    ) -> List[DealerOption]:
        """The dealers of one type that have a selfie worth searching.

        The second dropdown, and the `EXISTS` in it is the whole point.
        `dealer_master` holds 350,000 IHB Owners; a list of them is not a
        dropdown, and most of the entries would answer the search with "no
        visit is logged against this dealer". So a dealer is only offered if
        `dealerhistory` holds a visit of theirs, carrying a selfie link, at or
        after `DB_MIN_DATE` -- which is to say, only if pressing search on it
        would find something.

        That check is an indexed lookup per candidate (`dealerhistory.dealer_id`
        *is* indexed, unlike `selfieimage_s3` and the coordinates), so a small
        type answers in under a second and the largest measured takes five.
        `limit` is what bounds it: the scan stops once enough dealers have
        qualified, so a narrowed list is fast and only a type whose dealers
        mostly have no visits pays for the whole type's worth of lookups.

        `query` narrows by dealer number and nothing else -- a prefix, so "33"
        offers 33, 3301, 233107804 is *not* offered. It once also matched the
        dealer code and any part of the name, which made the box ambiguous:
        typing digits returned dealers whose number does not contain them,
        because the digits appeared in a code or a name instead. One field,
        one meaning. It is what makes the dropdown usable for the types that
        have thousands of qualifying dealers.
        """
        try:
            wanted = int(account_type_id)
        except (TypeError, ValueError):
            raise VisitDatabaseError(
                f"An account type is one of the ids `account_type_tbl` lists; "
                f"got {account_type_id!r}"
            ) from None

        # A caller asking for another kind is answered with nothing rather than
        # with that kind's dealers. The route takes an id from the dropdown, and
        # the dropdown offers one -- but a hand-made request must not be the way
        # round the rule.
        if self.account_kind > 0 and wanted != self.account_kind:
            logger.info(
                "Refusing to list account type %d; this service reads %d only",
                wanted, self.account_kind,
            )
            return []

        clauses = [f"m.`{self.master_account_type_column}` = %s"]
        params: List[Any] = [wanted]

        text = str(query or "").strip()
        if text:
            clauses.append(f"CAST(m.`{self.master_dealer_column}` AS CHAR) LIKE %s")
            # A prefix on the number, and only on the number. `%` and `_` in the
            # typed text are escaped, so a search for "50%" is a search for those
            # three characters and not for everything.
            escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"{escaped}%")

        floor_clauses, floor_params = self._floor("h")
        clauses.append(
            f"EXISTS (SELECT 1 FROM `{self.table}` h "
            f"WHERE h.`{self.dealer_column}` = m.`{self.master_dealer_column}` "
            f"AND h.`{self.url_column}` IS NOT NULL AND h.`{self.url_column}` <> ''"
            + "".join(f" AND {clause}" for clause in floor_clauses)
            + ")"
        )
        params += floor_params

        sql = (
            f"SELECT m.`{self.master_dealer_column}`, m.`{self.master_name_column}`, "
            f"m.`{self.master_code_column}` FROM `{self.master_table}` m "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY m.`{self.master_dealer_column}` DESC LIMIT %s"
        )
        params.append(max(1, int(limit)))

        found: List[DealerOption] = []
        for row in self._select(sql, tuple(params)):
            number = _to_text(row[0])
            if not number:
                continue
            found.append(
                DealerOption(
                    dealer_id=number,
                    dealer_name=_to_text(row[1]),
                    dealer_code=_to_text(row[2]),
                )
            )
        return found

    def _details(self, rows: Iterable[tuple]) -> List[VisitDetail]:
        """Rows in the standard eight-column order, as `VisitDetail`s.

        Shared by the two reads above so they cannot disagree about which column
        is which -- the order is stated once, in the SELECT each builds from the
        same tuple, and decoded once here.
        """
        details: List[VisitDetail] = []
        for row in rows:
            link = _to_text(row[0])
            if not link:
                continue
            details.append(
                VisitDetail(
                    source_url=link,
                    visit_date=_to_text(row[1]),
                    entry_timestamp=_to_text(row[2]),
                    latitude=_to_float(row[3]),
                    longitude=_to_float(row[4]),
                    dealer_id=_to_text(row[5]),
                    post_user=_to_text(row[6]),
                    location=_to_text(row[7]),
                )
            )
        return details

    # --- the cache -----------------------------------------------------------

    def _remember(self, link: str, detail: Optional[VisitDetail]) -> None:
        """File one answer, evicting the oldest when the cache is full.

        A plain dict in insertion order rather than `functools.lru_cache`: this
        is filled a batch at a time, not a call at a time, and it has to be able
        to hold a `None`. Eviction is oldest-first, which for this access pattern
        -- a reviewer working through one window of recent visits -- keeps the
        links being looked at and drops the ones from an hour ago.
        """
        cap = int(self.settings.db_detail_cache_size)
        if cap <= 0:
            return
        self._cache.pop(link, None)
        self._cache[link] = detail
        while len(self._cache) > cap:
            self._cache.pop(next(iter(self._cache)))

    def forget_visits(self) -> int:
        """Empty the cache. Returns how many links it was holding.

        For the case the cache is wrong about: a visit row edited after this
        process first read it. Rare -- a logged visit's date and coordinates do
        not change -- but "restart the API" is not an acceptable answer to it.
        """
        held = len(self._cache)
        self._cache.clear()
        return held

    # --- the floor estimate, from the project the account belongs to ---------

    def floor_estimate_candidates(self, dealer_ids, limit_per_dealer: int = 40):
        """Every `recomend_project_tbl` row an account is attached to, newest first.

        The estimate captured when the IHB was created, which is the only place in
        the CRM that says how tall the building is *meant* to be. One `IN (...)`
        for the whole batch, for the reason every other read here is batched: this
        is somebody else's production MySQL and a lookup per dealer is a fan-out
        onto it.

        **Candidates and not an answer, because an account is not a site.**
        Measured on the live database: dealer 2119875 (a Dealer, type 1) is
        attached to 129 projects, while the IHB OWNER account beside it on the same
        project is attached to exactly one. A floor estimate picked by "the account
        this visit was filed against" is therefore meaningless for the first and
        exact for the second, and only the caller -- which knows where the
        photograph was taken -- can choose between 129. So this returns the rows
        and `app/core/project_floors.py` chooses, by distance from the site fix.

        Each row carries the project's own `latitude`/`longitude` for exactly that
        purpose. Measured: 265,896 of 382,189 projects have a usable fix, and
        331,327 have a floor estimate.

        **`total_floor` is a foreign key, not a count**, and this method does not
        decode it beyond joining `stages_construction_tbl` for you. Measured: the
        column's value set is exactly {0, 4, 5, 6, 7, 9, 10}, which is precisely
        the id set of the floor rows in that table, and the same domain
        `stages_constuction_val_tbl.floor_id` uses. `noofFloor` comes back beside
        it and is NOT the floor count: 93,120 rows carry `total_floor = 4` (one
        floor) next to `noofFloor = 4`, and its mean drifted from 1.87 in 2019 to
        4.15 in 2026, which is a changed form default rather than taller houses. It
        is carried so the choice can be audited rather than argued about.

        `proCurrentStatus` comes back too. It is an id on the same
        `stages_construction_tbl` domain and carries what a field officer declared
        the current stage to be -- project 422943 reads `total_floor = 7` (four
        floors estimated) beside `proCurrentStatus = 7` (`3rd Floor (G+3)`). It is
        a declaration and not an observation, so it is recorded beside a reading
        and never used to produce one.

        `limit_per_dealer` bounds the fan-out for an account like that dealer with
        129. It is applied in Python and not in SQL, because a per-group limit in
        MySQL is a window function over a table this service must not make work
        harder than one indexed `IN`.

        No `DB_MIN_DATE` floor here, deliberately: the floor bounds which VISITS
        this service may look at, and a project created in 2021 is the correct
        estimate for a visit made last week.
        """
        wanted: List[str] = []
        seen = set()
        for value in dealer_ids:
            number = str(value or "").strip()
            if not number or number in seen:
                continue
            seen.add(number)
            wanted.append(number)
        if not wanted:
            return {}

        placeholders = ", ".join(["%s"] * len(wanted))
        sql = (
            f"SELECT a.`account_id`, a.`account_type_id`, p.`project_id`, p.`date`, "
            f"       p.`total_floor`, p.`noofFloor`, p.`proCurrentStatus`, "
            f"       p.`latitude`, p.`longitude`, s.`floor`, s.`stages_name_app` "
            f"FROM `{self.project_account_table}` a "
            f"JOIN `{self.project_table}` p ON p.`project_id` = a.`project_id` "
            f"LEFT JOIN `{self.construction_stage_table}` s ON s.`id` = p.`total_floor` "
            f"WHERE a.`account_id` IN ({placeholders}) "
            # Newest first, so a caller that has no fix to choose by can take the
            # first row and be taking the most recent estimate.
            f"ORDER BY a.`account_id`, p.`date` DESC, p.`project_id` DESC"
        )

        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in self._select(sql, tuple(wanted)):
            number = _to_text(row[0])
            if not number:
                continue
            rows = found.setdefault(number, [])
            if len(rows) >= max(1, int(limit_per_dealer)):
                continue
            rows.append(
                {
                    "dealer_id": number,
                    "account_type_id": _to_int(row[1]),
                    "project_id": _to_int(row[2]),
                    "project_date": _to_text(row[3])[:10] or None,
                    "total_floor_raw": _to_int(row[4]),
                    "noof_floor": _to_int(row[5]),
                    "pro_current_status": _to_int(row[6]),
                    "latitude": _to_float(row[7]),
                    "longitude": _to_float(row[8]),
                    "floors_estimated": _to_int(row[9]),
                    "floors_label": _to_text(row[10]) or None,
                }
            )
        return found


    def _select(self, sql: str, params) -> List[tuple]:
        # A connection whose statement failed is in an unknown state, so the
        # pool closes it rather than handing it to the next caller.
        with self._pool.borrow() as connection:
            query_count.add("crm")
            try:
                with connection.cursor() as cursor:
                    cursor.execute(sql, params)
                    return list(cursor.fetchall())
            except Exception as exc:
                raise VisitDatabaseError(f"Query failed: {exc}") from exc

    # --- writes: the Decoy screen's, and nothing else's ------------------------
    #
    # The only rows this service ever writes into the CRM are the visits the Decoy
    # screen files (app/core/decoy_crm.py), and the only rows it deletes are those
    # same ones, matched on their link as well as their id.

    # Carried onto a filed visit from the account's own latest one, so the row
    # reads like its next visit rather than a blank the CRM's screens stumble on.
    _CARRIED = ("dealer_type", "visitpurposeid", "rating", "project_priority_status")

    def _write(self, sql: str, params) -> Tuple[int, int]:
        """One statement, committed: (rows affected, the id it inserted)."""
        # A failed write's connection is closed rather than pooled: closing is
        # also the rollback.
        with self._pool.borrow() as connection:
            query_count.add("crm")
            try:
                with connection.cursor() as cursor:
                    affected = cursor.execute(sql, params)
                    inserted = cursor.lastrowid
                connection.commit()
            except Exception as exc:
                raise VisitDatabaseError(f"Write failed: {exc}") from exc
        return int(affected or 0), int(inserted or 0)

    def insert_visit(self, *, dealer_id: str, post_user: str, visit_date: str, latitude: float,
                     longitude: float, location: str, link: str, remarks: str) -> int:
        """File one visit, shaped as the Retail CRM app files one. Returns its `dh_id`."""
        carried = self._select(
            f"SELECT {', '.join(f'`{name}`' for name in self._CARRIED)} FROM `{self.table}` "
            f"WHERE `{self.dealer_column}` = %s ORDER BY `dh_id` DESC LIMIT 1",
            (int(dealer_id),),
        )
        last = dict(zip(self._CARRIED, carried[0])) if carried else {}
        row = {
            self.dealer_column: int(dealer_id),
            "dealer_type": last.get("dealer_type"),
            self.date_column: visit_date,
            "remarks": remarks,
            self.user_column: int(post_user),
            "post_time": int(time.time()),
            "visit_call": "Visit",
            "purpose_of_visit": "",
            self.location_column: location or "",
            self.lat_column: str(latitude),
            self.lon_column: str(longitude),
            self.url_column: link,
            "visitpurposeid": int(last.get("visitpurposeid") or 0),
            "rating": int(last.get("rating") or 0),
            "project_priority_status": last.get("project_priority_status"),
        }
        _, dh_id = self._write(
            f"INSERT INTO `{self.table}` ({', '.join(f'`{name}`' for name in row)}) "
            f"VALUES ({', '.join(['%s'] * len(row))})",
            tuple(row.values()),
        )
        return dh_id

    def link_of(self, dh_id: int) -> Optional[str]:
        """One visit's photo link by its key: '' when it has none yet, None when
        the CRM has no such visit. A primary-key read."""
        for row in self._select(
            f"SELECT `{self.url_column}` FROM `{self.table}` WHERE `dh_id` = %s LIMIT 1",
            (int(dh_id),),
        ):
            return (_to_text(row[0]) or "").strip()
        return None

    def filers_of(self, dh_ids: Iterable[Any]) -> Dict[int, Dict[str, str]]:
        """Who filed each visit, and against which IHB, by its key: one
        primary-key `IN (...)` read. Ids that are not whole numbers are skipped;
        a visit the CRM no longer has is simply absent."""
        wanted = sorted({int(one) for one in dh_ids if str(one or "").strip().isdigit()})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT `dh_id`, `{self.user_column}`, `{self.dealer_column}` FROM `{self.table}` "
            f"WHERE `dh_id` IN ({marks})",
            tuple(wanted),
        )
        return {
            int(row[0]): {"post_user": (_to_text(row[1]) or "").strip(),
                          "dealer_id": (_to_text(row[2]) or "").strip()}
            for row in rows
        }

    def links_of(self, dh_ids: Iterable[Any]) -> Dict[int, str]:
        """Each visit's photo link as the CRM holds it now, by its key: one
        primary-key `IN (...)` read -- never a lookup by link, because
        `selfieimage_s3` is unindexed. Ids that are not whole numbers are
        skipped; a visit the CRM no longer has is simply absent, and one with no
        photo yet reads ''."""
        wanted = sorted({int(one) for one in dh_ids if str(one or "").strip().isdigit()})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT `dh_id`, `{self.url_column}` FROM `{self.table}` WHERE `dh_id` IN ({marks})",
            tuple(wanted),
        )
        return {int(row[0]): (_to_text(row[1]) or "").strip() for row in rows}

    # --- what the fraud employee report adds ---------------------------------
    #
    # Each is one batched primary-key read. Never by photo link: `selfieimage_s3`
    # is unindexed, and the CRM's production MySQL is not ours to scan.

    def visit_reviews(self, dh_ids: Iterable[Any]) -> Dict[int, Dict[str, Any]]:
        """What the CRM holds about each visit's photograph, by `dh_id`.

        `selfie_status` is the CRM's own reviewer (1 approved, 2 rejected, 0 pending);
        `approve_by`, `action_date` and `action_remarks` are who, when and why. Also
        the visit's own date, `entry_timestamp` and `remarks` (the visit form's
        answers, HTML). Ids that are not whole numbers are skipped; a visit the CRM
        no longer has is absent.
        """
        wanted = sorted({int(one) for one in dh_ids if str(one or "").strip().isdigit()})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT `dh_id`, `{self.date_column}`, `{self.order_column}`, `selfie_status`, "
            f"`approve_by`, `action_date`, `action_remarks`, `remarks` "
            f"FROM `{self.table}` WHERE `dh_id` IN ({marks})",
            tuple(wanted),
        )
        return {
            int(row[0]): {
                "visit_date": _to_text(row[1]),
                "entry_timestamp": _to_text(row[2]),
                "selfie_status": _to_int(row[3]),
                "approve_by": _to_text(row[4]),
                "action_date": _to_text(row[5]),
                "action_remarks": _to_text(row[6]),
                "remarks": _to_text(row[7]),
            }
            for row in rows
        }

    def employee_profile(self, emp_id: Any) -> Optional[Dict[str, Any]]:
        """One field employee: name, code, whether still active, state (id and name),
        their immediate senior's id and the joining date. None for no row or a bad id."""
        wanted = _to_int(emp_id)
        if wanted is None:
            return None
        rows = self._select(
            f"SELECT e.`{self.employee_id_column}`, e.`{self.employee_name_column}`, "
            f"e.`{self.employee_code_column}`, e.`active`, e.`emp_state_id`, e.`immediate_sr`, "
            f"e.`dateOfJoining`, s.`state_name` "
            f"FROM `{self.employee_table}` e LEFT JOIN `state_tbl` s ON s.`state_id` = e.`emp_state_id` "
            f"WHERE e.`{self.employee_id_column}` = %s",
            (wanted,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "emp_id": _to_text(row[0]),
            "name": _to_text(row[1]),
            "code": _to_text(row[2]),
            "active": None if row[3] is None else bool(row[3]),
            "state_id": _to_int(row[4]),
            "state": _to_text(row[7]),
            "manager_id": _to_text(row[5]),
            "joined": _to_text(row[6]),
        }

    def dealer_places(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Optional[str]]]:
        """The area and pin code each IHB is registered with, by dealer number."""
        wanted = sorted({int(one) for one in dealer_ids if str(one or "").strip().isdigit()})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT `{self.master_dealer_column}`, `area`, `pin_no` "
            f"FROM `{self.master_table}` WHERE `{self.master_dealer_column}` IN ({marks})",
            tuple(wanted),
        )
        return {_to_text(row[0]) or "": {"area": _to_text(row[1]), "pin_no": _to_text(row[2])} for row in rows}

    def dealer_steel(self, dealer_ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
        """The steel required by each IHB's linked projects, by dealer number.

        `required_kg` sums the numeric `steel_reqrd` of each project once (None when
        none parses; `steel_reqrd` is text, and `project_sites` already reads it as
        `crm_steel_kg`); `projects` counts them. `actual_lifting` is deliberately not
        read: it is 0 on every one of 60,000 projects sampled, an unused column whose
        unit nobody can state, and "lifted 0" would read as "bought no steel".
        """
        wanted = sorted({int(one) for one in dealer_ids if str(one or "").strip().isdigit()})
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rows = self._select(
            f"SELECT a.`account_id`, p.`project_id`, p.`steel_reqrd` "
            f"FROM `{self.project_account_table}` a "
            f"JOIN `{self.project_table}` p ON p.`project_id` = a.`project_id` "
            f"WHERE a.`account_id` IN ({marks})",
            tuple(wanted),
        )
        seen = set()
        found: Dict[str, Dict[str, Any]] = {}
        for account, project, required in rows:
            if (account, project) in seen:
                continue
            seen.add((account, project))
            one = found.setdefault(_to_text(account) or "", {"projects": 0, "required_kg": None})
            one["projects"] += 1
            kg = _to_float(required)
            if kg is not None:
                one["required_kg"] = (one["required_kg"] or 0.0) + kg
        return found

    def delete_visit(self, dh_id: int, link: str) -> bool:
        """Remove a visit the Decoy screen filed: its id AND its link, so nothing
        else can go."""
        affected, _ = self._write(
            f"DELETE FROM `{self.table}` WHERE `dh_id` = %s AND `{self.url_column}` = %s",
            (int(dh_id), link),
        )
        return affected > 0

    # --- the pool ------------------------------------------------------------

    def close(self) -> None:
        """Close every idle connection. On shutdown, and by tests."""
        self._pool.close()


def _pinged(connection) -> bool:
    """Proved alive by a ping, paid only by a connection that sat idle."""
    connection.ping(reconnect=False)
    return True


_visit_db: Optional[VisitDatabase] = None


def get_visit_db() -> VisitDatabase:
    global _visit_db
    if _visit_db is None:
        _visit_db = VisitDatabase()
    return _visit_db


def reset_visit_db() -> None:
    """Drop the cached handle, closing its idle connections. Used by tests and
    on config change."""
    global _visit_db
    if _visit_db is not None:
        _visit_db.close()
    _visit_db = None

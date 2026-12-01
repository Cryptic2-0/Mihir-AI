"""One person's or one dealer's filing history.

    GET /api/v1/history/users?q=            find a field employee
    GET /api/v1/history/users/{emp_id}      their visits, and what we examined
    GET /api/v1/history/dealers?q=          find a dealer
    GET /api/v1/history/dealers/{dealer_id} their visits, and what we examined

**Both subjects are looked up on an indexed column.** `dealerhistory` carries
indexes on `post_user` and on `dealer_id`, and EXPLAIN confirms both are used --
so a history is a lookup of its own rows rather than a scan. That is the
opposite of `selfieimage_s3`, which has no index and costs a ~4s scan per link,
which is why nothing here is keyed by a URL.

**The denominator is not optional.** `coverage` says what this service has
examined; `coverage.visits` says what the subject filed. Ingestion has covered a
few thousand photographs against 3.3M CRM rows, so "9 turned away, 0 flagged" on
its own reads as a clean record when it means an unexamined one. Both numbers
come back together, and `app/core/history.py` explains the rule at length.

Nothing here writes and nothing here spends.
"""
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from app.api.errors import checked_dates, visit_db_unavailable
from app.config import get_settings
from app.core.comparison_record import get_comparison_record_store
from app.core.fraud_employees import build_report
from app.core.fraud_report_detail import build_detail
from app.core.history import activity_for, coverage_for, outcomes_for_urls, ruled_fraud_urls
from app.core.history_groups import groups_for
from app.core.crm_directory import get_crm_directory
from app.core.intake_challenge import get_intake_challenge_store
from app.core.intake_model import REUPLOAD_RULES
from app.core.intake_record import get_intake_record_store
from app.core.print_record import get_print_record_store
from app.core.record_db import RecordDatabaseError, get_record_db
from app.core.review_record import get_review_store
from app.core.scene_record import get_scene_record_store
from app.core.url_record import get_url_record_store
from app.core.visit_db import FieldUser, VisitDatabaseError, get_visit_db
from app.models.schemas import (
    BreakdownMonth,
    BreakdownResponse,
    BreakdownRow,
    CoverageModel,
    DealerOption,
    EmployeeProfile,
    FieldUserModel,
    FieldUsersResponse,
    FraudEmployeeDetail,
    FraudEmployeesResponse,
    HistoryResponse,
    VisitRow,
)

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "History"


def _fraud_report() -> dict:
    """Read the upheld rulings and what explains them, and build the report.

    See `app/core/fraud_employees.py` for what counts. The CRM and the name
    directory are asked once each, for the whole list; either failing leaves
    the report without those fields rather than failing it.
    """
    from app.api.v1.endpoints.compare import _flags, _judgement_from_row

    excluded = [one.strip() for one in str(get_settings().fraud_report_excluded_reviewers or "").split(",")
                if one.strip()]
    rulings = [row for row in get_review_store().all(limit=None, decided=True)
               if row.get("decision") is False]
    try:
        filers = get_visit_db().filers_of([row.get("dh_id") for row in rulings])
    except Exception as exc:  # noqa: BLE001 -- the pair and the intake check still name most filers
        logger.warning("Fraud report: could not read the visits' filers from the CRM: %s", exc)
        filers = {}
    comparisons = get_comparison_record_store()
    pairs = {}
    for key in {str(row.get("comparison_id") or "").strip() for row in rulings} - {""}:
        found = comparisons.get(key)
        if found:
            pairs[key] = {
                "left_post_user": found.get("left_post_user"),
                "right_url": found.get("right_url"),
                "right_dealer_id": found.get("right_dealer_id"),
                "flags": [flag.model_dump() for flag in _flags(_judgement_from_row(found))],
            }
    worded = {rule.name: rule.message for rule in REUPLOAD_RULES}
    checks = get_intake_record_store()
    intakes = {}
    for key in {str(row.get("intake_id") or "").strip() for row in rulings} - {""}:
        found = checks.get(key)
        if found:
            intakes[key] = {
                "post_user": found.get("post_user"),
                "reasons": [worded.get(name, name) for name in found.get("reasons") or []],
            }
    report = build_report(rulings, filers=filers, pairs=pairs, intakes=intakes, excluded=excluded)
    people = report["employees"]
    ihbs = {one for person in people for item in person["items"]
            for one in (item["ihb_id"], item["matched_ihb_id"]) if one}
    try:
        directory = get_crm_directory()
        names = directory.user_names([person["emp_id"] for person in people]) if people else {}
        ihb_names = directory.dealer_names(sorted(ihbs)) if ihbs else {}
    except Exception as exc:  # noqa: BLE001 -- the ids are on the rows either way
        logger.warning("Fraud report: could not read names: %s", exc)
        names, ihb_names = {}, {}
    for person in people:
        person["name"] = names.get(str(person["emp_id"]))
        for item in person["items"]:
            item["ihb_name"] = ihb_names.get(str(item["ihb_id"])) if item["ihb_id"] else None
            item["matched_ihb_name"] = (ihb_names.get(str(item["matched_ihb_id"]))
                                        if item["matched_ihb_id"] else None)
    report["excluded_reviewers"] = excluded
    return report


@router.get("/fraud-employees", response_model=FraudEmployeesResponse, tags=[TAG])
async def fraud_employees() -> FraudEmployeesResponse:
    """Every field employee with a ruling head office upheld, most frauds first.

    Confirmed frauds (the fraud check flagged the photograph and head office
    agreed) and refusals upheld (refused at intake, challenged, the refusal
    stood) are counted apart; each employee carries their rulings, newest
    first. Approvals, open rows, withdrawn objections and test reviewers are left
    out. 502 when the record database cannot be read.
    """
    report = await _in_threadpool(_fraud_report)
    return FraudEmployeesResponse(**report)


def _optional_crm_read(emp_id: str, what: str, read, fallback):
    """One CRM detail the report can do without: `fallback` (and a warning) when it cannot be read."""
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 -- the other details are still worth showing
        logger.warning("Fraud report for %s: could not read the CRM %s: %s", emp_id, what, exc)
        return fallback


def _fraud_detail(emp_id: str):
    """One employee's report with every detail the cases carry, or None.

    Which rulings count, and who the employee is, are the list's own (`_fraud_report`),
    so the two screens cannot disagree. Postgres is read first and its errors propagate
    (the app answers 502). The CRM's visit reviews are the core read, by primary key: if
    that fails the report comes back without any CRM detail and says so in `sources`. The
    employee's profile, the IHBs' places and their steel are each read on their own; one
    failing leaves just that detail out and `sources` stays `ok`.
    """
    from app.api.v1.endpoints.compare import _orientations

    wanted = str(emp_id).strip()
    person = next((one for one in _fraud_report()["employees"] if str(one["emp_id"]) == wanted), None)
    if person is None:
        return None
    frauds = [one for one in person["items"] if one.get("kind") == "fraud"]

    comparisons = get_comparison_record_store().get_many(one.get("comparison_id") for one in frauds)
    rows = list(comparisons.values())
    image_ids = sorted({str(row.get(side) or "").strip() for row in rows
                        for side in ("left_image_id", "right_image_id")} - {""})
    files = {}
    for image_id, found in get_url_record_store().for_images(image_ids).items():
        sha = next((str(one.get("content_sha256") or "").strip() for one in found
                    if str(one.get("content_sha256") or "").strip()), "")
        if sha:
            files[image_id] = sha
    prints = {image_id: int(found.phash) for image_id, found in get_print_record_store().get_many(image_ids).items()}
    scenes = get_scene_record_store().get_many(image_ids)
    turns = {image_id: one.get("turn") for image_id, one in _orientations(rows).items()}
    intake_ids = sorted({str(one.get("intake_id") or "").strip() for one in frauds} - {""})
    challenges = ({key: str(one.get("reason") or "")
                   for key, one in get_intake_challenge_store().for_ids(intake_ids).items()}
                  if intake_ids else {})
    activity = activity_for(get_record_db(), wanted)

    filed_ihbs = {str(one.get("ihb_id") or "").strip() for one in frauds} | {
        str(row.get("left_dealer_id") or "").strip() for row in rows}
    all_ihbs = (filed_ihbs | {str(one.get("matched_ihb_id") or "").strip() for one in frauds}
                | {str(row.get("right_dealer_id") or "").strip() for row in rows}) - {""}
    crm_ok, visits, places, steel, employee = True, {}, {}, {}, None
    try:
        visit_db = get_visit_db()
        visits = visit_db.visit_reviews([one.get("dh_id") for one in frauds])
    except Exception as exc:  # noqa: BLE001 -- the report still has everything Postgres holds
        logger.warning("Fraud report for %s: could not read the CRM details: %s", wanted, exc)
        crm_ok, visits = False, {}
    if crm_ok:
        # Each of these is its own query (a state table, the project tables): one missing
        # grant leaves that detail out without discarding the visit reviews already read.
        employee = _optional_crm_read(wanted, "employee", lambda: visit_db.employee_profile(wanted), None)
        places = _optional_crm_read(wanted, "places", lambda: visit_db.dealer_places(all_ihbs), {})
        steel = _optional_crm_read(wanted, "steel", lambda: visit_db.dealer_steel(filed_ihbs - {""}), {})

    people = ({wanted} | {str(row.get("right_post_user") or "").strip() for row in rows}
              | {str(one.get("approve_by") or "").strip() for one in visits.values()}
              | {str((employee or {}).get("manager_id") or "").strip()}) - {""}
    try:
        names = get_crm_directory().user_names(sorted(people))
    except Exception as exc:  # noqa: BLE001 -- the ids are on the rows either way
        logger.warning("Fraud report for %s: could not read names: %s", wanted, exc)
        names = {}
    return build_detail(
        person, comparisons=comparisons, files=files, prints=prints, scenes=scenes, turns=turns,
        visits=visits, places=places, steel=steel, names=names, challenges=challenges,
        employee=employee, activity=activity, crm_ok=crm_ok,
    )


@router.get("/fraud-employees/{emp_id}", response_model=FraudEmployeeDetail, tags=[TAG])
async def fraud_employee(emp_id: str) -> FraudEmployeeDetail:
    """One employee's fraud report: each confirmed fraud as a case the business can read.

    Both photographs upright, why the pair was flagged, what ties the two together, what
    the CRM's own reviewer did with the photo, and head office's ruling, each only when it
    is on file; `coverage` says how many cases carry each detail. Reads our Postgres and,
    once, the CRM by primary key; a CRM that cannot be read leaves those details out and
    says so in `sources`. 404 when the employee has no upheld ruling.
    """
    found = await _in_threadpool(_fraud_detail, emp_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"No upheld ruling for employee {emp_id}.")
    return FraudEmployeeDetail(**found)


def _user_model(found) -> FieldUserModel:
    return FieldUserModel(**found.to_dict())


# Where a search box looks. `ours` is every account and employee this service
# has seen -- instant, from our own copy. `crm` is the whole CRM, for anyone we
# have never checked, and it is the slow search it always was.
SCOPE = Query("ours", pattern="^(ours|crm)$",
              description="`ours`: who this service has seen, instantly. "
                          "`crm`: the whole CRM, slowly.")


@router.get("/users", response_model=FieldUsersResponse, tags=[TAG])
async def find_field_users(
    q: str = Query(..., min_length=1, description="An employee id or part of a name"),
    limit: int = Query(25, ge=1, le=100),
    scope: str = SCOPE,
):
    """Field employees the text refers to, by ID or by NAME, most active first.

    Which of the two is decided by the text and never by matching both: all
    digits is an id matched as a prefix, anything else is a name matched
    anywhere inside it. A box that tried both returned, for "33", people whose
    id does not contain 33 -- the digits were in somebody's name.

    The count beside each name is visits at or after `DB_MIN_DATE`, so the list
    opens with the people who have actually been out rather than alphabetically.
    """
    if scope == "crm":
        found = await _in_threadpool(_visit_db().users_matching, str(q), int(limit))
    else:
        rows = await _in_threadpool(get_crm_directory().search_users, str(q), int(limit))
        found = [
            FieldUser(emp_id=int(row["emp_id"]) if str(row["emp_id"]).isdigit() else 0,
                      name=row.get("name"))
            for row in rows
        ]
    return FieldUsersResponse(
        query=str(q),
        users=[_user_model(one) for one in found],
        message="" if found else (
            f"No field employee matches {q!r}." if scope == "crm"
            else f"No field employee this service has seen matches {q!r}. "
                 f"Search the whole CRM to look further."
        ),
    )


@router.get("/users/{emp_id}", response_model=HistoryResponse, tags=[TAG])
async def field_user_history(
    emp_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD, raised to `DB_MIN_DATE`"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive"),
    q: Optional[str] = Query(
        None,
        description="A dealer number (matched as a prefix) or text matched inside the visit's "
                    "location. Which one is decided by the text, never both.",
    ),
    photo: Optional[bool] = Query(
        None,
        description="True for visits carrying a selfie link, false for those filed without "
                    "one. Omit for both.",
    ),
    examined: str = Query(
        "all",
        description="`all`, `only` what this service has looked at, or `never` looked at. The "
                    "last two restrict by the photographs our own tables hold for this "
                    "subject -- the one filter here that reads the second database.",
    ),
    counterpart: Optional[str] = Query(
        None,
        description="Narrow to ONE counterpart, exactly: a dealer number on a field "
                    "employee's history, an employee id on a dealer's. This is what the "
                    "rail sends -- unlike `q`, which matches a dealer number as a PREFIX "
                    "and would also return 45012 for 4501.",
    ),
    outcome: str = Query(
        "all",
        description="`all`, or one of our own findings: `refused` (turned away at the "
                    "front door), `flagged` (a comparison came back fraud or suspected) or "
                    "`fraud` (head office ruled it fraud). "
                    "**Any one implies `examined=only`** -- a finding is something this "
                    "service looked at -- so it overrides `examined` rather than combining "
                    "with it.",
    ),
):
    """One field employee: who they are, what we examined, and their visits."""
    checked_dates(date_from, date_to)
    db = _visit_db()
    narrow = await _in_threadpool(
        _filters, q, photo, examined, outcome, counterpart, post_user=str(emp_id)
    )
    who = await _in_threadpool(db.field_user, emp_id)
    if who is None:
        raise HTTPException(
            status_code=404,
            detail=f"No field employee {emp_id}, and no visit filed under that id.",
        )
    total = await _in_threadpool(
        _count, db,
        {"emp_id": emp_id, "date_from": date_from, "date_to": date_to, **narrow},
    )
    visits = await _in_threadpool(
        db.visits_for_user, emp_id, limit, offset, date_from, date_to, **narrow
    )
    rows = await _in_threadpool(_decorate, db, visits, who.label)

    coverage = await _in_threadpool(
        coverage_for, post_user=str(emp_id), visits=who.visits, awaiting_only=True
    )
    if coverage.known:
        coverage.fraud = len(await _in_threadpool(
            lambda: _ruled_fraud(_our_urls(post_user=str(emp_id)))))
    return HistoryResponse(
        kind="user",
        user=_user_model(who),
        coverage=CoverageModel(**coverage.to_dict()),
        visits=rows,
        total=total,
        limit=limit,
        offset=offset,
        date_from=date_from,
        date_to=date_to,
        q=q or None,
        photo=photo,
        examined=examined,
        outcome=outcome,
        counterpart=counterpart or None,
    )


@router.get("/names", tags=[TAG])
async def resolve_names(
    users: Optional[str] = Query(
        None, description="Comma-separated `post_user` ids to put names to"
    ),
    dealers: Optional[str] = Query(
        None, description="Comma-separated dealer numbers to put names to"
    ),
    projects: Optional[str] = Query(
        None, description="Comma-separated CRM project ids to put names to"
    ),
    dealer_projects: Optional[str] = Query(
        None,
        description="Comma-separated dealer numbers to look the CRM PROJECT up for. Answers "
                    "`{dealer: {project_id, name, projects}}`. `projects` is how many that "
                    "account has -- one dealer in the corpus has 276 -- so a caller can tell "
                    "an unambiguous site from a portfolio and refuse to name one of many.",
    ),
):
    """Names for a page's worth of ids. Two indexed lookups, nothing spent.

    **Why this exists.** Every record this service writes stores the bare id --
    `post_user` on an intake row, `dealer_id` on a comparison -- so a screen
    that shows a NAME instead of a number has nowhere to read it from. Rather
    than widen seven endpoints, the tables resolve in one batched call and cache
    the answer for the session.

    Ids with no row are simply absent from the answer. That is not an error: one
    of the 748 field-employee ids that have filed a visit has no employee
    record. The caller says so in words -- "name not on record" -- rather than
    falling back to the number or dropping the row.
    """
    def _split(text: Optional[str]) -> list:
        return [one.strip() for one in str(text or "").split(",") if one.strip()][:500]

    want_users = _split(users)
    want_dealers = _split(dealers)
    want_projects = _split(projects)
    want_dealer_projects = _split(dealer_projects)
    empty = {"users": {}, "dealers": {}, "projects": {}, "dealer_projects": {}}
    if not any([want_users, want_dealers, want_projects, want_dealer_projects]):
        return empty
    # Our own copy of the CRM's names, never the CRM itself: see
    # `app.core.crm_directory`. An id it does not know yet is absent here and
    # queued, and a later page load names it.
    db = get_crm_directory()
    found_users = (
        await _in_threadpool(db.user_names, want_users) if want_users else {}
    )
    found_dealers = (
        await _in_threadpool(db.dealer_names, want_dealers) if want_dealers else {}
    )
    found_projects = (
        await _in_threadpool(db.project_names, want_projects) if want_projects else {}
    )
    found_dealer_projects = (
        await _in_threadpool(db.projects_of_dealers, want_dealer_projects)
        if want_dealer_projects
        else {}
    )
    return {
        "users": found_users,
        "dealers": found_dealers,
        "projects": found_projects,
        "dealer_projects": found_dealer_projects,
    }


@router.get("/dealers", response_model=FieldUsersResponse, tags=[TAG])
async def find_dealers_for_history(
    q: str = Query(..., min_length=1, description="A dealer number or part of a name"),
    limit: int = Query(25, ge=1, le=100),
    scope: str = SCOPE,
):
    """Dealers the text refers to. Same one-field-one-meaning rule as the users.

    Returned in the same envelope as the field employees on purpose: one search
    box on the screen, two subjects, one shape to render.
    """
    if scope == "crm":
        found = await _in_threadpool(_visit_db().dealers_matching, str(q), int(limit))
    else:
        rows = await _in_threadpool(get_crm_directory().search_dealers, str(q), int(limit))
        found = [_Dealer(str(row["dealer_id"]), row.get("dealer_name")) for row in rows]
    return FieldUsersResponse(
        query=str(q),
        users=[
            FieldUserModel(
                # A dealer number is not an employee id, but the envelope wants
                # an int and a label; the dealer number is carried in `code` so
                # nothing has to parse the label to get it back.
                emp_id=int(one.dealer_id) if str(one.dealer_id).isdigit() else 0,
                name=one.dealer_name,
                code=one.dealer_id,
                # A name, or the fact that there is none -- never the number.
                # The number reaches the caller as `code`, which is what the
                # screen sends back to open the history.
                label=one.dealer_name or "unnamed dealer",
            )
            for one in found
        ],
        message="" if found else (
            f"No dealer matches {q!r}." if scope == "crm"
            else f"No dealer this service has seen matches {q!r}. "
                 f"Search the whole CRM to look further."
        ),
    )


class _Dealer:
    """A directory row in the shape `dealers_matching` answers with."""

    def __init__(self, dealer_id: str, dealer_name):
        self.dealer_id = dealer_id
        self.dealer_name = dealer_name


@router.get("/dealers/{dealer_id}", response_model=HistoryResponse, tags=[TAG])
async def dealer_history(
    dealer_id: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD, raised to `DB_MIN_DATE`"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive"),
    q: Optional[str] = Query(
        None, description="Text matched inside the visit's location, or a dealer-number prefix"
    ),
    photo: Optional[bool] = Query(None, description="Only visits with, or without, a photograph"),
    examined: str = Query(
        "all", description="`all`, `only` what we looked at, or `never` looked at"
    ),
    counterpart: Optional[str] = Query(
        None,
        description="Narrow to ONE counterpart, exactly: a dealer number on a field "
                    "employee's history, an employee id on a dealer's. This is what the "
                    "rail sends -- unlike `q`, which matches a dealer number as a PREFIX "
                    "and would also return 45012 for 4501.",
    ),
    outcome: str = Query(
        "all",
        description="`all`, or one of our own findings: `refused` (turned away at the "
                    "front door), `flagged` (a comparison came back fraud or suspected) or "
                    "`fraud` (head office ruled it fraud). "
                    "**Any one implies `examined=only`** -- a finding is something this "
                    "service looked at -- so it overrides `examined` rather than combining "
                    "with it.",
    ),
):
    """One dealer: the visits filed against them, and what we examined."""
    checked_dates(date_from, date_to)
    _dealer_number(dealer_id)
    db = _visit_db()
    narrow = await _in_threadpool(
        _filters, q, photo, examined, outcome, counterpart, dealer_id=dealer_id
    )
    names = await _in_threadpool(get_crm_directory().dealer_names, [dealer_id])
    total = await _in_threadpool(
        _count, db,
        {"dealer_id": dealer_id, "date_from": date_from, "date_to": date_to, **narrow},
    )
    visits = await _in_threadpool(
        db.visits_for_dealer, dealer_id, limit, offset, date_from, date_to, **narrow
    )
    rows = await _in_threadpool(_decorate, db, visits, None)
    # Only when the dealer is genuinely unknown -- a filter that matched nothing
    # is an empty list, not a missing dealer, and 404 on it would throw somebody
    # off the screen for typing a village name with no visits in it.
    unfiltered = not any(
        [q, counterpart, photo is not None, examined != "all", outcome != "all",
         date_from, date_to]
    )
    if not total and not visits and unfiltered:
        raise HTTPException(
            status_code=404, detail=f"No visit is filed against dealer {dealer_id}."
        )

    # The dealer's OWN photographs, from the CRM's indexed `dealer_id`, so the
    # counts cannot be inflated by whatever a bulk caller wrote into
    # `image_intake.dealer_id` -- 558 of 1,008 rows there name a different
    # dealer than the photograph's own visit. See `coverage_for`.
    try:
        mine = await _in_threadpool(db.fixes_for_dealer, dealer_id, 0)
        own_urls = [one.source_url for one in mine if one.source_url]
    except VisitDatabaseError as exc:
        logger.warning("Could not list dealer %s's own photographs: %s", dealer_id, exc)
        own_urls = None
    coverage = await _in_threadpool(
        coverage_for, dealer_id=dealer_id, visits=total, urls=own_urls,
        awaiting_only=True,
    )
    if coverage.known:
        coverage.fraud = len(await _in_threadpool(
            lambda: _ruled_fraud(_our_urls(dealer_id=dealer_id))))
    return HistoryResponse(
        kind="dealer",
        dealer=DealerOption(
            dealer_id=str(dealer_id), dealer_name=names.get(str(dealer_id))
        ),
        coverage=CoverageModel(**coverage.to_dict()),
        visits=rows,
        total=total,
        limit=limit,
        offset=offset,
        date_from=date_from,
        date_to=date_to,
        q=q or None,
        photo=photo,
        examined=examined,
        outcome=outcome,
        counterpart=counterpart or None,
    )


def _employee_profile(emp_id: int) -> dict:
    """The CRM's profile of one employee, or what could be said without it.

    Two optional reads, each on its own: the profile row, then the manager's name. A
    CRM that cannot be read at all is `known: false`; an employee the CRM has no row
    for is `known: true` and empty, because nothing went wrong -- there is just nothing
    on file.
    """
    wanted = str(emp_id)
    try:
        profile = get_visit_db().employee_profile(wanted)
    except Exception as exc:  # noqa: BLE001 -- the page is worth showing without these facts
        logger.warning("Employee %s: could not read the CRM profile: %s", wanted, exc)
        return {"emp_id": wanted, "known": False}
    if profile is None:
        return {"emp_id": wanted}
    manager = None
    manager_id = str(profile.get("manager_id") or "").strip()
    if manager_id:
        try:
            manager = get_crm_directory().user_names([manager_id]).get(manager_id) or None
        except Exception as exc:  # noqa: BLE001 -- a manager's id is not a name worth printing
            logger.warning("Employee %s: could not name the manager: %s", wanted, exc)
    return {
        "emp_id": wanted,
        "name": profile.get("name"),
        "code": profile.get("code"),
        "active": profile.get("active"),
        "state": profile.get("state"),
        "manager": manager,
        "joined": str(profile.get("joined") or "")[:10] or None,
    }


GROUPED = ("refused", "flagged", "fraud")


def _grouped(post_user: Optional[str], dealer_id: Optional[str], outcome: str) -> dict:
    """The Groups view of one tab: the subject's turned-away, flagged or (head
    office's) fraud photos, with the photos they were flagged against, joined at 90%
    likeness within one IHB and 95% across IHBs. See `app/core/history_groups.py`.
    Named from the CRM directory; a directory that cannot be read leaves ids."""
    links = _our_urls(post_user=post_user, dealer_id=dealer_id)
    if outcome == "fraud":
        own = _ruled_fraud(links)
    else:
        kinds = outcomes_for_urls(links)
        own = {link for link in links if kinds.get(link) == outcome}
    own = [link for link in links if link in own]
    try:
        settings = get_settings()
        groups = groups_for(own, get_record_db(), namespace=settings.vector_namespace,
                            dimension=settings.embedding_dimension) if own else []
    except RecordDatabaseError as exc:
        logger.warning("Could not group a history's photographs: %s", exc)
        groups = []
    photos = [photo for group in groups for photo in group["photos"]]
    dealers = {photo["dealer_id"] for photo in photos if photo.get("dealer_id")}
    users = {photo["post_user"] for photo in photos if photo.get("post_user")}
    dealer_names, user_names = {}, {}
    try:
        directory = get_crm_directory()
        dealer_names = directory.dealer_names(dealers) if dealers else {}
        user_names = directory.user_names(users) if users else {}
    except (VisitDatabaseError, RecordDatabaseError) as exc:
        logger.warning("Could not name a history's groups: %s", exc)
    for photo in photos:
        photo["dealer_name"] = dealer_names.get(str(photo.get("dealer_id") or "")) or None
        photo["user_name"] = user_names.get(str(photo.get("post_user") or "")) or None
    return {"outcome": outcome, "photos": len(own), "groups": groups}


def _group_outcome(outcome: str) -> str:
    word = str(outcome or "").strip().lower()
    if word not in GROUPED:
        raise HTTPException(status_code=400,
                            detail="Groups are for the turned away, flagged and fraud tabs.")
    return word


@router.get("/users/{emp_id}/groups", tags=[TAG])
async def field_user_groups(
    emp_id: int,
    outcome: str = Query("flagged", description="`flagged` (the check's word) or `fraud` (head office's)."),
):
    """One employee's flagged or fraud photos grouped by likeness, each group with the
    photos they were flagged against. No model call."""
    word = _group_outcome(outcome)
    return await _in_threadpool(_grouped, str(emp_id), None, word)


@router.get("/dealers/{dealer_id}/groups", tags=[TAG])
async def dealer_groups(
    dealer_id: str,
    outcome: str = Query("flagged", description="`flagged` (the check's word) or `fraud` (head office's)."),
):
    """One IHB's flagged or fraud photos grouped by likeness, as for an employee."""
    _dealer_number(dealer_id)
    word = _group_outcome(outcome)
    return await _in_threadpool(_grouped, None, dealer_id, word)


@router.get("/users/{emp_id}/profile", response_model=EmployeeProfile, tags=[TAG])
async def field_user_profile(emp_id: int) -> EmployeeProfile:
    """Code, state, manager and joining date of one field employee, read from the CRM.

    Never an error for a missing detail: the history page asks for this beside the
    visits and must still draw without it. `known` is false when the CRM could not be
    read. Unlike `/fraud-employees/{emp_id}`, which carries the same facts but answers
    404 for anybody without an upheld ruling, this answers for every employee.
    """
    return EmployeeProfile(**await _in_threadpool(_employee_profile, emp_id))


@router.get("/users/{emp_id}/breakdown", response_model=BreakdownResponse, tags=[TAG])
async def field_user_breakdown(
    emp_id: int,
    limit: int = Query(12, ge=1, le=200, description="How many counterparts to list."),
    offset: int = Query(0, ge=0, description="How many counterparts to skip, in the chosen order."),
    counterpart: Optional[str] = Query(
        None,
        description="Narrow the MONTH STRIP to one counterpart -- the dealer, or the field "
                    "employee, whose row is selected on the rail. **The rail itself is not "
                    "narrowed**: a list that shrank to the one row that was clicked could "
                    "not be clicked out of again.",
    ),
    sort: str = Query(
        "visits",
        description="`visits` (default), `flagged` or `examined`. **Not cosmetic**: a rail "
                    "of 1,034 dealers cut to twelve by visit count can hold every finding "
                    "off screen, so the two other orders are how a reviewer reaches them.",
    ),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD, raised to `DB_MIN_DATE`"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive"),
):
    """Which dealers one field employee files against, and when.

    The rail and the month strip. Both describe the person's WHOLE filing, which
    is why neither can be worked out in the browser from the page of visits on
    screen -- fifty rows out of 3,364 would draw a rail of whoever happened to be
    filed against most recently.
    """
    checked_dates(date_from, date_to)
    return await _breakdown(
        "user", emp_id=emp_id, listed=limit, start=offset, order=sort, counterpart=counterpart,
        date_from=date_from, date_to=date_to,
    )


@router.get("/dealers/{dealer_id}/breakdown", response_model=BreakdownResponse, tags=[TAG])
async def dealer_breakdown(
    dealer_id: str,
    limit: int = Query(12, ge=1, le=200, description="How many counterparts to list."),
    offset: int = Query(0, ge=0, description="How many counterparts to skip, in the chosen order."),
    counterpart: Optional[str] = Query(
        None,
        description="Narrow the MONTH STRIP to one counterpart -- the dealer, or the field "
                    "employee, whose row is selected on the rail. **The rail itself is not "
                    "narrowed**: a list that shrank to the one row that was clicked could "
                    "not be clicked out of again.",
    ),
    sort: str = Query(
        "visits",
        description="`visits` (default), `flagged` or `examined`. **Not cosmetic**: a rail "
                    "of 1,034 dealers cut to twelve by visit count can hold every finding "
                    "off screen, so the two other orders are how a reviewer reaches them.",
    ),
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD, raised to `DB_MIN_DATE`"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD, inclusive"),
):
    """Which field employees file against one dealer, and when.

    The same two aggregates along the other axis. A dealer whose visits are all
    filed by one person, or by nine, is the first thing worth knowing about an
    account somebody has opened a history on.
    """
    checked_dates(date_from, date_to)
    return await _breakdown(
        "dealer", dealer_id=dealer_id, listed=limit, start=offset, order=sort,
        counterpart=counterpart, date_from=date_from, date_to=date_to,
    )


# --- the breakdown ------------------------------------------------------------


# How many counterparts are ranked before the list is cut to `limit`. Every one
# of them is a GROUP BY row already in hand, so the tail costs nothing to count
# -- and "35 more dealers, 844 visits" is the line that stops the rail reading
# as the whole of somebody's filing.
RANKED = 2000


async def _breakdown(
    kind: str,
    *,
    emp_id: Optional[int] = None,
    dealer_id: Optional[str] = None,
    listed: int = 12,
    start: int = 0,
    order: str = "visits",
    counterpart: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> BreakdownResponse:
    """Both aggregates, for either subject. One shape, because the screen is one.

    Four reads, none of them a scan of the visit table: two `GROUP BY`s under
    the indexed subject column, one name lookup, and -- only when we hold
    anything for this subject at all -- one bounded placement read that maps our
    own findings back onto the dealer and the month the CRM says they belong to.

    **The findings are attributed through the CRM, never through
    `image_intake.dealer_id`.** That column is whatever the caller passed, and
    558 of 1,008 rows carrying both a dealer and a `dh_id` name a different
    dealer than the photograph's own visit. Grouping by it would put one
    account's refusals on another account's row -- see `history.coverage_for`.
    """
    from app.core.record_db import record_db_enabled

    if emp_id is None:
        _dealer_number(dealer_id)
    db = _visit_db()
    subject = {"emp_id": emp_id} if emp_id is not None else {"dealer_id": dealer_id}
    ranked = await _in_threadpool(
        db.visits_by_counterpart,
        date_from=date_from, date_to=date_to, limit=RANKED, **subject,
    )
    monthly = await _in_threadpool(
        db.visits_by_month, counterpart=counterpart or None,
        date_from=date_from, date_to=date_to, **subject,
    )

    # What we did with this subject's photographs, placed on the dealer and the
    # month the CRM says each one belongs to. **Before the rail is cut**, because
    # `sort=flagged` has to rank on it -- a cut taken first would order twelve
    # rows that were chosen by a different measure.
    known = record_db_enabled()
    by_counterpart: dict = {}
    by_month: dict = {}
    if known:
        links = await _in_threadpool(
            _our_urls,
            post_user=str(emp_id) if emp_id is not None else None,
            dealer_id=dealer_id,
        )
        kinds = await _in_threadpool(outcomes_for_urls, links)
        placed: dict = {}
        if kinds:
            try:
                placed = await _in_threadpool(
                    db.placement_of_urls, list(kinds),
                    date_from=date_from, date_to=date_to, **subject,
                )
            except VisitDatabaseError as exc:
                logger.warning("Could not place a breakdown's findings: %s", exc)
        one = str(counterpart or "").strip()
        for link, word in kinds.items():
            who, month = placed.get(link, (None, None))
            # The rail counts every finding; the strip counts only the selected
            # counterpart's, so the two halves of one placement read answer the
            # two different questions on screen. One read either way.
            buckets = [(by_counterpart, who)]
            if not one or str(who) == one:
                buckets.append((by_month, month))
            for bucket, key in buckets:
                if not key:
                    continue
                tally = bucket.setdefault(key, {"examined": 0, "refused": 0, "flagged": 0})
                tally["examined"] += 1
                if word in ("refused", "flagged"):
                    tally[word] += 1

    ordered = ranked
    if order in ("flagged", "examined"):
        # Stable within a tie on the finding count, so the rail stays in visit
        # order underneath and does not reshuffle between two equal rows.
        ordered = sorted(
            ranked,
            key=lambda pair: by_counterpart.get(pair[0], {}).get(order, 0),
            reverse=True,
        )
    cut = max(1, int(listed))
    skip = max(0, int(start))
    # `rest` is what comes AFTER the page, so the rail's "35 more dealers" line is the
    # same at offset 0 and a paged list can say how much is left.
    shown, rest = ordered[skip:skip + cut], ordered[skip + cut:]
    ids = [one for one, _ in shown]
    names: dict = {}
    if ids:
        try:
            directory = get_crm_directory()
            names = await _in_threadpool(
                directory.dealer_names if kind == "user" else directory.user_names, ids
            )
        except (VisitDatabaseError, RecordDatabaseError) as exc:
            # A rail without names is still a rail. The counts are the point.
            logger.warning("Could not name a breakdown's counterparts: %s", exc)

    counterparts = []
    for one, filed in shown:
        tally = by_counterpart.get(one, {})
        counterparts.append(
            BreakdownRow(
                id=one,
                label=str(names.get(one) or names.get(str(one)) or ""),
                visits=filed,
                examined=int(tally.get("examined", 0)),
                refused=int(tally.get("refused", 0)),
                flagged=int(tally.get("flagged", 0)),
            )
        )

    return BreakdownResponse(
        kind=kind,
        subject_id=str(emp_id if emp_id is not None else dealer_id or ""),
        counterparts=counterparts,
        counterpart_total=len(ranked),
        offset=skip,
        rest_visits=sum(filed for _, filed in rest),
        months=_months(monthly, by_month),
        visits=sum(filed for _, filed in ranked),
        sort=order if order in ("visits", "flagged", "examined") else "visits",
        counterpart=counterpart or None,
        date_from=date_from,
        date_to=date_to,
        known=known,
        message="" if ranked else "No visits are filed in this window.",
    )


def _months(monthly: list, findings: dict) -> list:
    """The month strip, with the empty months put back.

    `visits_by_month` returns only the months that hold a visit, because that is
    what the SQL saw. A strip drawn straight off it would close the gaps up and
    show steady filing across a break -- and a two-month gap in somebody's filing
    is one of the few things this screen can show that a page of visits cannot.
    So the run from the first month to the last is filled in, and a month with no
    filing is a zero rather than a missing bar.
    """
    if not monthly:
        return []

    def step(stamp: str) -> tuple:
        year, month = stamp.split("-")
        return int(year), int(month)

    year, month = step(monthly[0][0])
    last = step(monthly[-1][0])
    filed = dict(monthly)
    out = []
    # Bounded by construction: the window can only ever be a few years of months,
    # and `DB_MIN_DATE` is the floor under the earlier end of it.
    while (year, month) <= last:
        stamp = f"{year:04d}-{month:02d}"
        tally = findings.get(stamp, {})
        out.append(
            BreakdownMonth(
                month=stamp,
                visits=int(filed.get(stamp, 0)),
                examined=int(tally.get("examined", 0)),
                refused=int(tally.get("refused", 0)),
                flagged=int(tally.get("flagged", 0)),
            )
        )
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


# --- the filters --------------------------------------------------------------


# How bad each comparison verdict is, for picking one answer out of the
# several rows a photograph has. `fraud` and `suspected` are the two that mean
# "somebody should look" -- the same pair `history._FLAGGED` counts.
_WORSE = {"": 0, "clean": 1, "unclear": 2, "suspected": 3, "fraud": 4}

EXAMINED = ("all", "only", "never")
# Our own findings, not CRM fields. Either one is a photograph we examined, so
# both imply `examined=only` -- see `_filters`.
OUTCOMES = ("all", "refused", "flagged", "fraud")


def _excluded_reviewers() -> list:
    """Reviewers whose rulings are tests, not head office's word."""
    return [one.strip() for one in str(get_settings().fraud_report_excluded_reviewers or "").split(",")
            if one.strip()]


def _ruled_fraud(links) -> set:
    """Which of a subject's photographs head office ruled fraud: the "Fraud" tab."""
    try:
        return ruled_fraud_urls(links, excluded=_excluded_reviewers())
    except RecordDatabaseError as exc:
        logger.warning("Could not read head office's fraud rulings: %s", exc)
        return set()


def _our_urls(*, post_user: Optional[str] = None, dealer_id: Optional[str] = None) -> list:
    """Every photograph of this subject that any of our three tables mentions.

    The union of `image_intake`, `image_comparisons` and `image_pipeline`,
    because they cover different eras: the pipeline cursor only exists for
    photographs ingested since it was added, and its `post_user` is empty on
    every row it holds -- so a field employee is found there by nothing at all
    and is picked up through the other two.

    Small by construction: this service has examined a few thousand photographs
    in total, so one subject's share is at most a few hundred URLs. That is what
    makes it usable as an `IN (...)` list against the CRM.
    """
    from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled

    if not record_db_enabled():
        return []
    user = str(post_user).strip() if post_user else ""
    dealer = str(dealer_id).strip() if dealer_id else ""
    if not user and not dealer:
        return []

    if user:
        asks = [
            ("SELECT DISTINCT source_url FROM image_intake WHERE post_user = %s", (user,)),
            ("SELECT DISTINCT left_url FROM image_comparisons WHERE left_post_user = %s", (user,)),
        ]
    else:
        asks = [
            ("SELECT DISTINCT source_url FROM image_intake WHERE dealer_id = %s", (dealer,)),
            ("SELECT DISTINCT left_url FROM image_comparisons WHERE left_dealer_id = %s", (dealer,)),
            ("SELECT DISTINCT source_url FROM image_pipeline WHERE dealer_id = %s", (dealer,)),
        ]

    found: set = set()
    try:
        db = get_record_db()
        for sql, params in asks:
            for row in db.select(sql, params):
                url = next(iter(row.values()), None)
                if url:
                    found.add(str(url))
    except RecordDatabaseError as exc:
        logger.warning("Could not list what we hold for a subject: %s", exc)
        return []
    return sorted(found)


def _filters(
    q: Optional[str],
    photo: Optional[bool],
    examined: str,
    outcome: str = "all",
    counterpart: Optional[str] = None,
    *,
    post_user: Optional[str] = None,
    dealer_id: Optional[str] = None,
) -> dict:
    """The screen's filters, as keywords `visit_db` understands.

    `examined` is the only one that reaches into our own database: it is
    answered by listing the URLs we hold for the subject and restricting the CRM
    query to them, or excluding them. See `_our_urls` for why that list is small
    and `VisitDatabase._narrow` for what it costs.
    """
    want = str(examined or "all").strip().lower()
    if want not in EXAMINED:
        want = "all"
    finding = str(outcome or "all").strip().lower()
    if finding not in OUTCOMES:
        finding = "all"
    terms: dict = {"text": q or None, "has_photo": photo}

    # The rail's own filter, and the one place an id is matched EXACTLY. `q`
    # below matches a dealer number as a prefix, which is right for somebody
    # typing and wrong for a row that has already been chosen.
    one = str(counterpart or "").strip()
    if one:
        if post_user:
            terms["dealer_ids"] = [one]
        else:
            terms["post_users"] = [one]

    # A name is resolved to dealer numbers rather than matched in the visit
    # table, because the column that looked like the place for it -- `location`
    # -- is empty or the literal `NA` on every row.
    #
    # Resolved among the dealers THIS SUBJECT visited, never across the master.
    # `dealers_matching` scans 566,934 rows for a name: measured at 37 seconds,
    # which is not a search box. Two indexed lookups answer the better question
    # in a fraction of it -- and "the dealers this person visited" is what
    # somebody typing into a history means anyway.
    text = str(q or "").strip()
    if text and not text.isdigit():
        needle = text.lower()
        try:
            db = get_visit_db()
            visited = db.dealers_visited(
                emp_id=int(post_user) if post_user else None,
                dealer_id=dealer_id or None,
            )
            names = get_crm_directory().dealer_names(visited) if visited else {}
            matched = [
                number for number, name in names.items() if needle in str(name or "").lower()
            ]
            # INTERSECTED with the rail's choice, never replacing it: a name
            # typed while one dealer is selected means "within this one", and
            # overwriting would silently widen the list back to every dealer
            # whose name matches.
            chosen = terms.get("dealer_ids")
            terms["dealer_ids"] = (
                [one for one in matched if one in set(chosen)] if chosen else matched
            )
        except (VisitDatabaseError, ValueError) as exc:
            logger.warning("Could not resolve %r to dealer numbers: %s", text, exc)
            terms["dealer_ids"] = []

    if finding != "all":
        # A finding is by definition a photograph this service looked at, so
        # this narrows to the subset our tables call `refused` or `flagged`
        # rather than combining with `examined` -- which would let
        # `outcome=flagged&examined=never` ask for visits that are both a
        # finding and unexamined, whose only honest answer is none.
        links = _our_urls(post_user=post_user, dealer_id=dealer_id)
        if finding == "fraud":
            # Head office's word, not the check's: the photographs it ruled fraud.
            ruled = _ruled_fraud(links)
            terms["urls"] = [link for link in links if link in ruled]
        else:
            kinds = outcomes_for_urls(links)
            terms["urls"] = [link for link in links if kinds.get(link) == finding]
        terms["without_urls"] = False
    elif want != "all":
        terms["urls"] = _our_urls(post_user=post_user, dealer_id=dealer_id)
        terms["without_urls"] = want == "never"
    return terms


# --- the parts both histories share ------------------------------------------


def _visit_db():
    """The CRM handle, or the 503 every screen answers when there isn't one.

    Only for a route's own read of the CRM. The reads here that fall back to an
    empty answer call `get_visit_db()` themselves, inside their own `except`.
    """
    try:
        return get_visit_db()
    except VisitDatabaseError as exc:
        raise visit_db_unavailable(exc) from None


def _dealer_number(dealer_id: Optional[str]) -> None:
    """A blank dealer number is the caller's mistake: 400, before the CRM is asked.

    The visit database refuses it too, as a `VisitDatabaseError` -- which the shared
    handler can only call a 502, as it cannot tell this from a dead socket.
    """
    if not str(dealer_id or "").strip():
        raise HTTPException(status_code=400, detail="Supply a dealer number")


async def _in_threadpool(func, *args, **kwargs):
    """Every read here is blocking DBAPI work, so none of it runs on the loop."""
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(lambda: func(*args, **kwargs))


def _count(db, terms: dict) -> int:
    return db.visit_count(**terms)


def _decorate(db, visits, user_label: Optional[str]):
    """Turn visit rows into what the screen draws.

    Two lookups for the whole page rather than per row: the dealer names in one
    indexed `IN (...)`, and our own verdicts in one query keyed by URL. A history
    of fifty visits that asked per row would be a hundred round trips to two
    databases for one screen.
    """
    rows = [one for one in visits]
    dealer_ids = {str(one.dealer_id) for one in rows if one.dealer_id}
    names = {}
    if dealer_ids:
        try:
            names = get_crm_directory().dealer_names(dealer_ids)
        except (VisitDatabaseError, RecordDatabaseError) as exc:
            # A missing name is a missing name; the visit is still the answer.
            logger.warning("Could not read the dealer names for a history: %s", exc)

    urls = [one.source_url for one in rows if one.source_url]
    seen = _ours(urls)

    out = []
    for one in rows:
        ours = seen.get(one.source_url, {})
        stage, detail = _stage_of(ours, bool(one.source_url))
        out.append(
            VisitRow(
                dh_id=one.dh_id,
                visit_date=one.visit_date,
                entry_timestamp=one.entry_timestamp,
                dealer_id=one.dealer_id,
                dealer_name=names.get(str(one.dealer_id)) if one.dealer_id else None,
                post_user=one.post_user,
                user_label=user_label,
                location=one.location,
                latitude=one.latitude,
                longitude=one.longitude,
                source_url=one.source_url or "",
                verdict=ours.get("verdict"),
                reupload_required=ours.get("reupload_required"),
                fraud=ours.get("fraud"),
                stage=stage,
                stage_detail=detail,
                state=ours.get("state"),
                last_error=ours.get("last_error"),
                image_id=ours.get("image_id"),
                intake_id=ours.get("intake_id"),
                comparison_id=ours.get("comparison_id"),
            )
        )
    return out


def _ours(urls) -> dict:
    """What this service did with these particular photographs.

    Keyed by URL because that is the only key both databases share for one
    photograph. Our `dh_id` is populated on newer intake rows and null on the
    older ones, and `image_pipeline.post_user` is empty on all 245 rows it holds
    -- so joining on either would silently drop most of the history.

    Three tables, and they disagree about coverage on purpose: `image_pipeline`
    is the cursor across all six gates and only exists for photographs ingested
    since it was added, while `image_intake` and `image_comparisons` reach back
    further. `_stage_of` below is what reconciles them.
    """
    wanted = [url for url in urls if url]
    if not wanted:
        return {}
    from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled

    if not record_db_enabled():
        return {}
    placeholders = ", ".join(["%s"] * len(wanted))
    found: dict = {}
    try:
        db = get_record_db()
        # **Several rows per photograph, in both tables, and the row the driver
        # happens to return last must not be the one that decides.**
        # `image_intake` writes one row per CHECK, so a retaken photograph is
        # checked again; `image_comparisons` writes one row per PAIR, so one
        # upload weighed against eighteen candidates is eighteen rows.
        #
        # Assigning per row made the answer depend on row order: a photograph
        # flagged against one candidate and clean against the next read back as
        # clean or as flagged depending on which pair came last. So the latest
        # check supplies the identifiers, a refusal ANYWHERE is a refusal, and
        # the WORST comparison wins -- which is what `history.outcomes_for_urls`
        # and `coverage_for` already count, so the three now agree.
        for row in db.select(
            f"SELECT source_url, verdict, reupload_required, intake_id, image_id "
            f"FROM image_intake WHERE source_url IN ({placeholders}) "
            f"ORDER BY checked_at NULLS FIRST",
            tuple(wanted),
        ):
            at = found.setdefault(row["source_url"], {})
            at["verdict"] = row.get("verdict") or at.get("verdict") or None
            at["intake_id"] = row.get("intake_id") or at.get("intake_id") or None
            at["image_id"] = row.get("image_id") or at.get("image_id") or None
            refused = (
                None if row.get("reupload_required") is None
                else bool(row["reupload_required"])
            )
            if at.get("reupload_required") is not True:
                at["reupload_required"] = refused if refused is not None                     else at.get("reupload_required")
        for row in db.select(
            f"SELECT left_url, fraud, comparison_id FROM image_comparisons "
            f"WHERE left_url IN ({placeholders})",
            tuple(wanted),
        ):
            at = found.setdefault(row["left_url"], {})
            word = str(row.get("fraud") or "").strip().lower()
            if _WORSE.get(word, 0) >= _WORSE.get(
                str(at.get("fraud") or "").strip().lower(), 0
            ):
                at["fraud"] = row.get("fraud") or at.get("fraud") or None
                at["comparison_id"] = row.get("comparison_id") or at.get("comparison_id")
        # Last, so its `image_id` wins: the pipeline row is the one the Workflow
        # screen is keyed by, and an intake row written before that table existed
        # may carry a different id for the same photograph.
        for row in db.select(
            f"SELECT source_url, state, image_id, last_error FROM image_pipeline "
            f"WHERE source_url IN ({placeholders})",
            tuple(wanted),
        ):
            at = found.setdefault(row["source_url"], {})
            at["state"] = row.get("state") or None
            at["last_error"] = row.get("last_error") or None
            if row.get("image_id"):
                at["image_id"] = row["image_id"]
    except RecordDatabaseError as exc:
        logger.warning("Could not read what we did with a history's photographs: %s", exc)
        return found
    return found


def _stage_of(ours: dict, has_url: bool) -> tuple:
    """Where one photograph got to, as one word, and why that word.

    Returns `(stage, detail)`. The vocabulary is deliberately small and is NOT
    `pipeline_record.STATES`: this column answers "what happened to it" for a
    reader scanning a person's filing, where nine gate names is more than the
    question needs. The mapping is here rather than in the browser so one
    vocabulary exists in one language.

      no_photo      the visit carries no selfie link at all
      not_examined  nothing in our three tables mentions it -- the common case,
                    and it must not read as a pass
      refused       gate 2 turned it away
      in_hand       it is somewhere in the pipeline and still moving
      flagged       a comparison came back fraud or suspected
      examined      looked at, and nothing said otherwise
      finished      a floor reading exists -- the only state where this service
                    delivered what it is for

    `not_examined` beside a name is the reason this whole column exists: a
    person's history is mostly photographs nobody looked at, and a blank cell
    there would read as a clean one.
    """
    if not has_url:
        return "no_photo", "The visit was filed without a selfie link."
    if not ours:
        return "not_examined", "No photograph from this visit has been through the pipeline."

    state = (ours.get("state") or "").strip().lower()
    fraud = (ours.get("fraud") or "").strip().lower()
    refused = ours.get("reupload_required") is True

    if state == "staged":
        return "finished", "A floor reading was produced from this photograph."
    if state == "closed":
        return "flagged", "Head office upheld the flag; the pipeline is finished with it."
    if state == "rejected_local":
        return "refused", "The bytes were refused before anything was spent on them."
    if state in ("held",) or refused:
        return "refused", "Gate 2 turned it away, so it never entered the corpus."
    if fraud in ("fraud", "suspected"):
        return "flagged", f"The comparison came back {fraud}."
    if state in ("described", "released", "queued_fraud", "in_review"):
        return "in_hand", f"In the pipeline at `{state}` and still moving."
    if state == "cleared":
        return "examined", "Through the fraud check, waiting on a floor reading."
    if ours.get("comparison_id"):
        return "examined", "Compared against the corpus; nothing was flagged."
    if ours.get("intake_id"):
        return "examined", "Read at the front door and let through."
    return "not_examined", "No photograph from this visit has been through the pipeline."

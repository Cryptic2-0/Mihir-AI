"""Endpoints for per-floor construction stage detection.

These endpoints expose the per-floor construction stage detection pipeline:
- Running the pipeline over uploads that passed the verdict gate
- Querying stored floor readings from the dedicated stage database
- Looking up CRM floor estimates for a dealer
"""
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.floor_stage_record import (
    get_floor_reading_store,
    get_project_floor_store,
    stage_db_enabled,
)
from app.core.floor_stage_source import reconcile as reconcile_stage_readings
from app.core.floor_stage_source import run as run_stage_source
from app.core.project_floors import read_floors
from app.core.stage_db import StageDatabaseError
from app.core.record_db import RecordDatabaseError
from app.models.schemas import (
    FloorReadingListResponse,
    FloorReadingModel,
    FloorReadingRunResponse,
    ProjectFloorModel,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# A 503 or a 500 here never carries the exception's text: a driver error holds the
# host, the port and the account, and a failed statement holds the SQL. The full
# error is logged where each one is raised; a client is told which part failed.
_DATABASE_DOWN = "The database behind the floor readings could not answer."


@router.post(
    "/floor-readings/run",
    response_model=FloorReadingRunResponse,
    status_code=status.HTTP_200_OK,
    tags=["Construction stage detection"],
)
async def run_stage_detection(
    limit: int = Query(200, ge=1, le=2000, description="Max candidate uploads to process"),
    dealer_id: Optional[str] = Query(None, description="Limit run to one dealer's uploads"),
    since: Optional[str] = Query(None, description="ISO timestamp: only process comparisons after this"),
    store: bool = Query(True, description="Save readings to the stage database (false for dry run)"),
):
    """Run stage detection over uploads that passed the verdict gate.

    Only uploads with a verdict of 'no_evidence' or 'indeterminate' fraud are
    admitted. Resolves the headline construction stage using the topmost floor
    with work outstanding against the CRM floor estimate from recomend_project_tbl.
    """
    try:
        report = await run_in_threadpool(
            run_stage_source,
            limit=limit,
            dealer_id=dealer_id,
            since=since,
            store=store,
        )
        readings = await run_in_threadpool(_with_crm, list(report.readings))
        return FloorReadingRunResponse(
            candidates=report.candidates,
            read=report.read,
            written=report.written,
            dropped=dict(report.dropped),
            readings=[FloorReadingModel(**row) for row in readings],
            message=report.message,
        )
    except Exception as exc:
        logger.exception("Stage detection run failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stage detection run failed.",
        ) from None


def _with_declared_stage(rows: list) -> list:
    """Say what the CRM's stage keys MEAN, not what number they are.

    Two columns of the reading are keys into `stages_construction_tbl` and both
    are resolved here: `crm_current_stage` (`proCurrentStatus`, what a field
    employee declared) and `floor_estimate_raw` (`total_floor`, which the floor
    count is decoded from).

    `crm_current_stage` is `proCurrentStatus`: a number a field employee picked
    against `stages_construction_tbl`, stored and -- until now -- shown as a
    number. This resolves it through that table, which is ten static rows read
    once per process.

    Two facts come out of it that a reader needs:

      * `status = 1` means the CRM has RETIRED that stage, and all four retired
        rows are the ones naming an actual construction stage (Foundation,
        Brickwork, Shuttering, Roof Casting). A declaration carrying one is an
        answer nobody may choose any more;
      * every LIVE row is a floor count wearing a stage's name -- id 7 is
        "3rd Floor (G+3)" with `floor` 4 -- so a live declaration is really a
        claim about how many floors, directly comparable with what the
        photographs showed.

    Never raises. A label is a label: a CRM that cannot be reached costs the
    words and leaves the id, rather than taking the screen down.
    """
    if not rows:
        return rows
    # BOTH keys into that table, not just the declaration. `total_floor` is the
    # other one, and leaving it as "6 (a key, not a count)" was the digit still
    # on the screen after the declaration had been given its words.
    wanted = {
        row.get(name)
        for row in rows
        for name in ("crm_current_stage", "floor_estimate_raw")
        if row.get(name)
    }
    if not wanted:
        return rows
    try:
        from app.core.visit_db import get_visit_db

        stages = get_visit_db().construction_stages()
    except Exception as exc:  # noqa: BLE001 -- a label must not fail a list
        logger.warning("Could not read the CRM stage vocabulary: %s", exc)
        return rows

    for row in rows:
        found = stages.get(row.get("crm_current_stage"))
        if found:
            row["crm_current_stage_label"] = found["stage"]
            row["crm_current_stage_floors"] = found["floors"]
            row["crm_current_stage_redundant"] = found["redundant"]
        estimate = stages.get(row.get("floor_estimate_raw"))
        if estimate:
            row["floor_estimate_raw_label"] = estimate["stage"]
    return rows


def _with_priority(store, rows: list) -> list:
    """Each reading with its site's priority label. Call it through the threadpool.

    The label is worked out over every reading of the account, not the page, with
    the two numbers the live verdict rule set holds -- see
    `app/core/site_priority.py`. Decoration, so never fatal: a failure leaves the
    rows without it.
    """
    try:
        from app.core.site_priority import points_from_readings, priority_of, settings_of
        from app.core.verdict_rule_store import active_rule_set

        bars = settings_of(active_rule_set()[0])
        history = store.stage_history(row.get("dealer_id") for row in rows)
        found = {dealer: priority_of(points_from_readings(readings), **bars)
                 for dealer, readings in history.items()}
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        logger.warning("Could not work out the priority labels: %s", exc)
        return rows
    for row in rows:
        row["priority"] = found.get(str(row.get("dealer_id") or "").strip())
    return rows


def _with_crm(rows: list) -> list:
    """Both CRM decorations for a page of readings. Call it through the threadpool.

    One function so a route has one thing to hand over. Each half opens a
    connection to the CRM's MySQL, and called straight from an `async def` route
    that connection is made on the event loop -- so while it waits, nothing else
    is answered, `/v1/health` included. Measured on a container that could not
    reach the CRM: one `GET /progress/floor-readings` silenced `/v1/health` for
    forty seconds, two DB_CONNECT_TIMEOUTs back to back.

    None of them raises, so this does not either. An unreachable CRM still costs
    the request those forty seconds; it no longer costs every other request them.
    """
    return _with_filer(_with_tmt(_with_declared_stage(rows)))


def _with_filer(rows: list) -> list:
    """Name the employee who filed each reading's visit, as `post_user`.

    A reading carries no employee. One keyed by its visit (`dh:<dh_id>`) is
    asked of the CRM, once for the page -- `filers_of` is a primary-key `IN` on
    `dealerhistory`. One with no visit key (the readings written before the
    `dh:` subject, about half of stage's) is found by its link in `visit_points`,
    our indexed copy of the CRM's visits: the CRM itself would scan 3.3M rows
    for it. Never raises: a store that cannot be read costs the column, not
    the screen.
    """
    by_visit, by_link = {}, {}
    for row in rows:
        subject = str(row.get("subject") or "")
        if subject.startswith("dh:") and subject[3:].isdigit():
            by_visit[id(row)] = int(subject[3:])
        elif row.get("source_url"):
            by_link[id(row)] = str(row["source_url"])
    found = {}
    if by_visit:
        try:
            from app.core.visit_db import get_visit_db

            filers = get_visit_db().filers_of(set(by_visit.values()))
            found.update({key: (filers.get(dh_id) or {}).get("post_user") for key, dh_id in by_visit.items()})
        except Exception as exc:  # noqa: BLE001 -- the reading stands without its filer
            logger.warning("Could not read who filed %d visit(s): %s", len(by_visit), exc)
    if by_link:
        try:
            from app.core.record_db import get_record_db

            points = get_record_db().select(
                "SELECT source_url, post_user FROM visit_points WHERE source_url = ANY(%s)",
                (sorted(set(by_link.values())),))
            users = {point["source_url"]: point["post_user"] for point in points}
            found.update({key: users.get(link) for key, link in by_link.items()})
        except Exception as exc:  # noqa: BLE001 -- the reading stands without its filer
            logger.warning("Could not read who filed %d older reading(s): %s", len(by_link), exc)
    for row in rows:
        user = (found.get(id(row)) or "").strip()
        if user:
            row["post_user"] = user
    return rows


def _with_tmt(rows: list) -> list:
    """Attach the outstanding TMT requirement to each reading.

    One primary-key read for the whole page -- `project_sites` resolves every
    distinct `project_id` at once -- and then pure arithmetic per row. Nothing
    is spent and nothing is written.

    **The floor count prefers the reading's own.** `floors_estimated` is already
    resolved on the row through the `total_floor` join, and falling back to the
    project only covers a reading written before that was filled in.

    Never raises: a forecast is a figure beside a reading, and a CRM that cannot
    be reached must cost the figure rather than the screen. `tmt` stays null and
    the reading is returned as it was.
    """
    if not rows:
        return rows
    project_ids = {row.get("project_id") for row in rows if row.get("project_id")}
    sites = {}
    if project_ids:
        try:
            from app.core.crm_directory import get_crm_directory

            # Our copy of the CRM's projects, not the CRM: see crm_directory.
            sites = get_crm_directory().project_sites(project_ids)
        except Exception as exc:  # noqa: BLE001 -- a figure must not fail a list
            logger.warning("Could not read the project sites for a TMT forecast: %s", exc)
            sites = {}

    from app.core.tmt import forecast

    for row in rows:
        site = sites.get(str(row.get("project_id") or "")) or {}
        area = site.get("area_sqft")
        floors = row.get("floors_estimated") or site.get("floors_estimated")
        if area is None and not site:
            # No project behind the reading at all: null rather than a `why`,
            # because nothing was even looked up. The screen says so.
            row["tmt"] = None
            continue
        row["tmt"] = forecast(
            area_sqft=area,
            floors=floors,
            stage=row.get("headline_stage"),
            floor=row.get("headline_floor"),
        ).to_dict()
    return rows


_ELIGIBILITY_BATCH_SIZE = 500


def _visible_readings(store, limit=50, offset=0, **filters):
    """Count authorized keys, loading full payloads only for the requested page.

    The two stores are separate databases, so the queue reconciles persisted
    readings later. Each response checks the current record-database gate in
    bounded batches; eligibility is never cached between requests.
    """
    from app.core.floor_stage_source import candidates
    from app.core.record_db import RecordDatabaseError
    total, page_keys, after = 0, [], None
    while True:
        keys = store.key_page(limit=_ELIGIBILITY_BATCH_SIZE, after=after, **filters)
        if not keys:
            break
        failures = []
        allowed = {(one.image_id, one.subject) for one in candidates(
            image_ids={row["image_id"] for row in keys},
            filing_keys=[(row["image_id"], row.get("subject") or "") for row in keys],
            subject=filters.get("subject"), failures=failures,
        )}
        if failures:
            raise RecordDatabaseError("The stage eligibility gate is unavailable")
        for row in keys:
            key = (row["image_id"], row.get("subject") or "")
            if key in allowed:
                if offset <= total < offset + limit:
                    page_keys.append(key)
                total += 1
        after = keys[-1]
        if len(keys) < _ELIGIBILITY_BATCH_SIZE:
            break
    return total, store.get_many(page_keys, **filters) if page_keys else []


@router.get(
    "/floor-readings",
    response_model=FloorReadingListResponse,
    status_code=status.HTTP_200_OK,
    tags=["Construction stage detection"],
)
async def list_floor_readings(
    subject: Optional[str] = Query(None, description="Exact filing subject"),
    dealer_id: Optional[str] = Query(None, description="Filter by dealer ID"),
    stage: Optional[str] = Query(None, description="Filter by headline stage"),
    image_id: Optional[str] = Query(
        None,
        description="Narrow to ONE photograph. What a screen following a single upload "
                    "through the pipeline asks with -- without it the only way to get that "
                    "upload's reading is to page the table, and taking the newest row "
                    "instead shows a reading of somebody else's photograph.",
    ),
    source_url: Optional[str] = Query(
        None,
        description="Narrow to the reading made from ONE link. Use this rather than "
                    "`image_id` when following an upload you filed: the caller has the link, "
                    "and the verdict row's `left_image_id` is empty on every row measured, so "
                    "there is nothing to chain through to the corpus id.",
    ),
    limit: int = Query(50, ge=1, le=500, description="Page size"),
    offset: int = Query(0, ge=0, description="Page offset"),
):
    """List stored floor readings from the stage database."""
    if not stage_db_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stage database is not configured. Set STAGE_DB_HOST to enable storage.",
        )

    try:
        store = get_floor_reading_store()
        total = await run_in_threadpool(
            store.count, dealer_id=dealer_id, headline_stage=stage, image_id=image_id,
            source_url=source_url, subject=subject,
        )
        # **Every photograph that passes the verdict gate is on this screen,
        # always -- and that is enforced here rather than hoped for.**
        #
        # This used to fire on `total == 0`, so it ran once on a fresh install and
        # never again: every upload filed afterwards had no reading for ever
        # (measured -- readings existed for decoys up to 900000020 and none for
        # 900000021-23, so the Workflow screen could never reach its fourth step).
        # Widening it to "any empty result" fixed the scoped lookup and still left
        # the unfiltered list alone, which is the one this screen actually asks.
        #
        # `reconcile` is the rule itself: it reads which photographs pass the gate,
        # which have readings, and closes the difference. An upload that was never
        # flagged, and one that was flagged and then ticked by a reviewer, both
        # pass -- so both are here, whatever wrote the comparison and whether or
        # not anyone has pressed Run.
        #
        # Safe to run on a read, which is unusual and worth stating: the stage read
        # is arithmetic over answers already bought -- no model call, no spend --
        # and it upserts by `image_id`, so repeating it rewrites rather than
        # duplicates. Measured: 0.4s once the corpus is settled, because photographs
        # that cannot produce a reading are remembered instead of re-read on every
        # load. It ADDS and never removes; taking a reading away belongs to
        # `refresh_for_image`, which a reviewer's press calls with one id.
        #
        # **Off the request path when the background loop runs it.** The
        # reconcile can cost a ~4 s scan of the CRM's visit table, and it ran on
        # every open of this screen. `app/core/background.py` now queues a stage
        # job for each missing reading every STAGE_CATCHUP_EVERY_S, the stage
        # worker writes it, and this list reads what is there. Two cases still
        # run it here: no background loop at all, and a lookup of ONE upload that
        # came back empty -- the Workflow screen asking for a photograph filed a
        # moment ago, which should not wait ten minutes for its reading.
        from app.core import background

        settings = get_settings()
        looped = background.running() > 0 and float(settings.stage_catchup_every_s) > 0
        scoped = bool(image_id or source_url)
        settled = background.last_stage_catchup() or {}
        try:
            if not looped or (scoped and total == 0):
                settled = await run_in_threadpool(reconcile_stage_readings)
            if settled.get("written") and (not looped or scoped):
                total = await run_in_threadpool(
                    store.count,
                    dealer_id=dealer_id,
                    headline_stage=stage,
                    image_id=image_id,
                    source_url=source_url,
                    subject=subject,
                )
        except Exception as auto_exc:
            logger.warning("Stage readings could not be reconciled: %s", auto_exc)

        total, items = await run_in_threadpool(
            _visible_readings, store, limit=limit, offset=offset,
            dealer_id=dealer_id, headline_stage=stage,
            image_id=image_id, source_url=source_url, subject=subject,
        )
        # What the reconciliation found, reported rather than swallowed. A
        # photograph that passes the gate and yields no reading is an explained
        # absence, and a screen that cannot see the count has no way to explain
        # it. Missing when the reconcile itself failed -- None says "not known",
        # which is not the same as zero.
        unread = settled.get("missing")
        items = await run_in_threadpool(_with_crm, items)
        items = await run_in_threadpool(_with_priority, store, items)
        return FloorReadingListResponse(
            total=total,
            items=[FloorReadingModel(**row) for row in items],
            limit=limit,
            offset=offset,
            passed_gate=settled.get("passed"),
            unread=unread,
            unread_note=str(settled.get("message") or "") if unread else "",
        )
    except (StageDatabaseError, RecordDatabaseError) as exc:
        logger.error("Stage database error listing floor readings: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_DATABASE_DOWN,
        ) from None
    except Exception as exc:
        logger.exception("Listing floor readings failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Listing floor readings failed.",
        ) from None


@router.get(
    "/floor-readings/{image_id}",
    response_model=FloorReadingModel,
    status_code=status.HTTP_200_OK,
    tags=["Construction stage detection"],
)
async def get_floor_reading(image_id: str, subject: str = ""):
    """Retrieve a single image's floor reading from the stage database."""
    if not stage_db_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stage database is not configured. Set STAGE_DB_HOST to enable storage.",
        )

    try:
        store = get_floor_reading_store()
        _, visible = await run_in_threadpool(
            _visible_readings, store, limit=1, image_id=image_id, subject=subject,
        )
        reading = visible[0] if visible else None
        if not reading:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No floor reading found for image {image_id}",
            )
        decorated = await run_in_threadpool(_with_crm, [reading])
        return FloorReadingModel(**decorated[0])
    except HTTPException:
        raise
    except (StageDatabaseError, RecordDatabaseError) as exc:
        logger.error("Stage database error reading the floor reading for %s: %s", image_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_DATABASE_DOWN,
        ) from None
    except Exception as exc:
        logger.exception("Reading floor reading for %s failed: %s", image_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not retrieve floor reading.",
        ) from None


@router.get(
    "/dealers/{dealer_id}/floors",
    response_model=ProjectFloorModel,
    status_code=status.HTTP_200_OK,
    tags=["Construction stage detection"],
)
async def get_dealer_floors(dealer_id: str):
    """Retrieve the CRM floor estimate for a dealer.

    Reads from the cached project_floors table in the stage database if present;
    falls back to reading live from the CRM MySQL if not yet cached.
    """
    if stage_db_enabled():
        try:
            store = get_project_floor_store()
            cached = await run_in_threadpool(store.get, dealer_id)
            if cached:
                return ProjectFloorModel(**cached)
        except Exception as exc:
            logger.warning("Cached project floor lookup failed for %s: %s", dealer_id, exc)

    # Live CRM read
    try:
        estimates = await run_in_threadpool(read_floors, [dealer_id])
        estimate = estimates.get(dealer_id)
        if not estimate:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No project floor estimate found for dealer {dealer_id}",
            )
        return ProjectFloorModel(
            dealer_id=dealer_id,
            project_id=estimate.project_id,
            project_date=estimate.project_date,
            total_floor_raw=estimate.total_floor_raw,
            floors_estimated=estimate.floors_estimated,
            noof_floor=estimate.noof_floor,
            pro_current_status=estimate.pro_current_status,
            project_count=estimate.project_count,
            account_type_id=estimate.account_type_id,
            message=estimate.message,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("CRM floor estimate lookup failed for %s: %s", dealer_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not read CRM floor estimate.",
        ) from None

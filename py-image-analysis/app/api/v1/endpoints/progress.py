"""Construction progress: what a site is at, and how it got there.

Three routes, and none of them spends anything. Every vision answer behind these
numbers was paid for once when the image was ingested and is read back out of
`image_scenes`; the only remote work is two indexed lookups into the CRM's MySQL
for the visits and the account. So a reading can be recomputed as often as
anyone likes, and the whole corpus re-read when the weighting changes.

    GET /progress/stages    the ladder, and whether a completion model is set
    GET /progress/dealer    one account's sites, each with a stage and timeline
    GET /progress/summary   the stage mix across the corpus, and by month

`/stages` is worth calling first. It is where a caller learns that
`completion_pct` will come back null -- `STAGE_COMPLETION_PCT` ships blank
because what a stage is worth as a percentage of a finished building is a
commercial judgement nobody has made yet -- rather than discovering it a hundred
sites later. See app/core/stage_model.py.
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.site_progress import (
    CONFIDENCE_WEIGHT,
    DROP_REASONS,
    QUALITY_WEIGHT,
    DealerProgress,
    SiteCluster,
    SiteProgressError,
    read_dealer,
    stage_summary,
)
from app.core.stage_model import (
    completion_model,
    legacy_stages,
    off_ladder_answers,
    stage_count,
)
from app.core.visit_db import VisitDatabaseError, get_visit_db, window_date
from app.models.schemas import (
    DealerProfileModel,
    DealerProgressResponse,
    ForecastModel,
    ScopeModel,
    SiteProgressModel,
    SlotPointModel,
    SlotReadingModel,
    StageIndicators,
    StageMasterResponse,
    StageMasterRow,
    StageReadingModel,
    StageSummaryResponse,
    TimelinePointModel,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _checked_dates(date_from: Optional[str], date_to: Optional[str]) -> None:
    """Reject a malformed date here, so it is a 400 and not an empty window."""
    for value, field in ((date_from, "date_from"), (date_to, "date_to")):
        if value:
            try:
                window_date(value, field)
            except VisitDatabaseError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None


def _visit_db_or_503():
    """The visit database handle, or the reason there isn't one.

    503 rather than 500 for both a missing DB_HOST and an unreachable host: the
    service itself is fine, and a screen that asks this can say so.
    """
    try:
        return get_visit_db()
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


def _renamed() -> Dict[str, str]:
    """Every former name of a live stage, pointing at what it is called now."""
    from app.core.stage_ladder import current

    ladder = current()
    return {
        alias: stage.name
        for stage in ladder.rungs + ladder.off
        for alias in stage.aliases
        if alias != stage.name
    }


@router.get(
    "/stages",
    response_model=StageMasterResponse,
    status_code=status.HTTP_200_OK,
    tags=["Construction progress"],
)
def stages():
    """The construction-stage ladder, and the weighting every reading uses.

    A plain `def` on purpose: the ladder is read from the record database when
    its short cache has lapsed, and FastAPI runs a `def` route in the threadpool,
    so that read can never stall every other request on the event loop.

    A configurable master list, in the sense that matters: the stage *names* are
    the closed enum every image in the corpus was already asked against -- change
    them and 59,000 answers stop matching -- and the numbers attached to them are
    the part configuration decides.

    `completion_configured` false, which is the shipped state, means every
    `completion_pct` in every other response will be null. `problems` carries any
    complaint about `STAGE_COMPLETION_PCT`: a stage that is not on the ladder, a
    value that is not a number, or percentages that run backwards along it. They
    are reported rather than raised, because a typo in one setting should not
    take this route down with it.

    The rest describes the other reading: the four stages every site is placed
    among, how the seven recorded rungs collapse into them, and the two numbers
    that decide whether a project is small, medium or large.
    """
    from app.core.scope_model import (
        FOOTPRINT_BANDS,
        FOOTPRINT_SQFT,
        SIZE_CLASSES,
        SIZE_THRESHOLDS,
        SLOT_RUNGS,
        SLOTS,
        STRUCTURAL_SYSTEMS,
        WORKS,
        slot_for_rung,
    )

    model = completion_model()
    return StageMasterResponse(
        stages=[StageMasterRow(**row) for row in model.table()],
        stage_count=stage_count(),
        # The ANSWERABLE half only. Retired and deleted stages are served apart:
        # a caller building a stage filter off this list would otherwise offer
        # `roof_slab` as a live choice for a question the model no longer answers.
        off_ladder=list(off_ladder_answers()),
        legacy_stages=list(legacy_stages()),
        renamed=_renamed(),
        completion_configured=model.configured,
        completion_basis=model.basis,
        problems=list(model.problems),
        confidence_weights=dict(CONFIDENCE_WEIGHT),
        quality_weights=dict(QUALITY_WEIGHT),
        drop_reasons=list(DROP_REASONS),
        slots=list(SLOTS),
        # Off the stage rows, so a stage added at runtime appears here with the
        # phase it carries or inherits. `SLOT_RUNGS` is only the seed now.
        slot_rungs={
            system: {
                rung: phase for rung in model.rungs
                if (phase := slot_for_rung(rung, system)) is not None
            }
            for system in SLOT_RUNGS
        },
        structural_systems=list(STRUCTURAL_SYSTEMS),
        slot_works=WORKS,
        footprint_bands=list(FOOTPRINT_BANDS),
        footprint_sqft=dict(FOOTPRINT_SQFT),
        size_classes=list(SIZE_CLASSES),
        size_thresholds_sqft=list(SIZE_THRESHOLDS),
    )


async def _forecasts_for(report: DealerProgress) -> Dict[str, Any]:
    """A forecast per site, or nothing at all. Never raises into the response.

    **One call per site, and the sites are done one at a time.** Not a
    concurrency oversight: everything that talks to Gemini in this service runs
    sequentially, and a Mason/Contractor with nine clusters would otherwise open
    nine simultaneous calls against a free-tier quota to answer one request.

    A failure here degrades the site to `available: false` with the reason on it
    and leaves the rest of the response intact. The scope and the four-stage
    reading are already computed and cost nothing; losing the network must not
    cost them too.
    """
    from app.core.site_forecast import (
        GeminiForecastClient,
        build_brief,
        forecast_enabled,
        unavailable,
    )

    if not forecast_enabled():
        return {}

    every = [*report.sites, *([report.unlocated] if report.unlocated is not None else [])]
    if not every:
        return {}

    found: Dict[str, Any] = {}
    client = GeminiForecastClient()
    try:
        for cluster in every:
            brief = build_brief(cluster)
            if not brief.assessable:
                found[cluster.site_id] = unavailable(
                    cluster.site_id,
                    "No stage could be read for this site, so there is nothing to "
                    "estimate a duration from.",
                )
                continue
            try:
                found[cluster.site_id] = await client.forecast(brief)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Forecast failed for site %s: %s", cluster.site_id, exc)
                found[cluster.site_id] = unavailable(
                    cluster.site_id, f"The forecast could not be produced: {exc}"
                )
    finally:
        closer = getattr(client, "aclose", None) or getattr(client, "close", None)
        if closer is not None:
            try:
                result = closer()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.debug("Closing the forecast client failed", exc_info=True)
    return found


def _site_model(
    cluster: SiteCluster,
    with_timeline: bool,
    forecast: Optional[Any] = None,
) -> SiteProgressModel:
    """One cluster as its response model."""
    reading = cluster.reading
    scope = cluster.scope
    slot = cluster.slot_reading
    return SiteProgressModel(
        site_id=cluster.site_id,
        dealer_id=cluster.dealer_id,
        index=cluster.index,
        latitude=cluster.latitude,
        longitude=cluster.longitude,
        radius_m=cluster.radius_m,
        visits=cluster.visits,
        visits_with_photo=cluster.visits_with_photo,
        first_visit=cluster.first_visit,
        last_visit=cluster.last_visit,
        days_in_stage=cluster.days_in_stage,
        days_in_slot=cluster.days_in_slot,
        slot_days_observed=dict(cluster.slot_days_observed),
        scope=ScopeModel(**scope.to_dict()) if scope is not None else None,
        slot_reading=SlotReadingModel(**slot.to_dict()),
        forecast=ForecastModel(**forecast.to_dict()) if forecast is not None else None,
        declared_running_sites=cluster.declared_running_sites,
        reading=StageReadingModel(
            stage=reading.stage,
            label=reading.label,
            confidence=round(reading.confidence, 4),
            stage_index=reading.stage_index,
            stage_count=reading.stage_count,
            completion_pct=reading.completion_pct,
            completion_basis=reading.completion_basis,
            images_read=reading.images_read,
            images_counted=reading.images_counted,
            votes={stage: round(weight, 6) for stage, weight in reading.votes.items()},
            dropped=dict(reading.dropped),
            indicators=StageIndicators(**reading.indicators.to_dict()),
            recency_half_life_days=reading.recency_half_life_days,
            message=reading.message,
        ),
        timeline=(
            [TimelinePointModel(**point.to_dict()) for point in cluster.points]
            if with_timeline
            else []
        ),
        slot_timeline=(
            [SlotPointModel(**point.to_dict()) for point in cluster.slot_points]
            if with_timeline
            else []
        ),
    )


def _progress_response(
    report: DealerProgress,
    with_timeline: bool,
    forecasts: Optional[Dict[str, Any]] = None,
) -> DealerProgressResponse:
    profile = report.profile
    found = forecasts or {}
    return DealerProgressResponse(
        dealer_id=report.dealer_id,
        profile=DealerProfileModel(**profile.to_dict()) if profile is not None else None,
        sites=[
            _site_model(site, with_timeline, found.get(site.site_id)) for site in report.sites
        ],
        unlocated=(
            _site_model(
                report.unlocated, with_timeline, found.get(report.unlocated.site_id)
            )
            if report.unlocated is not None else None
        ),
        visits_read=report.visits_read,
        images_read=report.images_read,
        cluster_radius_m=report.cluster_radius_m,
        truncated=report.truncated,
        date_from=report.date_from,
        date_to=report.date_to,
        timings_ms=dict(report.timings_ms),
        message=report.message,
    )


@router.get(
    "/dealer",
    response_model=DealerProgressResponse,
    status_code=status.HTTP_200_OK,
    tags=["Construction progress"],
)
async def dealer_progress(
    dealer_id: str = Query(..., description="The account number, as `dealerhistory.dealer_id`"),
    date_from: Optional[str] = Query(
        None, description="Earliest visit date, YYYY-MM-DD. Raised to DB_MIN_DATE if below it."
    ),
    date_to: Optional[str] = Query(None, description="Latest visit date, YYYY-MM-DD, inclusive"),
    cluster_radius_m: Optional[float] = Query(
        None, ge=0, le=25_000,
        description="How far apart two visits can be and still be one site. Defaults to "
                    "SITE_CLUSTER_RADIUS_M. Single-linkage, so this is the join distance, not "
                    "a site's diameter.",
    ),
    half_life_days: Optional[float] = Query(
        None, ge=0, le=3650,
        description="The half-life of a photograph as evidence of the current stage, in days, "
                    "measured back from the newest photograph of that site. 0 turns the decay "
                    "off. Defaults to SITE_RECENCY_HALF_LIFE_DAYS.",
    ),
    timeline: bool = Query(
        True, description="Include the day-by-day history. False returns the consolidated "
                          "reading alone, which is the smaller answer for a list screen."
    ),
    forecast: bool = Query(
        False,
        description="Estimate how long the next stage should take, and whether this site is "
                    "taking longer than it should. **This is the only part of the response "
                    "that spends anything**: one text-only Gemini call per site, no "
                    "photographs sent. Off by default, and ignored entirely unless "
                    "FORECAST_ENABLED is on. The scope and the four-stage reading are "
                    "returned either way -- they are arithmetic over stored answers.",
    ),
):
    """One account's sites, each with a consolidated stage and its timeline.

    **A site here is derived, not read.** The CRM database was checked end to
    end and holds no site identifier -- `lead_id` is 0 on all but a handful of
    3.17M rows, `project_priority_status` is null on 95% of them, and the account
    type named `Project` is disabled with no accounts of it. So a site is one
    `dealer_id` plus one cluster of visit coordinates no wider than
    `cluster_radius_m`, and `site_id` says so.

    That second half is not decoration. An IHB OWNER -- the largest account type
    at 351,080 -- is one house, and their cluster count comes back 1. A
    Mason/Contractor works several sites at once, and a year of their visits is
    several buildings; without the clustering they would be averaged into one
    reading of a building that does not exist.

    Read `reading.dropped` before `reading.stage`. A stage consolidated from two
    photographs out of eleven is a different claim from one consolidated from
    all eleven, and the counts are the only place that shows.

    **Two determinations come back before any duration.** `scope` is how big the
    project is -- a footprint band times a storey count, giving a gross area and
    a size class. `slot_reading` is which of four stages it has reached. Neither
    answers "how long" on its own, which is why both are made: a site at
    `structure` is weeks from the next stage if it is a single room and months if
    it is four floors over a large footprint.

    `reading` is the seven-rung answer this route has always given, kept
    unchanged beside them. See app/core/scope_model.py.
    """
    _checked_dates(date_from, date_to)
    visit_db = _visit_db_or_503()

    try:
        report = await run_in_threadpool(
            read_dealer,
            dealer_id,
            date_from=date_from,
            date_to=date_to,
            cluster_radius_m=cluster_radius_m,
            half_life_days=half_life_days,
            visit_db=visit_db,
        )
    except SiteProgressError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except VisitDatabaseError as exc:
        # The account's visits could not be read. 502 rather than 503: the
        # configuration is fine and the query failed, which is a different thing
        # for a caller to retry.
        raise HTTPException(status_code=502, detail=str(exc)) from None

    forecasts = await _forecasts_for(report) if forecast else {}
    return _progress_response(report, timeline, forecasts)


@router.get(
    "/dealers",
    response_model=List[DealerProgressResponse],
    status_code=status.HTTP_200_OK,
    tags=["Construction progress"],
)
async def dealers_progress(
    dealer_id: List[str] = Query(
        ..., description="Repeat the parameter once per account: "
                         "`?dealer_id=58465&dealer_id=53151`"
    ),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    timeline: bool = Query(False, description="Off by default here: a list screen wants the "
                                              "readings, not every account's whole history"),
):
    """Several accounts in one request, for a project-level list.

    Each account is a separate indexed lookup into somebody else's production
    MySQL, so the list is capped at `PROGRESS_MAX_DEALERS` and a longer one is
    refused rather than served slowly. They are read one after another for the
    same reason -- every other batch path in this service runs sequentially, and
    fanning out onto the CRM's database is not ours to do.

    An account that fails to read is not dropped: it comes back with its own
    `message` and no sites, because a list where one row silently vanished is
    worse than one where it says why.
    """
    _checked_dates(date_from, date_to)
    visit_db = _visit_db_or_503()

    wanted: List[str] = []
    for value in dealer_id:
        number = str(value or "").strip()
        if number and number not in wanted:
            wanted.append(number)
    if not wanted:
        raise HTTPException(status_code=400, detail="Supply at least one dealer number")

    cap = int(get_settings().progress_max_dealers)
    if len(wanted) > cap:
        raise HTTPException(
            status_code=400,
            detail=f"{len(wanted)} accounts asked for; PROGRESS_MAX_DEALERS is {cap}. "
                   f"Each one is a lookup into the CRM's database, so ask for fewer.",
        )

    answers: List[DealerProgressResponse] = []
    for number in wanted:
        try:
            report = await run_in_threadpool(
                read_dealer,
                number,
                date_from=date_from,
                date_to=date_to,
                visit_db=visit_db,
            )
            answers.append(_progress_response(report, timeline))
        except (SiteProgressError, VisitDatabaseError) as exc:
            logger.warning("Progress for dealer %s failed: %s", number, exc)
            answers.append(
                DealerProgressResponse(
                    dealer_id=number,
                    date_from=date_from,
                    date_to=date_to,
                    message=f"Could not be read: {exc}",
                )
            )
    return answers


@router.get(
    "/summary",
    response_model=StageSummaryResponse,
    status_code=status.HTTP_200_OK,
    tags=["Construction progress"],
)
async def summary(
    date_from: Optional[str] = Query(
        None, description="Earliest ingestion date, YYYY-MM-DD. This filters on when the image "
                          "was *read*, not on when the visit happened -- `image_scenes` holds "
                          "no visit date. Use /progress/dealer for a window on visits."
    ),
    date_to: Optional[str] = Query(None),
):
    """The stage mix across the whole corpus, and month by month.

    One local `GROUP BY`. It touches neither the CRM database nor the visit
    table, which is the whole reason it exists: the same answer built by asking
    `/progress/dealer` for every account would be 450,000 lookups into somebody
    else's production MySQL.

    **It counts images, not sites**, and `counts` says so. An account
    photographed forty times contributes forty rows. `on_ladder_images` is the
    denominator every share is against -- measured on the 2,009 rows held today,
    997 have no stage at all, so a mix quoted against the full count would halve
    every share.
    """
    _checked_dates(date_from, date_to)
    found = await run_in_threadpool(stage_summary, date_from, date_to)
    return StageSummaryResponse(**found)

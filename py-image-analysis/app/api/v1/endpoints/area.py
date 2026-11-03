"""The area search -- a dealer number, a radius, and the closest N selfies.

Two phases, because the second one can spend money. `plan_area` counts the
circle and quotes a price without calling anything; only `embed_missing=true`
ingests the links that are absent, and it does so under a `Budget` ceiling, in
as many lanes as `concurrency` asks for. That second phase is a **full ingest**
at $0.002828 an image -- vector, vision probe and scene record -- so the circle
it fills in is a corpus the rest of this service can read rather than vectors
with nothing behind them. See app/core/dealer_area.py for why the counts are big
enough to be worth a confirmation step, and why that price makes the step worth
confirming twice.

`concurrency` is the one place in this service where a batch runs more than one
image at a time, and it is here because of what a circle is: the other batch
paths take a window of a few hundred links a reviewer chose, while a single
dealer's 500 m circle can hold a thousand, each one an S3 download before it is
ever a model call. It defaults to 1 -- the same one-at-a-time run every other
path makes -- so a caller that does not ask for lanes does not get them.
"""
import logging
import time
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.area_embed import embed_missing
from app.core.dealer_area import (
    AREA_SORTS,
    AreaReadError,
    AreaReport,
    AreaSearchError,
    list_references,
    plan_area,
    plan_message,
    rank_area,
    score_candidates,
)
from app.core.image_fields import MODEL_FIELDS
from app.core.scene_record import get_scene_record_store
from app.core.visit_db import VisitDatabaseError, get_visit_db
from app.models.schemas import (
    AreaMatch,
    AreaReferenceOption,
    AreaReferencesResponse,
    AreaSearchResponse,
    DealerOption,
    DealerOptionsResponse,
    DealerTypeOption,
    DealerTypesResponse,
    VisitRef,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/dealer-types",
    response_model=DealerTypesResponse,
    status_code=status.HTTP_200_OK,
    tags=["Area search"],
)
async def dealer_types():
    """What a dealer can be -- Dealer, Mason/Contractor, IHB Owner -- commonest first.

    The first of the two dropdowns the area screen starts from. A reviewer
    thinks "the masons round here", and a screen that only took a dealer number
    was the answer to a question they had no way to ask. Pick a type here, then
    `GET /area/dealers` for the numbers of that type.

    This is `account_type_tbl`, the dealer's *kind*, and not
    `dealer_master.dealer_type`, which holds the account's standing -- Active,
    Dormant, Rejected. Only types some dealer actually is are listed: the table
    holds eighteen and six of them have no dealers at all.

    One indexed join, about half a second. `dealers` counts the master and not
    the searchable list: it is what the type holds, before the check that any of
    them has a photograph.
    """
    started = time.perf_counter()
    found = await run_in_threadpool(lambda: get_visit_db().dealer_types())

    elapsed = round((time.perf_counter() - started) * 1000.0, 2)
    return DealerTypesResponse(
        types=[
            DealerTypeOption(
                account_type_id=t.account_type_id,
                account_title=t.account_title,
                short_name=t.short_name,
                dealers=t.dealers,
            )
            for t in found
        ],
        timings_ms={"types": elapsed},
        message=(
            f"{len(found)} dealer type(s) in {get_settings().db_account_type_table}. "
            "Counts are the whole master; the dealers offered for a type are only those with a "
            "photographed visit to search."
        ),
    )


@router.get(
    "/dealers",
    response_model=DealerOptionsResponse,
    status_code=status.HTTP_200_OK,
    tags=["Area search"],
)
async def dealers_of_type(
    account_type_id: int = Query(
        ..., description="One of the ids `GET /area/dealer-types` returns"
    ),
    q: Optional[str] = Query(
        default=None,
        description="Narrow the list: a prefix of the dealer number, and nothing else -- not the "
                    "code, not the name. This is what makes a type of several thousand usable.",
    ),
    limit: int = Query(default=200, ge=1, le=1000, description="How many dealers to return"),
):
    """The dealers of one type that have a photograph worth searching.

    The second dropdown. **Only dealers with a visit in `dealerhistory`
    carrying a selfie link at or after `DB_MIN_DATE` are listed** -- the master
    holds 350,000 IHB Owners alone, and offering one with no visits means the
    screen suggests a choice the search then refuses.

    That filter is an indexed lookup per candidate, and `limit` is what bounds
    it: the scan stops once enough dealers qualify, so a narrowed list is fast
    and only a type whose dealers mostly have no visits pays for the whole
    type. Nothing here embeds, downloads or ranks.
    """
    started = time.perf_counter()
    text = (q or "").strip() or None

    found = await run_in_threadpool(
        lambda: get_visit_db().dealers_of_type(account_type_id, text, limit)
    )

    elapsed = round((time.perf_counter() - started) * 1000.0, 2)
    truncated = len(found) >= limit
    if not found:
        message = (
            "No dealer of this type has a photographed visit on or after "
            f"{get_settings().db_min_date}"
            + (f" whose number starts {text!r}." if text else ".")
        )
    else:
        message = (
            f"{len(found)} dealer(s) of this type with a photographed visit to search"
            # Says which field the box searched, because "matching '33'" beside a
            # list of numbers that do not start 33 reads as a broken filter.
            + (f", numbered from {text}" if text else "")
            + (f" -- the first {limit}, there are more." if truncated else ".")
        )

    return DealerOptionsResponse(
        account_type_id=account_type_id,
        query=text,
        dealers=[
            DealerOption(
                dealer_id=option.dealer_id,
                dealer_name=option.dealer_name,
                dealer_code=option.dealer_code,
            )
            for option in found
        ],
        truncated=truncated,
        timings_ms={"dealers": elapsed},
        message=message,
    )


@router.get(
    "/references",
    response_model=AreaReferencesResponse,
    status_code=status.HTTP_200_OK,
    tags=["Area search"],
)
async def area_references(
    dealer_id: str = Query(..., description="The dealer number the visits are filed under"),
    limit: int = Query(
        default=100,
        ge=1,
        le=500,
        description="How many of the dealer's photographs to return, most recent first. "
                    "`truncated` says whether there were more.",
    ),
):
    """The dealer's own photographs, to choose which one the area is compared against.

    `POST /area/search` scores every selfie in the circle against **one** of this
    dealer's photographs, and `reference_url` names it. This is the list to pick
    it from: every visit filed under the dealer number, newest first,
    deduplicated by link, each carrying its `image_id` and whether a vector for
    it is actually stored.

    **It embeds nothing, ranks nothing and downloads no photograph.** One
    unindexed scan of `dealerhistory` -- about four seconds, the same one the
    search pays for its first step -- and two local queries. The links go back
    for the browser to load from S3 directly; this service keeps no copy.

    `indexed: false` is a real choice rather than a disabled one. Sending that
    link as `reference_url` is allowed: the search puts it at the head of what it
    would ingest and quotes the price, exactly as it does for any other link in
    the circle with no vector. What is refused is a link that is not this
    dealer's visit at all.
    """
    try:
        report = await run_in_threadpool(list_references, dealer_id, limit)
    except AreaSearchError as exc:
        # An unknown dealer number, or one with no visits -- something the
        # reviewer typed and can retype, not a fault of this service.
        raise HTTPException(status_code=400, detail=str(exc)) from None

    return AreaReferencesResponse(
        dealer_id=report.dealer_id,
        options=[
            AreaReferenceOption(
                source_url=option.visit.source_url,
                image_id=option.image_id,
                indexed=option.indexed,
                is_default=option.is_default,
                visit=VisitRef(**option.visit.to_dict()),
            )
            for option in report.options
        ],
        dealer_visits=report.dealer_visits,
        indexed=report.indexed,
        truncated=report.truncated,
        timings_ms=report.timings_ms,
        message=report.message,
    )


@router.post(
    "/search",
    response_model=AreaSearchResponse,
    status_code=status.HTTP_200_OK,
    tags=["Area search"],
)
async def area_search(
    dealer_id: str = Form(..., description="The dealer number to search around"),
    radius_m: float = Form(
        default=500.0, gt=0, description="How far from the dealer to look, in metres"
    ),
    top_k: int = Form(
        default=10,
        ge=1,
        le=1000,
        description="How many images to return. The ranking always runs over every candidate "
                    "in the circle -- this only decides how many of them come back, so raising "
                    "it costs response size rather than work: one row carries a link, the visit "
                    "and the 55-field questionnaire, so a thousand of them is a few megabytes. "
                    "The ceiling is 1,000 because past that the answer is a dataset rather than "
                    "a screenful, and `AREA_BOX_MAX_ROWS` (5,000) already bounds how much of the "
                    "table one circle may select in the first place.",
    ),
    latitude: Optional[float] = Form(
        default=None,
        ge=-90,
        le=90,
        description="Centre the search here instead of at the median of the dealer's own "
                    "fixes. Give both this and `longitude`, or neither.",
    ),
    longitude: Optional[float] = Form(default=None, ge=-180, le=180),
    reference_url: Optional[str] = Form(
        default=None,
        description="Score the area against this photograph rather than the dealer's most "
                    "recent indexed one. It must be a visit of this dealer -- "
                    "`GET /area/references` lists them, which is where a screen gets it from. "
                    "If it is already in the corpus its vector is read from the mirror and "
                    "nothing is embedded; if it is not, it goes to the head of what "
                    "`embed_missing` would ingest, and the plan quotes it.",
    ),
    sort_by: str = Form(
        default="score",
        description="What orders the answer, and so which rows `top_k` keeps: `score` -- "
                    "similarity to the reference, nearest first within a tie -- or `distance`, "
                    "nearest the centre first, or `recent`, newest visit first. Every ordering "
                    "ranks the same candidates and costs the same; it is the question being "
                    "asked that differs, and 'the nearest 10' and 'the 10 most alike' are "
                    "different rows.",
        examples=list(AREA_SORTS),
    ),
    embed_missing: bool = Form(
        default=False,
        description="Fully ingest every link in the circle that the corpus does not hold -- image "
                    "vector, vision probe and scene record, the same work `POST /main/ingest` "
                    "does -- then rank the lot. **This is the only parameter here that spends "
                    "money, and at about $0.0024 an image it is not small:** a 90th-percentile "
                    "circle of 289 links is about $0.70. Leave it false to get the count and the "
                    "price first -- the answer carries `need_embed` and `estimated_cost_usd`, "
                    "and sending it true is what approves them.",
    ),
    max_cost: float = Form(
        default=0.5,
        ge=0,
        description="Ceiling in dollars on what `embed_missing` may spend, reserving each image's "
                    "worst case before it is attempted -- which for a full ingest is $0.0119, the "
                    "vision retry rungs included, about five times the expected price. So the "
                    "default $0.50 admits roughly 42 images, not the 200 that dividing by the "
                    "estimate suggests, and a big circle needs a bigger ceiling to finish in one "
                    "run. The run stops at the image it could not afford and reports the rest as "
                    "`embed_skipped`; zero means no ceiling. Ignored unless `embed_missing` is "
                    "true.",
    ),
    concurrency: int = Form(
        default=1,
        ge=1,
        le=8,
        description="How many images `embed_missing` may ingest at the same time. One by "
                    "default, which is what every other batch path in this service does. A "
                    "circle is the case that earns lanes: it is not a window somebody chose but "
                    "every visit logged near one dealer, which can be thousands, and each one is "
                    "an S3 download before it is ever a model call -- so waiting on them one "
                    "after another is most of the wall clock. The ceiling is 8 because the far "
                    "end is one rate-limited Gemini account and somebody else's S3; past a "
                    "handful of lanes the queue only moves inside this process. `max_cost` is "
                    "honoured exactly as it is at one lane -- each image's worst case is "
                    "reserved before it is dispatched, so lanes cannot overrun it -- and the "
                    "images attempted are still the head of the list, so a run the ceiling "
                    "stopped is resumed by searching the same circle again. The one thing to "
                    "know is that the ceiling has to hold room for every lane at once: a "
                    "`max_cost` tighter than `concurrency` x $0.0119 finishes FEWER images than "
                    "one lane would, because a lane that has not finished has not yet given back "
                    "the difference between its worst case and what it really cost. At the "
                    "default $0.50 that is not a constraint until about 42 lanes. Ignored unless "
                    "`embed_missing` is true.",
    ),
):
    """The closest images to a dealer's own photograph, within a radius of it.

    Takes a dealer number and a distance and answers with the visit selfies
    logged inside that circle, ranked by how much each one resembles what this
    dealer's visits look like.

    **Nothing is embedded and nothing is downloaded.** Every vector this compares
    was paid for when the image was ingested and is read back out of the local
    mirror -- so a search over a hundred candidates costs one PostgreSQL query
    and no call to Gemini. A link inside the circle that has never been ingested
    has no vector to read; it is counted in `not_indexed` and left unranked,
    rather than being embedded on the quiet at $0.002828 a row.

    **What it costs instead is two unindexed scans of `dealerhistory`.** Neither
    `dealer_id` nor the coordinate columns carry an index, and both coordinates
    are `varchar`, so finding the dealer and finding the box are a full read of
    3.3M rows each -- about four seconds apiece, and they are what `timings_ms`
    reports. An index on `dealer_id`, `latitude` and `longitude` would make both
    immediate and is worth asking the database owner for.

    The centre is the **median** of the dealer's own visit fixes, not the mean: a
    single handset with a bad fix drags a mean across the district, and the
    median ignores it. Pass `latitude` and `longitude` to override it -- which is
    the answer for a dealer whose fixes are all bad, and the only way to search a
    dealer that has none at all.

    The counts say what the ranking is *of*: `in_box` is what the bounding box
    selected, `in_radius` what survived the exact haversine, and `scored` how
    many of those the corpus actually holds. `sort` reports the ranking step
    measured against the alternative, so the choice of algorithm is a number
    rather than an assertion.

    `sort_by` chooses *which* ranking, and it is a real choice rather than a
    display option: `top_k` is applied after the ordering, so the nearest ten
    and the ten most alike are different rows out of the same circle. All three
    cost the same -- each is one packed integer key over candidates already read
    -- and `sort.tiebreak` says what separates two rows the ordering ties.
    """
    if (latitude is None) != (longitude is None):
        raise HTTPException(
            status_code=400,
            detail="Give both latitude and longitude, or neither -- half a coordinate is not a "
                   "place. Omit both to centre on the median of the dealer's own fixes.",
        )

    link = (dealer_id or "").strip()
    if not link:
        raise HTTPException(status_code=400, detail="Supply a dealer number in `dealer_id`")

    try:
        # Every expensive thing this does is a blocking database driver, so it
        # runs off the event loop rather than holding it for eight seconds.
        report = await run_in_threadpool(
            plan_area,
            link,
            radius_m,
            top_k,
            latitude=latitude,
            longitude=longitude,
            reference_url=(reference_url or "").strip() or None,
            # Validated in there, before the two scans -- so a mistyped ordering
            # is a 400 in milliseconds rather than after eight seconds of
            # somebody else's database. `rank_area` below reads it off the
            # report, which is what keeps the order asked for before the
            # embedding step the order returned after it.
            sort_by=sort_by,
            # Always, not just when embedding. `allow_embed` decides whether a
            # dealer with nothing in the corpus is a refusal or a plan, and from
            # a screen it has to be a plan: "none of this dealer's visits has
            # been indexed" is the exact case the reviewer most needs a quote
            # for, and a 400 there would offer no way to act on it. Nothing here
            # spends -- only `embed_missing` below does.
            allow_embed=True,
        )
    except AreaReadError as exc:
        # The CRM could not be READ while the circle was drawn -- an outage, and
        # not something the reviewer can retype. Handed on as the database error
        # it is, so the one handler answers 502 and logs the driver's text.
        raise VisitDatabaseError(str(exc)) from exc
    except AreaSearchError as exc:
        # A stated reason, not a 500: every one of these is something the
        # reviewer can act on -- a dealer with no visits, no fix, or nothing
        # ingested yet.
        raise HTTPException(status_code=400, detail=str(exc)) from None

    if not embed_missing:
        # The quotation. Still ranked, because everything needed to rank what
        # the corpus already holds has been read by now and throwing it away to
        # return a bare count would make the free answer worse than it was.
        report = await run_in_threadpool(rank_area, report)
        if report.need_embed:
            report.planned = True
            report.message = plan_message(report)
    else:
        try:
            await _embed_missing(report, max_cost, concurrency)
            report = await run_in_threadpool(score_candidates, report)
        except AreaSearchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        report = await run_in_threadpool(rank_area, report)

    scenes = await _scene_fields(report)

    return AreaSearchResponse(
        dealer_id=report.dealer_id,
        radius_m=report.radius_m,
        top_k=report.top_k,
        latitude=report.latitude,
        longitude=report.longitude,
        centre_source=report.centre_source,
        reference_url=report.reference_url,
        reference_image_id=report.reference_image_id,
        sort_by=report.sort_by,
        matches=[
            AreaMatch(
                source_url=candidate.visit.source_url,
                image_id=candidate.image_id,
                indexed=candidate.indexed,
                score=candidate.score,
                distance_m=candidate.distance_m,
                is_reference=candidate.is_reference,
                same_image=candidate.same_image,
                visit=VisitRef(**candidate.visit.to_dict()),
                fields=scenes.get(candidate.image_id or "", {}),
            )
            for candidate in report.matches
        ],
        dealer_visits=report.dealer_visits,
        dealer_fixes=report.dealer_fixes,
        in_box=report.in_box,
        in_radius=report.in_radius,
        scored=report.scored,
        not_indexed=report.not_indexed,
        planned=report.planned,
        need_embed=report.need_embed,
        estimated_cost_usd=report.estimated_cost_usd,
        embedded=report.embedded,
        embed_reused=report.embed_reused,
        embed_failed=report.embed_failed,
        embed_skipped=report.embed_skipped,
        concurrency=report.concurrency,
        spent_usd=report.spent_usd,
        timings_ms=report.timings_ms,
        sort=report.sort,
        message=report.message,
    )


async def _scene_fields(report: AreaReport) -> dict:
    """What the vision probe read off each ranked photograph, keyed by image id.

    The circle answers "these look alike and were logged here"; this is the
    other half of the row -- what is actually *in* each picture, from the
    55-field questionnaire `gemini-2.5-flash` filled in when the image was
    ingested. Two selfies scoring 0.86 that both read "Shopfront / Urban /
    signboard in Odia" are a different finding from two that disagree on every
    field, and the score alone cannot tell them apart.

    **One local query, over the ranked rows only.** These answers were paid for
    at ingestion and live in `image_scenes`; reading them back is a single
    `IN (...)` against PostgreSQL, not a model call and not one query per row.
    `top_k` caps it at 1,000 ids.

    An id with no record is simply absent -- a photograph ingested before the
    probe existed, or one whose probe failed. That is a fact about the row, and
    an empty `fields` says it without inventing answers.
    """
    ids = [c.image_id for c in report.matches if c.image_id]
    if not ids:
        return {}
    try:
        store = get_scene_record_store()
        found = await run_in_threadpool(store.get_many, ids)
    except Exception as exc:
        # The ranking is the answer; the questionnaire is the annotation on it.
        # A scene table that is unreachable must not fail a search that has
        # already done all its work.
        logger.warning("Could not read the scene records for the area search: %s", exc)
        return {}
    return {
        image_id: {name: record[name] for name in MODEL_FIELDS if name in record}
        for image_id, record in found.items()
    }


async def _embed_missing(report: AreaReport, max_cost: float, concurrency: int = 1) -> None:
    """Ingest every link in the circle that the corpus does not hold.

    The only step in this module that spends, and it lives in
    `app/core/area_embed.py` because the auto watcher fills a circle the same
    way and the two must not drift. What it performs is a **full ingest** --
    image vector, vision probe, scene record and all -- and not the vector-only
    path this once took:

    * **Full, because a half-ingested image is a liability.** The vector-only
      path would leave rows in `image_vectors` with no scene record, which every
      other screen in this service reads: Ingest check, the scene browser and the
      match comparison would each show a blank for an image the corpus claims to
      hold, and the only way to fill it in later is to download and re-read the
      photograph, paying the embedding a second time. Ingesting once, properly,
      costs $0.002828 an image against $0.0001161 -- twenty-four times as much,
      and the whole difference is buying the scene answers.
    * **Following `SCENE_ANALYSIS_ENABLED`,** like every other ingest, so an
      install running without a vision client still works here and is quoted at
      the price it will actually pay -- `Budget` and `plan_area`'s estimate read
      the same flag.
    * **`concurrency` at a time, one by default.** Every other batch path in
      this service runs strictly one image at a time, and this is the one that
      offers lanes, because a circle is the one batch nobody chose the size of:
      it is every visit logged near a dealer, up to thousands, and each is an S3
      download before it is a model call. One lane spends most of its wall clock
      waiting on a socket. Eight is the ceiling: the far end is a single
      rate-limited Gemini account, and past a handful of lanes the queue has
      only moved from the network into this process.
    * **Reserved before attempted.** `Budget.reserve` claims each image's worst
      case up front -- which now includes the vision retry rungs -- so the
      ceiling stops the run at the image it could not afford rather than after
      overrunning by one. That is what makes lanes safe: the reservation is what
      four images in flight are already on the hook for, so four lanes cannot
      pass the check on the strength of a total none of them has spent yet. It
      is also the one interaction worth knowing about -- a ceiling has to hold
      every lane's worst case *at the same time*, so a `max_cost` tighter than
      `lanes x $0.0119` finishes fewer images than one lane would. Not an
      overrun, the opposite of one; at the default $0.50 it does not bite until
      about 42 lanes, and the cap here is 8.

    The reference leads the list when it is the thing that is missing: nothing
    else in the circle can be scored until it exists.
    """
    await embed_missing(report, max_cost, concurrency)

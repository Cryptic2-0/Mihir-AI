"""Quantity take-off from a construction drawing.

    POST /takeoff          read one uploaded drawing and estimate from it
    GET  /takeoff/rates    every constant the estimate multiplies by

**Why this is a route and not a stage of ingestion.** Measured, before anything
was built: a census of all 2,083 rows in `image_scenes` found zero construction
drawings. The 33 images the questionnaire filed as `document_or_screen` are 24
dealer certificates, 5 certificates of appreciation, a calendar, a car
dashboard, a GST board and a blurry screen -- and a keyword sweep over every
description in the corpus returned no hits at all for `dimension`, `scale bar`,
`autocad`, `sketch`, `site plan` or `layout plan`. The two `blueprint` hits are
a monitor on a desk and a decorative wall graphic; the one `floor plan` hit is a
signboard advertising floor-plan services.

So a gate on `primary_subject == document_or_screen` would have fired on 33
certificates and never once on a plan, and folding these fields into the ingest
probe would have put a take-off's worth of output tokens on all 59k images to
answer a question none of them asks. Somebody hands this route a drawing, or it
never runs.

**What it costs.** One `generateContent` with one inline image, against a
questionnaire whose answer is larger than the ingest probe's -- a room schedule
dominates it. `TAKEOFF_MAX_COST` refuses a call before it is made, on the same
argument `app/core/budget.py` makes: a request in flight cannot be recalled.

**What it will not do.** It will not estimate from a photograph. `is_drawing`
false empties every dimension in `takeoff_model.coerce` and `take_off` returns
`estimable: false` with a refusal, because a building's size guessed off a
picture of it would flow into a quantity exactly as a transcribed dimension
would, and nothing downstream could tell them apart.
"""
import logging
import time
from typing import Optional

from fastapi import APIRouter, File, HTTPException, Query, UploadFile, status

from app.config import get_settings
from app.core.costing import IMAGE_EMBED_TOKENS, reserved_output_tokens, usage_for
from app.core.gemini_client import GeminiAPIError
from app.core.takeoff import render_report, take_off
from app.core.takeoff_client import read_drawing, takeoff_enabled
from app.core.takeoff_rates import MIX_RATIOS, rate_book
from app.core.uploads import UploadValidationError, read_upload, validate_image
from app.models.schemas import TakeOffRatesResponse, TakeOffResponse, UsageReport

logger = logging.getLogger(__name__)

router = APIRouter()


def _worst_case_cost(settings) -> float:
    """What one take-off could cost if every rung of the ladder ran and ran long.

    Checked before the call rather than after, so the ceiling is a refusal and
    not a post-mortem. A drawing bills as one image on input like any other --
    `IMAGE_EMBED_TOKENS` -- and the prompt itself is about 2,000 tokens once the
    room and opening schedules are rendered into it.
    """
    rungs = 1 + len(
        [part for part in (settings.takeoff_retry_temperatures or "").split(",") if part.strip()]
    )
    model = settings.takeoff_model or settings.gemini_vision_model
    return usage_for(
        model,
        (2000 + IMAGE_EMBED_TOKENS) * rungs,
        reserved_output_tokens(model, settings.takeoff_max_output_tokens) * rungs,
        estimated=True,
    ).cost_usd(settings)


@router.post(
    "",
    response_model=TakeOffResponse,
    summary="Estimate quantities from a construction drawing",
    description=(
        "Reads one uploaded drawing and returns the areas, the quantities and an "
        "eight-section report. Every dimension is transcribed off the sheet and every "
        "multiplication happens in Python, so each number can be traced back to the "
        "dimension it started from. A photograph, an illegible scan or an undimensioned "
        "plan returns `estimable: false` with a refusal rather than a table of numbers "
        "resting on assumptions."
    ),
)
async def estimate_from_drawing(
    file: UploadFile = File(..., description="A construction drawing: plan, elevation or section"),
    report: bool = Query(
        True, description="Include the eight-section markdown report alongside the JSON"
    ),
    max_cost: Optional[float] = Query(
        None, ge=0,
        description="Per-call ceiling in dollars for this request, overriding TAKEOFF_MAX_COST. "
                    "0 removes the ceiling.",
    ),
):
    settings = get_settings()
    if not takeoff_enabled(settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "TAKEOFF_ENABLED is off, or no GEMINI_API_KEY is set. This route is the only "
                "one that reads a drawing and it is off by default, because no drawing has "
                "ever arrived through ingestion."
            ),
        )

    ceiling = float(max_cost if max_cost is not None else settings.takeoff_max_cost)
    worst = _worst_case_cost(settings)
    if ceiling > 0 and worst > ceiling:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=(
                f"one take-off could cost up to ${worst:.4f} and the ceiling for this call is "
                f"${ceiling:.4f}, so nothing was asked. Raise TAKEOFF_MAX_COST, or lower "
                f"TAKEOFF_MAX_OUTPUT_TOKENS."
            ),
        )

    try:
        data = await read_upload(file)
        # The header is parsed for the resolution cap and nothing is resized: a
        # plan downscaled until its dimension strings blur is a plan with no
        # dimensions on it, and every null downstream would trace back here.
        validate_image(data)
    except UploadValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    started = time.perf_counter()
    try:
        reading = await read_drawing(data, file.content_type or "image/jpeg")
    except GeminiAPIError as exc:
        logger.warning("Take-off read failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The drawing could not be read: {exc}",
        ) from None
    elapsed = (time.perf_counter() - started) * 1000

    rates = rate_book()
    result = take_off(reading.fields, rates)
    payload = result.to_dict()
    payload["report_markdown"] = render_report(result, rates) if report else None
    payload["model"] = reading.model
    payload["schema_problems"] = reading.schema_problems
    payload["truncated"] = reading.truncated
    payload["usage"] = UsageReport(**reading.usage.to_dict(settings))
    payload["cost_usd"] = reading.usage.cost_usd(settings)
    payload["elapsed_ms"] = round(elapsed, 1)
    return TakeOffResponse(**payload)


@router.get(
    "/rates",
    response_model=TakeOffRatesResponse,
    summary="The constants a take-off multiplies by",
    description=(
        "Every assumption in force, each with the code or convention it came from and "
        "whether TAKEOFF_RATES overrode it. Readable without spending anything, which is "
        "the point: the assumptions should be arguable before a drawing is submitted, not "
        "discovered inside a report."
    ),
)
async def rates():
    book = rate_book()
    return TakeOffRatesResponse(
        rates=book.table(),
        mixes={grade: list(parts) for grade, parts in MIX_RATIOS.items()},
        problems=book.problems,
        configured=bool(book.overrides),
    )

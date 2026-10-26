"""Filling in the circle: ingest every link an area search found no vector for.

Lifted out of `app/api/v1/endpoints/area.py` when the auto watcher arrived,
because there are now two callers and they must fill a circle the same way. The
endpoint runs it when a reviewer approves a quotation; the watcher runs it on
its own for each new upload. A second copy of this loop would be a second answer
to "what does it mean for a circle to be complete".

What it performs is a **full ingest** -- image vector, vision probe, scene
record -- and not a vector-only path, for the reasons `app/core/dealer_area.py`
sets out at length: a row in `image_vectors` with no scene record behind it is
read as a blank by every other screen in this service, and filling it in later
means downloading the photograph and paying for the embedding a second time.

**Reserved before attempted.** `Budget.reserve` claims each image's worst case up
front, so the ceiling stops the run at the image it could not afford rather than
after overrunning by one. That is what makes lanes safe, and it is also what lets
the watcher hand in a budget that spans more than this step: the reservation the
embed leaves behind is visible to the judgements that follow it.
"""
import asyncio
import logging
import time
from typing import Optional

from app.config import get_settings
from app.core.budget import Budget
from app.core.dealer_area import AreaReport
from app.core.image_fetch import ImageFetchError, fetch_image
from app.core.image_id import content_id
from app.core.uploads import UploadValidationError, validate_image
from app.services.embedding_service import _usage_from_report, get_embedding_service

logger = logging.getLogger(__name__)

__all__ = ["embed_missing", "ingest_one"]


async def embed_missing(
    report: AreaReport,
    max_cost: float,
    concurrency: int = 1,
    *,
    budget: Optional[Budget] = None,
) -> Budget:
    """Ingest every link in the circle the corpus does not hold.

    The only step here that spends. Returns the budget it spent against, so a
    caller running more work under the same ceiling -- the watcher, which judges
    afterwards -- can carry on with what is left rather than starting a second
    ceiling that knows nothing about this one.

    `concurrency` lanes pull from one shared cursor rather than taking a slice
    each. A slice would hand the last lane the tail of the list, and the tail is
    exactly what the ceiling is most likely to stop before -- so a stopped run
    would have ingested scattered fragments instead of the head, and "search the
    same circle again to carry on" would no longer be true. Claiming from one
    cursor keeps what was attempted a prefix.

    The one interaction worth knowing about is that a ceiling has to hold every
    lane's worst case *at the same time*, so a `max_cost` tighter than
    `lanes x the worst case` finishes fewer images than one lane would. Not an
    overrun -- the opposite of one.
    """
    settings = get_settings()
    # One flag for the reservation and the call, so the ceiling enforces the path
    # that actually runs. `ingest_image` can only ever switch the probe off.
    with_scene = bool(settings.scene_analysis_enabled)
    if budget is None:
        budget = Budget(max_cost, settings, with_scene=with_scene)

    if not report.missing_links:
        return budget

    service = get_embedding_service()
    links = report.missing_links
    lanes = max(1, min(int(concurrency or 1), len(links)))
    report.concurrency = lanes
    started = time.perf_counter()

    cursor = 0

    async def lane() -> None:
        nonlocal cursor
        while True:
            # The claim and the reservation are one synchronous step with no
            # await between them, so on this event loop no other lane can see
            # either half-applied: two lanes cannot take the same link, and two
            # cannot spend the same headroom.
            if budget.stopped or cursor >= len(links):
                return
            if not budget.reserve():
                budget.stopped = True
                return
            link = links[cursor]
            cursor += 1
            await ingest_one(report, service, budget, link, with_scene)

    await asyncio.gather(*(lane() for _ in range(lanes)))

    attempted = report.embedded + report.embed_reused + report.embed_failed
    report.embed_skipped = max(0, len(links) - attempted)
    report.spent_usd = round(budget.spent, 6)
    report.timings_ms["embed"] = round((time.perf_counter() - started) * 1000.0, 2)
    return budget


async def ingest_one(
    report: AreaReport,
    service,
    budget: Budget,
    link: str,
    with_scene: bool,
) -> None:
    """One image, from its budget already reserved to its row written.

    Split out of the loop above so that a lane is a loop and nothing else. Every
    counter it touches is incremented between awaits, which is what lets the
    lanes share them without a lock.
    """
    metadata = {
        "source_url": link,
        "source": "area_search",
        "dealer_id": report.dealer_id,
    }

    try:
        image_bytes, mime_type = await fetch_image(link)
        validate_image(image_bytes)
    except (ImageFetchError, UploadValidationError) as exc:
        # Nothing was sent, so the reservation goes back rather than being
        # recorded as spent.
        budget.release()
        report.embed_failed += 1
        logger.warning("Could not read %s: %s", link, exc)
        # And the failure is written down. A signed link that has expired, or a
        # key S3 no longer has, fails the same way every time -- so without this
        # row the next search of this circle downloads it again, and the one
        # after that, forever. `image_ids_for_urls` ignores a row with no
        # image_id, which is why the message is what carries the outcome.
        await service.record_url(link, message=str(exc), metadata=metadata)
        return

    result = await service.ingest_image(
        image_bytes=image_bytes,
        mime_type=mime_type,
        metadata=metadata,
        with_scene=with_scene,
        # A neighbour is history, not an upload: no door, and off the funnel.
        history=True,
    )
    result.source_url = link
    # `record` releases this image's reservation and replaces it with the real
    # spend, which on a reused image is zero -- so a circle of photographs the
    # corpus already holds returns its whole reservation and the ceiling carries
    # on to the ones that are genuinely new.
    budget.record(_usage_from_report(result.usage))

    if result.status != "success":
        report.embed_failed += 1
    elif result.reused:
        report.embed_reused += 1
    else:
        report.embedded += 1

    # Written whatever happened, so a link that failed here is not fetched again
    # by the next search of the same circle.
    await service.record_url(
        link,
        result,
        size_bytes=len(image_bytes),
        mime_type=mime_type,
        metadata={**metadata, "content_sha256": content_id(image_bytes, prefix="sha")[4:]},
    )

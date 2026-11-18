"""Ingest visit selfies straight from the visit database.

The corpus used to arrive as a CSV export -- `test data/Visit images 1.csv`,
59,183 rows pulled some time in July. This reads the same links out of the
database itself, so a run indexes what is there now.

**One column is read and no other.** `dealerhistory.selfieimage_s3`, and that
is the whole of it. The row also carries latitude, longitude, dealer, user and
timestamp; none of them are selected. See `app/core/visit_db.py`.

What happens to each link is exactly what `POST /api/v1/main/ingest` does to
one, because it is the same code -- `EmbeddingService.ingest_image`:

  1. download the bytes from S3 and validate them
  2. `embedContent` on the image        -> the image vector
  3. `generateContent` on the image     -> the 55-field questionnaire
  4. upsert the vector, write `image_scenes` and `image_urls`

The image is the only thing embedded. There was a step between 3 and 4 -- a
second `embedContent`, on the questionnaire's answer, producing a scene vector
in its own namespace -- and it is gone: it doubled the embed spend against the
free tier's 1,000-a-day ceiling, and the structured fields compare two images
for nothing.

So this script is a driver, not a second pipeline: it decides *which* images
and *how many at once*, and adds the three things an HTTP request cannot give
you -- a spend ceiling that stops the run before it overruns, an index reset,
and a written cost report. The API endpoint is untouched and still takes URLs.

Usage:
    python scripts/ingest_from_db.py --limit 20 --dry-run
    python scripts/ingest_from_db.py --limit 20 --reset --yes
    python scripts/ingest_from_db.py --limit 200 --max-cost 1.00

The default `--max-cost` is deliberately low. Read it before raising it: the
guard reserves the *worst case* of each call before dispatching it, so a run
stops with budget to spare rather than discovering the overrun afterwards.
"""
import argparse
import asyncio
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
# The ceiling and the per-image estimate live in app.core.budget so this script
# and POST /api/v1/main/db/ingest price the same work the same way.
from app.core.budget import (  # noqa: E402
    EST_VISION_INPUT_TOKENS,
    Budget,
    expected_image_usage,
)
from app.core.cost_report import CostReport, ImageCost, write_report  # noqa: E402
from app.core.costing import Usage  # noqa: E402
from app.core.image_fetch import fetch_image  # noqa: E402
from app.core.image_id import content_id  # noqa: E402
from app.core.uploads import UploadValidationError, validate_image  # noqa: E402
from app.core.visit_db import VisitDatabaseError, get_visit_db  # noqa: E402

logger = logging.getLogger("ingest_from_db")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=20, help="How many of the newest links to ingest (default 20)")
    parser.add_argument("--max-cost", type=float, default=0.50,
                        help="Hard USD ceiling for the run; the guard reserves each call's worst "
                             "case before dispatching it (default 0.50)")
    parser.add_argument("--reset", action="store_true",
                        help="Empty the vector namespace before ingesting. Destructive.")
    parser.add_argument("--yes", action="store_true", help="Do not ask before a reset")
    parser.add_argument("--dry-run", action="store_true",
                        help="List the links and what they would cost. No model calls, no writes.")
    parser.add_argument("--costs-file", default=None, help="Where to write the report (default COST_REPORT_PATH)")
    parser.add_argument("--no-costs-file", action="store_true", help="Skip writing the report")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    return parser.parse_args(argv)


async def reset_index(settings, assume_yes: bool) -> Tuple[bool, dict]:
    """Empty the vector namespace. Returns (performed, counts removed).

    One namespace now, not two: nothing embeds the scene descriptions any more,
    so there is no second namespace to drain alongside this one. The old scene
    vectors are emptied once, by `scripts/drop_scene_vectors.py`, rather than on
    every reset.

    The logs are deliberately left alone. Wiping the index is a decision about
    what the matcher can see; `image_scenes`, `image_urls` and `image_matches`
    are the record of what was done, and a record that is deleted whenever the
    thing it describes is rebuilt is not a record.
    """
    from app.core.vector_store import get_vector_store

    images = get_vector_store()
    before = {"images": images.count()}

    if not assume_yes:
        print(f"\nAbout to permanently delete {before['images']} vector(s) from "
              f"`image_vectors` in {settings.record_db_name}:")
        print(f"  namespace '{settings.vector_namespace or '(default)'}': {before['images']}")
        print("This cannot be undone. The logs are not touched.")
        answer = input("Type DELETE to proceed: ").strip()
        if answer != "DELETE":
            print("Reset cancelled.")
            return False, {}

    images.clear()

    # A DELETE in the same transaction is already visible to the next read, so
    # this loop should exit on its first pass. It is kept because the wait costs
    # nothing when the store is immediately consistent and re-ingesting into a
    # namespace that is still draining would lose the new vectors.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if images.count() == 0:
            break
        await asyncio.sleep(2)
    else:
        logger.warning("The namespace still reported non-empty after 60s; continuing anyway")

    logger.info("Reset removed %d image vector(s)", before["images"])
    return True, before


async def ingest_one(service, index: int, url: str, run_id: str) -> ImageCost:
    """One link, all the way through. Never raises -- and means it.

    A run is 20 images or 2.5 million, every one of them a URL out of a column
    nobody validates. One malformed link that raises something unexpected must
    not take the other nineteen down with it, along with the report of what
    they cost, so the catch-all at the bottom is load-bearing rather than
    defensive habit: `fetch_image` converts the failures it knows about, and
    there are reachable ones it does not (a hostname too long for IDNA raises
    UnicodeError, a malformed IPv6 literal raises ValueError out of urlparse,
    and httpx.InvalidURL is not an httpx.HTTPError).
    """
    started = time.monotonic()
    row = ImageCost(index=index, url=url, status="error")
    # One dict, used for the vector, the URL log and the failure path alike --
    # so "which links failed in run X" is answerable from the log, and a
    # metadata filter on source matches the same set the CSV does.
    item_metadata = {"source_url": url, "ingest_run": run_id, "source": "visit_db"}

    try:
        try:
            image_bytes, mime_type = await fetch_image(url)
            validate_image(image_bytes)
        except UploadValidationError as exc:
            # ImageFetchError subclasses this, so a dead link lands here too.
            # The URL is still logged: which links failed is the point of
            # logging them.
            row.message = str(exc)
            row.seconds = time.monotonic() - started
            await service.record_url(url, None, message=str(exc), metadata=item_metadata)
            return row

        result = await service.ingest_image(
            image_bytes=image_bytes,
            mime_type=mime_type,
            image_id=None,  # content hash: the same photograph on two links is one vector
            metadata=item_metadata,
        )
        result.source_url = url
        if result.status == "success":
            result.url = url

        await service.record_url(
            url,
            result,
            size_bytes=len(image_bytes),
            mime_type=mime_type,
            metadata={
                **item_metadata,
                "content_sha256": content_id(image_bytes, prefix="sha")[4:],
            },
        )

        row.status = result.status
        row.image_id = result.image_id
        row.message = result.message
        row.scene_status = getattr(result.scene, "status", None) if result.scene else None
        row.usage = _usage_from_result(result)
        row.seconds = time.monotonic() - started
        return row
    except Exception as exc:
        logger.exception("Unhandled failure on %s", url)
        row.status = "error"
        row.message = f"{type(exc).__name__}: {exc}"
        row.seconds = time.monotonic() - started
        return row


def _usage_from_result(result) -> Usage:
    """The result's UsageReport, back as a Usage so it can be summed."""
    report = getattr(result, "usage", None)
    if report is None:
        return Usage(estimated=False)
    return Usage(
        vision_input_tokens=report.vision_input_tokens,
        vision_output_tokens=report.vision_output_tokens,
        vision_thought_tokens=report.vision_thought_tokens,
        image_embed_tokens=report.image_embed_tokens,
        estimated=report.estimated,
    )


def _dry_run(urls: List[str], budget: Budget, settings) -> int:
    # The measured mean over 100 images, not the cap: this line is the
    # expectation, and the worst case is printed next to it.
    expected = expected_image_usage(with_scene=True, settings=settings).cost_usd(settings)
    print(f"\n{len(urls)} link(s) would be ingested:\n")
    for i, url in enumerate(urls, start=1):
        print(f"  {i:>3}. {url}")
    print(f"\nModels : {settings.gemini_vision_model} + {settings.gemini_embedding_model}")
    print(f"Expected: ${expected * len(urls):.4f}  (${expected:.6f}/image, from 100 measured images)")
    print(f"Worst   : ${budget.worst_case_image * len(urls):.4f}  (${budget.worst_case_image:.6f}/image, "
          f"every answer truncating at the {settings.scene_max_output_tokens}-token cap and retrying)")
    print(f"Ceiling : ${budget.max_cost:.4f}")
    if budget.max_cost and budget.worst_case_image * len(urls) > budget.max_cost:
        affordable = int(budget.max_cost // budget.worst_case_image)
        print(f"\nThe ceiling admits about {affordable} image(s) at worst case; the run would stop early.")
    print("\nDry run: nothing was fetched, no model was called, nothing was written.")
    return 0


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    started_at = datetime.now(timezone.utc)
    run_id = started_at.strftime("%Y%m%dT%H%M%SZ")
    budget = Budget(args.max_cost, settings)

    # --- the work list -------------------------------------------------------
    try:
        db = get_visit_db()
        urls = await asyncio.to_thread(db.latest_urls, args.limit)
    except VisitDatabaseError as exc:
        print(f"Visit database: {exc}", file=sys.stderr)
        return 2

    if not urls:
        print("No links to ingest.", file=sys.stderr)
        return 1
    source = f"{settings.db_name}.{settings.db_table}.{settings.db_url_column} " \
             f"(newest {len(urls)} by {settings.db_order_column})"
    logger.info("Read %d link(s) from %s", len(urls), source)

    if args.dry_run:
        return _dry_run(urls, budget, settings)

    # --- reset ---------------------------------------------------------------
    reset_performed, reset_counts = False, {}
    if args.reset:
        reset_performed, reset_counts = await reset_index(settings, args.yes)
        if not reset_performed:
            return 1

    # --- ingest --------------------------------------------------------------
    # Imported here, not at module scope: constructing it opens the record
    # database, which
    # a --dry-run has no business doing.
    from app.services.embedding_service import EmbeddingService

    service = EmbeddingService()
    rows: List[Optional[ImageCost]] = [None] * len(urls)
    t0 = time.monotonic()

    # One image at a time, newest link first. Every image is a vision call and two
    # embed calls against one rate-limited Gemini account, so running several at
    # once never bought throughput -- it moved the queue into the API and turned a
    # clean 429 into a run that died halfway with an unclear prefix ingested.
    for position, url in enumerate(urls):
        # Reserved, not merely checked: the ceiling has to hold the worst case of
        # the call about to go out, or a run discovers the overrun after paying
        # for it.
        if not budget.reserve():
            logger.warning(
                "Spend ceiling reached at $%.6f committed of $%.4f; skipping the rest",
                budget.committed, budget.max_cost,
            )
            budget.stopped = True
            break
        try:
            row = await ingest_one(service, position + 1, url, run_id)
        except BaseException as exc:
            # Give the headroom back, record what happened, and keep going. A
            # defect in one image must not throw away the report of what the
            # images that did succeed have already been billed.
            budget.release()
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            logger.error("Ingesting %s died: %s", url, exc)
            rows[position] = ImageCost(
                index=position + 1, url=url, status="error",
                message=f"{type(exc).__name__}: {exc}",
            )
            continue
        budget.record(row.usage)
        rows[position] = row
        state = row.status if row.status == "success" else f"error: {(row.message or '')[:60]}"
        logger.info("[%d/%d] %s -- %s ($%.6f)", position + 1, len(urls),
                    row.image_id or url.rsplit("/", 1)[-1], state, row.usage.cost_usd(settings))

    done = [row for row in rows if row is not None]
    elapsed = time.monotonic() - t0
    finished_at = datetime.now(timezone.utc)

    report = CostReport(
        rows=done,
        started_at=started_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
        finished_at=finished_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
        seconds=elapsed,
        source=source,
        requested=len(urls),
        settings=settings,
        reset_performed=reset_performed,
        reset_counts=reset_counts,
        budget_usd=args.max_cost,
        budget_stopped=budget.stopped,
    )

    total = report.total_usage
    ok = len(report.succeeded)
    print(f"\n{ok}/{len(done)} ingested in {elapsed:.1f}s -- "
          f"{total.total_tokens:,} tokens, ${total.cost_usd(settings):.6f}")
    if budget.stopped:
        print(f"Stopped early: the ${args.max_cost:.4f} ceiling could not cover another image.")
    for row in report.failed:
        print(f"  failed: {row.url} -- {(row.message or '').splitlines()[0][:100]}")

    if not args.no_costs_file:
        path = write_report(report, args.costs_file)
        print(f"Cost report: {path}")

    return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    # The HTTP clients log a line per request at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

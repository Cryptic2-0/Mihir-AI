"""Print every photograph the corpus already holds, for the near-copy check.

`image_prints` was created after the corpus was, so a photograph ingested
before it has no print, and an edited copy of it can only be found once a
verdict happens to fetch it (`candidates._check_frames`, up to
NEAR_COPY_FETCH_MAX a verdict). This does the rest in one pass: every image
`image_urls` knows, downloaded once, printed, and stored.

**It costs nothing on the Gemini budget.** No model is called -- a print is a
perceptual hash and a greyscale thumbnail, computed here. It spends S3 downloads
and time: one at a time, as every run in this service is, about a second a
photograph against a remote bucket.

Resumable by construction: a photograph that already has a print is skipped, so
a run that is stopped picks up where it was.

    python scripts/backfill_prints.py --dry-run      how many are missing
    python scripts/backfill_prints.py --limit 500    print the first 500 of them
    python scripts/backfill_prints.py                all of them
"""
import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.core.image_fetch import fetch_image  # noqa: E402
from app.core.near_copy import fingerprint  # noqa: E402
from app.core.print_record import get_print_record_store  # noqa: E402
from app.core.url_record import get_url_record_store  # noqa: E402

PAGE = 500


def _missing(urls, prints):
    """(image_id, link) for every image in `image_urls` with no print, one link each."""
    seen = set()
    offset = 0
    while True:
        rows = urls.all(limit=PAGE, offset=offset)
        if not rows:
            return
        offset += len(rows)
        page = {}
        for row in rows:
            image_id = (row.get("image_id") or "").strip()
            link = (row.get("source_url") or "").strip()
            if image_id and link and image_id not in seen:
                page.setdefault(image_id, link)
        seen.update(page)
        for image_id in prints.missing(list(page)):
            yield image_id, page[image_id]


async def _run(limit, dry_run) -> int:
    settings = get_settings()
    urls, prints = get_url_record_store(), get_print_record_store()
    todo = list(_missing(urls, prints))
    print(f"{prints.count()} photographs have a print; {len(todo)} do not")
    if dry_run or not todo:
        return 0
    if limit is not None:
        todo = todo[: max(0, limit)]

    done = failed = 0
    started = time.perf_counter()
    for position, (image_id, link) in enumerate(todo, start=1):
        try:
            data, _mime = await fetch_image(link)
            found = fingerprint(data, max_px=int(settings.near_copy_thumb_px))
            if found is None:
                raise ValueError("the bytes are not an image")
            prints.put(image_id, link, found)
            done += 1
        except Exception as exc:  # noqa: BLE001 -- one bad link must not stop the run
            failed += 1
            print(f"  {image_id}: {exc}")
        if position % 50 == 0 or position == len(todo):
            rate = position / max(1e-9, time.perf_counter() - started)
            print(f"{position}/{len(todo)}  printed {done}  failed {failed}  {rate:.1f}/s", flush=True)
    return 0 if not failed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="count what is missing and stop")
    parser.add_argument("--limit", type=int, default=None, help="print at most this many")
    args = parser.parse_args()
    return asyncio.run(_run(args.limit, args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())

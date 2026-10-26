"""Fill the corpus cheaply: a vector and a pixel print for every recent visit photo.

A photograph can only be found as a re-upload if the corpus holds it. Reading
every visit photo fully -- the 59 answers -- costs about $0.0029 each; this
stores only what the searches need to FIND a photograph: its vector (the
look-alike search) and its pixel print (the edited-copy search), about $0.0003
each with the upright check. The 59 answers are bought later, only for the
photographs a check actually picks (`app/core/candidate_reads.py`).

Which photos: the visit location index (`visit_points`) -- every IHB visit with a
photograph and a position, filed on or after DB_MIN_DATE -- newest first. A link
the corpus already holds is skipped, so a run can be stopped and started again;
one that failed (a dead link, Gemini's retries run out) is tried again next run.
The front door is skipped: this is history, not an upload being admitted.

**Lanes.** One lane is about 4 s a photo, so the 113,000 photos since 1 April
would take five days. `--lanes N` runs N copies of this script side by side,
each filling the photos whose dh_id leaves remainder i when divided by N, still
one photo at a time, with 1/N of the count and of the cap. A fill compares
nothing, so lanes cannot race the way the batch check's did; every write is an
upsert, so the worst two lanes meeting the same bytes can do is buy that embed twice.

    python scripts/fill_corpus.py --count 20 --dry-run
    python scripts/fill_corpus.py --count 20 --max-inr 5
    python scripts/fill_corpus.py --count 10000 --max-inr 400
    python scripts/fill_corpus.py --count 100000 --max-inr 2400 --lanes 10
"""
import argparse
import asyncio
import os
import re
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

INR_PER_USD = 88.0
# The worst one vector-only ingest costs, held back before each one is bought:
# an embed plus the upright check, with room for a retried upright call.
WORST_USD = 0.0006


def say(text: str) -> None:
    print(text, flush=True)


def newest_links(count: int, page: int = 5000, lane=None, db=None, urls=None):
    """The newest `count` visit photos the corpus has not logged yet, from the index.

    `lane` is `(i, n)`: only the photos whose dh_id leaves remainder i mod n.
    """
    from app.core.record_db import get_record_db
    from app.core.url_record import get_url_record_store

    db = db or get_record_db()
    urls = urls or get_url_record_store()
    share, share_params = "", ()
    if lane is not None:
        share, share_params = " AND mod(dh_id, %s) = %s", (lane[1], lane[0])
    found, after = [], None
    while len(found) < count:
        if after is None:
            rows = db.select(
                f"SELECT dh_id, source_url FROM visit_points WHERE source_url <> ''{share} "
                "ORDER BY dh_id DESC LIMIT %s", (*share_params, page))
        else:
            rows = db.select(
                f"SELECT dh_id, source_url FROM visit_points WHERE source_url <> ''{share} "
                "AND dh_id < %s ORDER BY dh_id DESC LIMIT %s", (*share_params, after, page))
        if not rows:
            break
        after = rows[-1]["dh_id"]
        links = list(dict.fromkeys(row["source_url"] for row in rows))
        # Stored, not merely logged: a link that failed is tried again.
        held = urls.image_ids_for_urls(links)
        found += [link for link in links if link not in held]
    return found[:count]


def mark_corpus(pipeline, image_id: str, link: str) -> bool:
    """Count a filled photo as `corpus`, apart from the funnel. True when marked.

    `ingest_image` has just marked a new photo `described` (the probe-first order
    marks every photo it describes), so a `described` row and a missing row both
    become `corpus`. A photo the pipeline holds in any other state (the same bytes
    as a real upload further along) keeps it.
    """
    from app.core.pipeline_record import STATE_CORPUS, STATE_DESCRIBED

    row = pipeline.get(image_id)
    if row is not None and row.get("state") != STATE_DESCRIBED:
        return False
    pipeline.mark(image_id, STATE_CORPUS, source_url=link)
    return True


# --- lanes ---------------------------------------------------------------------

_FINISHED = re.compile(r"finished: (\d+) stored, (\d+) failed, \$([0-9.]+)")
# A lane works one photo at a time, so numpy's math library gains nothing from a
# thread per core, and each reserves memory: 453 MB committed a lane, 99 MB on one
# thread, the same 85 MB resident. Sixty lanes committed 28 GB on a 61 GB laptop.
_ONE_THREAD = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


def lane_env(base=None):
    """A lane's environment: this one, UTF-8 output, numpy on one thread."""
    return {**(os.environ if base is None else base), "PYTHONIOENCODING": "utf-8", **_ONE_THREAD}


def lane_commands(count: int, max_inr: float, lanes: int, dry_run: bool):
    """One command per lane: this script on its share, 1/lanes of the count and cap."""
    share_count = -(-count // lanes)
    # Rounded down, so the shares never add up to more than the cap.
    share_inr = int(max_inr / lanes * 10000) / 10000
    return [[sys.executable, os.path.abspath(__file__), "--count", str(share_count),
             "--max-inr", f"{share_inr:.4f}", "--lane", f"{i}/{lanes}"]
            + (["--dry-run"] if dry_run else [])
            for i in range(lanes)]


def add_up(lines):
    """Stored, failed and dollars across the lanes' `finished:` lines."""
    stored = failed = 0
    usd = 0.0
    for line in lines:
        match = _FINISHED.search(line)
        if match:
            stored += int(match.group(1))
            failed += int(match.group(2))
            usd += float(match.group(3))
    return stored, failed, usd


def run_lanes(args) -> int:
    """Start the lanes, pass their lines through tagged with the lane, add them up."""
    started = time.time()
    finished, lock = [], threading.Lock()
    children = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding="utf-8", errors="replace",
                                 env=lane_env())
                for command in lane_commands(args.count, args.max_inr, args.lanes, args.dry_run)]

    def relay(number, child):
        for line in child.stdout:
            line = line.rstrip()
            say(f"[lane {number:2d}] {line}")
            if line.startswith("finished:"):
                with lock:
                    finished.append(line)

    readers = [threading.Thread(target=relay, args=(n, c), daemon=True) for n, c in enumerate(children)]
    for reader in readers:
        reader.start()
    codes = [child.wait() for child in children]
    for reader in readers:
        reader.join()
    stored, failed, usd = add_up(finished)
    say(f"all {args.lanes} lanes: {stored} stored, {failed} failed, ${usd:.4f} "
        f"(Rs {usd * INR_PER_USD:.1f}) in {(time.time() - started) / 60:.1f} min")
    return max(codes)


def _lane(text: str):
    i, n = (int(part) for part in text.split("/"))
    if not 0 <= i < n:
        raise argparse.ArgumentTypeError(f"lane {text} is not i/n with 0 <= i < n")
    return i, n


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--max-inr", type=float, default=5.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--lanes", type=int, default=1,
                        help="run this many lanes side by side, each one photo at a time")
    parser.add_argument("--lane", type=_lane, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.lanes > 1 and args.lane is None:
        return run_lanes(args)

    from app.core.costing import Usage
    from app.core.image_fetch import fetch_image
    from app.core.image_id import content_id
    from app.core.uploads import validate_image
    from app.services.embedding_service import EmbeddingService, _usage_from_report

    links = newest_links(args.count, lane=args.lane)
    cap = args.max_inr / INR_PER_USD
    say(f"{len(links)} visit photo(s) not yet in the corpus; cap ${cap:.4f} (Rs {args.max_inr:.0f}); "
        f"estimate at most ${len(links) * WORST_USD:.4f}")
    if args.dry_run or not links:
        return 0

    service = EmbeddingService()
    spent = Usage(estimated=False)
    done = failed = 0
    started = time.time()
    for number, link in enumerate(links, 1):
        if spent.cost_usd() + WORST_USD > cap:
            say(f"stopping: the next photo could pass the cap (${spent.cost_usd():.4f} spent)")
            break
        metadata = {"source_url": link, "source": "fill_corpus"}
        try:
            data, mime = await fetch_image(link)
            validate_image(data)
            result = await service.ingest_image(image_bytes=data, mime_type=mime, image_id=None,
                                                metadata=metadata, with_scene=False, with_intake=False)
            result.source_url = link
            if result.status == "success":
                result.url = link
            await service.record_url(link, result, size_bytes=len(data), mime_type=mime,
                                     metadata={**metadata, "content_sha256": content_id(data, prefix="sha")[4:]})
            if result.status == "success":
                from app.core.pipeline_record import get_pipeline_store

                mark_corpus(get_pipeline_store(), result.image_id, link)
            spent = spent + _usage_from_report(result.usage)
            done += result.status == "success"
            failed += result.status != "success"
        except Exception as exc:  # noqa: BLE001 -- one dead link must not end the run
            failed += 1
            try:
                await service.record_url(link, None, message=f"{type(exc).__name__}: {exc}"[:300],
                                         metadata=metadata)
            except Exception:  # noqa: BLE001
                pass
        if number % 50 == 0 or number == len(links):
            minutes = (time.time() - started) / 60
            say(f"[{minutes:6.1f} min] {number}/{len(links)} done {done} failed {failed} "
                f"spent ${spent.cost_usd():.4f} (Rs {spent.cost_usd() * INR_PER_USD:.1f}) "
                f"{(time.time() - started) / number:.1f} s a photo")
    say(f"finished: {done} stored, {failed} failed, ${spent.cost_usd():.4f} "
        f"(Rs {spent.cost_usd() * INR_PER_USD:.1f}) in {(time.time() - started) / 60:.1f} min")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

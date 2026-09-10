"""What the local quality gate would refuse, and what refusing it is worth.

Runs app/core/image_quality.py over a directory of images -- no API key, no
network, nothing billable -- and prints the rejection rate, the reason
breakdown, the CPU the check itself costs, and the dollars it withholds at the
prices in `Settings`.

Two ways to read the answer:

    python scripts/quality_gate_report.py "test data"
    python scripts/quality_gate_report.py "test data" --sample 3000 --seed 7

and one for fitting the threshold rather than reporting it:

    python scripts/quality_gate_report.py "test data" --sweep

`--sweep` prints what every candidate blur floor would reject, which is the
number to look at before moving QUALITY_GATE_MIN_BLUR. What it cannot tell you
is whether those rejections were *right*: that needs images the vision model has
already judged, and the fit against 187 of them is in docs/quality_gate.md.
"""
import argparse
import os
import random
import statistics
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings                       # noqa: E402
from app.core import costing                              # noqa: E402
from app.core.image_quality import inspect_image           # noqa: E402

SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
SWEEP = (5, 10, 15, 20, 25, 30, 40, 50, 75, 100)

# What one vision call costs on this corpus, measured rather than assumed: the
# mean over 1,562 answers already in `image_scenes`. The gate withholds exactly
# this, and nothing else -- the embedding still runs on every image.
MEAN_VISION_INPUT_TOKENS = 2502
MEAN_VISION_OUTPUT_TOKENS = 694


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("directory", help="Directory of images, walked recursively")
    p.add_argument("--sample", type=int, default=0, help="Measure this many at random (0 = all)")
    p.add_argument("--seed", type=int, default=7, help="Sample seed, so a run is repeatable")
    p.add_argument("--sweep", action="store_true", help="Also print what each blur floor would reject")
    p.add_argument("--corpus", type=int, default=0,
                   help="Project the saving onto a corpus of this size (defaults to what was measured)")
    return p.parse_args()


def find_images(directory):
    paths = []
    for dirpath, _dirs, files in os.walk(directory):
        for name in files:
            if name.lower().endswith(SUFFIXES):
                paths.append(os.path.join(dirpath, name))
    return sorted(paths)


def rule(reason):
    """Bucket a refusal by which measurement decided it."""
    if reason is None:
        return "passed"
    if "blur score" in reason:
        return "no edge detail (blur)"
    if "level 16" in reason or "brightness" in reason:
        return "too dark"
    if "level 240" in reason:
        return "too bright"
    if "floor" in reason:
        return "too small"
    return reason


def main():
    args = parse_args()
    settings = get_settings()
    paths = find_images(args.directory)
    if not paths:
        raise SystemExit(f"No images under {args.directory!r}")
    if args.sample and args.sample < len(paths):
        random.seed(args.seed)
        paths = random.sample(paths, args.sample)

    print(f"Gate: enabled={settings.quality_gate_enabled} blur>={settings.quality_gate_min_blur:g} "
          f"dark<={settings.quality_gate_max_dark_fraction:g} bright>={settings.quality_gate_min_brightness:g} "
          f"blown<={settings.quality_gate_max_bright_fraction:g} edge>={settings.quality_gate_min_edge}px")
    print(f"Measuring {len(paths):,} images under {args.directory!r}...\n")

    reasons, elapsed, blurs, unreadable = Counter(), [], [], 0
    # On whatever QUALITY_GATE_ENABLED says: this is a report on what the gate
    # would do, and it has to answer that on an install that has it switched off.
    forced = settings.model_copy(update={"quality_gate_enabled": True})
    started = time.perf_counter()
    for index, path in enumerate(paths, 1):
        try:
            data = open(path, "rb").read()
        except OSError:
            unreadable += 1
            continue
        check = inspect_image(data, settings=forced)
        elapsed.append(check.elapsed_ms)
        reasons[rule(check.reason) if check.status != "undecodable" else "undecodable (passed)"] += 1
        if check.blur is not None:
            blurs.append(check.blur)
        if index % 5000 == 0:
            print(f"  {index:,} / {len(paths):,}...", flush=True)
    wall = time.perf_counter() - started

    measured = sum(reasons.values())
    rejected = sum(n for name, n in reasons.items() if name not in ("passed", "undecodable (passed)"))
    corpus = args.corpus or measured

    print(f"\n--- verdicts on {measured:,} images " + "-" * 30)
    for name, count in reasons.most_common():
        print(f"  {name:26s} {count:7,}  {count / measured * 100:6.2f}%")
    print(f"  {'REFUSED, total':26s} {rejected:7,}  {rejected / measured * 100:6.2f}%")
    if unreadable:
        print(f"  ({unreadable:,} file(s) could not be opened off disk and were not measured)")

    print(f"\n--- what the check itself costs " + "-" * 30)
    print(f"  mean {statistics.mean(elapsed):.2f} ms, median {statistics.median(elapsed):.2f} ms, "
          f"p95 {sorted(elapsed)[int(len(elapsed) * 0.95)]:.2f} ms, max {max(elapsed):.2f} ms")
    print(f"  {wall:.1f}s of wall clock for {measured:,} images, on one core, and no billable call")
    print(f"  (wall clock includes reading each file off disk; the ms above is the check alone)")

    per_image = costing.Usage(
        vision_input_tokens=MEAN_VISION_INPUT_TOKENS,
        vision_output_tokens=MEAN_VISION_OUTPUT_TOKENS,
    ).cost_usd(settings)
    embed_only = costing.Usage(image_embed_tokens=costing.IMAGE_EMBED_TOKENS).cost_usd(settings)
    rate = rejected / measured
    print(f"\n--- what refusing them is worth " + "-" * 30)
    print(f"  one vision call, at the corpus mean of "
          f"{MEAN_VISION_INPUT_TOKENS:,} in / {MEAN_VISION_OUTPUT_TOKENS:,} out: ${per_image:.6f}")
    print(f"  the embedding, which still runs on every image:            ${embed_only:.6f}")
    print(f"  full price of an ingest:                                   ${per_image + embed_only:.6f}")
    print(f"  refused {rate * 100:.2f}% of {corpus:,} images = {round(rate * corpus):,} calls not made")
    print(f"  saved:  ${rate * corpus * per_image:,.2f}   of "
          f"${corpus * (per_image + embed_only):,.2f}  "
          f"({rate * per_image / (per_image + embed_only) * 100:.2f}% of the bill)")

    if args.sweep and blurs:
        print(f"\n--- blur floor sweep " + "-" * 41)
        print(f"  {'floor':>6} {'refused':>9} {'rate':>8} {'saved on this corpus':>22}")
        for floor in SWEEP:
            hit = sum(1 for b in blurs if b < floor)
            share = hit / len(blurs)
            print(f"  {floor:6} {hit:9,} {share * 100:7.2f}% {share * corpus * per_image:21,.2f}")
        print("  (blur alone -- the exposure and size rules are near-total overlaps with it)")


if __name__ == "__main__":
    main()

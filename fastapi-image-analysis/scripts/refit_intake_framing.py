"""Re-run the intake questionnaire over photographs it has already judged.

`app/core/intake_photo.py` keeps the original bytes of every check while
INTAKE_KEEP_ORIGINAL is on, and says why in its own docstring: "a rule can be
re-fitted later against the photographs it decided about -- and 61% of refusals
are currently one policy rule, so that re-fit is coming." This is that re-fit.

**Read-only.** There is no `execute()` in this file and there must never be one.
It SELECTs from `image_intake` and `image_intake_photos`, calls the model, and
prints. The only thing it writes is the CSV named by `--out`. Nothing it learns
is written back to the log -- a stored verdict is a record of what the service
actually did, and editing it would destroy the only evidence the next re-fit has.

**Nothing is called without `--run`.** The bare invocation is free: it reports how
many rows are there, how many still have their original bytes, and what a replay
would cost. Run that first -- the exports in `image_data/` are named like
pre-deletion dumps, so whether the rows are still in the table is a question
rather than an assumption.

    python scripts/refit_intake_framing.py                        # free
    python scripts/refit_intake_framing.py --run --max-images 100 --max-usd 0.15
    python scripts/refit_intake_framing.py --run --max-usd 0.50 --out image_data/refit.csv

The candidate prompt is whatever `app/core/intake_model.build_prompt()` returns in
the working tree, so there is no second copy of the questionnaire to drift: edit
the module on a branch and this replays that branch.

**Rules are scored for free.** `Rule.fires` is a pure function of the answer dict,
so the model answers once and every combination of the policy switches is scored
off those same answers at no extra cost -- the same trick `quality_gate_report.py
--sweep` uses over blur floors.
"""
import argparse
import asyncio
import csv
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings                                    # noqa: E402
from app.core.costing import Usage                                     # noqa: E402
from app.core.image_id import content_id                               # noqa: E402
from app.core.intake_client import GeminiIntakeClient                  # noqa: E402
from app.core.intake_model import (                                    # noqa: E402
    ACCEPT,
    BUILDING_FRAMINGS,
    REUPLOAD,
    WORK_FRAMINGS,
    coerce,
    reasons_for,
)

# The vocabulary a note uses when the photograph was of groundworks. This slice
# is the reported bug: a site at foundation level, refused for not showing a
# whole building that does not exist yet.
GROUNDWORKS = re.compile(
    r"foundation|footing|plinth|excavat|groundwork|column stub|raft|pile cap|pcc",
    re.I,
)

# The two switches this re-fit exists to set. Scored together off one set of
# answers, because both are pure functions of the answer dict.
SWEEP = [
    {"intake_require_whole_building": whole, "intake_require_work_in_frame": work}
    for whole in (False, True)
    for work in (True, False)
]

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


def _rows_from_db(reason, limit):
    """Checks that still have their original bytes. SELECT only."""
    from app.core.record_db import get_record_db

    where = "WHERE p.original IS NOT NULL"
    params = []
    if reason:
        where += " AND i.primary_reason = %s"
        params.append(reason)
    sql = (
        "SELECT i.intake_id, i.image_id, i.verdict, i.primary_reason, i.reasons, "
        "       i.legibility, i.shows_construction, i.selfie_framing, "
        "       i.building_framing, i.intake_note, i.cost_usd, "
        "       p.original, p.original_mime "
        "FROM image_intake i JOIN image_intake_photos p ON p.intake_id = i.intake_id "
        f"{where} ORDER BY i.checked_at DESC LIMIT %s"
    )
    return get_record_db().select(sql, tuple(params) + (int(limit),))


def _rows_from_csv(path, reason, limit, images_dir):
    """Old verdicts off an export, bytes resolved by hashing local files.

    The fallback for when the rows have been deleted from the table. `image_id`
    is `content_id()` over the bytes, so a file on disk can be matched to a
    verdict without the link that was never recorded -- the same trick
    `scripts/backfill_intake_identity.py` uses, and for the same reason.
    """
    wanted = {}
    with open(path, encoding="utf-8", errors="replace") as handle:
        for row in csv.DictReader(handle):
            if reason and row.get("primary_reason") != reason:
                continue
            if row.get("image_id"):
                wanted.setdefault(row["image_id"], row)
            if len(wanted) >= int(limit):
                break
    if not wanted:
        return []

    found = []
    hashed = 0
    for root, _dirs, names in os.walk(images_dir):
        for name in names:
            if not name.lower().endswith(IMAGE_SUFFIXES):
                continue
            try:
                with open(os.path.join(root, name), "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            hashed += 1
            row = wanted.pop(content_id(data), None)
            if row is not None:
                row = dict(row)
                row["original"] = data
                row["original_mime"] = (
                    "image/png" if name.lower().endswith(".png") else "image/jpeg"
                )
                found.append(row)
                if not wanted:
                    break
        if not wanted:
            break
    print(f"  hashed {hashed} local file(s) to resolve {len(found)} exported row(s)")
    return found


def _verdict(fields, settings, **overrides):
    """What the rules in the working tree say about one answer."""
    if overrides:
        settings = settings.model_copy(update=overrides)
    return REUPLOAD if reasons_for(fields, settings) else ACCEPT


def _table(title, rows, columns):
    """One crosstab, counts only.

    Printed rather than plotted: this is read in a terminal beside the
    photographs it describes.
    """
    present = [c for c in columns if any(counts.get(c) for counts in rows.values())]
    if not present:
        return
    label_width = max([len(str(r)) for r in rows] + [12])
    print()
    print(title)
    print("  " + " " * label_width + "".join(f"{str(c)[:20]:>21}" for c in present))
    for name, counts in rows.items():
        cells = "".join(f"{counts.get(c, 0):>21}" for c in present)
        print(f"  {str(name):{label_width}}{cells}")


async def _ask(client, row, semaphore, settings):
    async with semaphore:
        try:
            answer = await client.check_image(
                bytes(row["original"]), row.get("original_mime") or "image/jpeg"
            )
        except Exception as exc:  # noqa: BLE001 -- one bad image must not end the run
            return {"row": row, "error": str(exc)[:200]}
    usage = Usage(
        vision_input_tokens=answer.prompt_tokens or 0,
        vision_output_tokens=answer.output_tokens or 0,
        vision_thought_tokens=answer.thought_tokens or 0,
    )
    return {
        "row": row,
        "fields": coerce(dict(answer.fields)),
        "usage": usage,
        "cost": usage.cost_usd(settings),
        "truncated": bool(answer.truncated),
    }


async def _replay(rows, args, settings):
    """Call the model, stopping the moment the real spend reaches the cap."""
    client = GeminiIntakeClient()
    semaphore = asyncio.Semaphore(max(1, int(args.concurrency)))
    pending = [asyncio.create_task(_ask(client, row, semaphore, settings)) for row in rows]
    done, spent = [], 0.0
    try:
        for task in asyncio.as_completed(pending):
            result = await task
            done.append(result)
            spent += result.get("cost", 0.0)
            if args.max_usd and spent >= float(args.max_usd):
                print(f"\n  budget reached after {len(done)} image(s): ${spent:.4f}")
                break
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    return done, spent


def _report(ok, failed, spent, settings, args):
    verdicts = defaultdict(Counter)
    framings = defaultdict(Counter)
    by_old_framing = defaultdict(Counter)
    work = Counter()
    flips = []

    for entry in ok:
        old_verdict = str(entry["row"].get("verdict") or "?")
        old_framing = str(entry["row"].get("building_framing") or "(none)")
        new_verdict = _verdict(entry["fields"], settings)
        new_framing = str(entry["fields"].get("building_framing"))
        verdicts[old_verdict][new_verdict] += 1
        framings[old_framing][new_framing] += 1
        by_old_framing[old_framing][new_verdict] += 1
        work[str(entry["fields"].get("work_framing"))] += 1
        if old_verdict != new_verdict:
            flips.append((entry, old_framing, new_framing, new_verdict))

    _table("old verdict x new verdict", verdicts, [ACCEPT, REUPLOAD])
    _table("old building_framing x new building_framing", framings,
           list(BUILDING_FRAMINGS) + ["(none)"])
    _table("new verdict by old building_framing", by_old_framing, [ACCEPT, REUPLOAD])

    print("\nnew work_framing")
    for value in WORK_FRAMINGS:
        print(f"  {value:<24} {work.get(value, 0):>5}")

    # The slice this was built for.
    groundworks = [e for e in ok if GROUNDWORKS.search(str(e["row"].get("intake_note") or ""))]
    if groundworks:
        passed = sum(1 for e in groundworks if _verdict(e["fields"], settings) == ACCEPT)
        verdict = "PASS" if passed == len(groundworks) else "NOT YET -- the reported bug"
        print(f"\ngroundworks notes: {passed}/{len(groundworks)} now accepted   ({verdict})")

    print("\naccept rate by rule configuration (same answers, no extra calls)")
    for combo in SWEEP:
        rate = sum(1 for e in ok if _verdict(e["fields"], settings, **combo) == ACCEPT)
        whole = "on " if combo["intake_require_whole_building"] else "off"
        in_frame = "on " if combo["intake_require_work_in_frame"] else "off"
        print(f"  whole_building={whole}  work_in_frame={in_frame}   "
              f"{rate:>4}/{len(ok)}  ({100.0 * rate / len(ok):5.1f}%)")

    tokens_in = sum(e["usage"].vision_input_tokens for e in ok) / len(ok)
    tokens_out = sum(e["usage"].vision_output_tokens for e in ok) / len(ok)
    print(f"\nspend: ${spent:.4f} over {len(ok)} call(s), ${spent / len(ok):.6f} each")
    print(f"  measured tokens: {tokens_in:.0f} in, {tokens_out:.0f} out")
    print(f"  {len(failed)} call(s) failed, "
          f"{sum(1 for e in ok if e['truncated'])} truncated")

    if flips and args.sample_flips:
        shown = min(len(flips), int(args.sample_flips))
        print(f"\n{len(flips)} verdict(s) changed. First {shown} -- a matrix cannot say")
        print("whether the new accepts are junk, so look at them:")
        for entry, old_framing, new_framing, new_verdict in flips[:shown]:
            intake_id = str(entry["row"].get("intake_id") or "?")
            print(f"    {intake_id[:16]}  {old_framing} -> {new_framing}  => {new_verdict}")
            print(f"      was: {str(entry['row'].get('intake_note') or '')[:86]}")
            print(f"      now: {str(entry['fields'].get('intake_note') or '')[:86]}")
            print(f"      GET /api/v1/intake/{intake_id}/photo")


def _write_csv(path, ok, settings):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "intake_id", "image_id", "old_verdict", "old_primary_reason",
            "old_building_framing", "old_note", "new_verdict", "new_building_framing",
            "new_work_framing", "new_note", "cost_usd",
        ])
        for entry in ok:
            writer.writerow([
                entry["row"].get("intake_id", ""),
                entry["row"].get("image_id", ""),
                entry["row"].get("verdict", ""),
                entry["row"].get("primary_reason", ""),
                entry["row"].get("building_framing", ""),
                str(entry["row"].get("intake_note") or ""),
                _verdict(entry["fields"], settings),
                entry["fields"].get("building_framing", ""),
                entry["fields"].get("work_framing", ""),
                str(entry["fields"].get("intake_note") or ""),
                f"{entry['cost']:.6f}",
            ])
    print(f"\nWrote {len(ok)} row(s) to {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--source", choices=("db", "csv"), default="db")
    parser.add_argument("--csv", default="image_data/discarded_intake_20260828-184122.csv",
                        help="the export to read old verdicts from, with --source csv")
    # NOTE: "test data" was deleted on 2026-09-09; this default resolves to
    # nothing until the corpus is rebuilt. See scripts/download_visit_images.py.
    parser.add_argument("--images-dir", default="test data",
                        help="where to hash for the bytes, with --source csv")
    parser.add_argument("--reason", default="building_incomplete",
                        help="primary_reason to replay; pass '' for every check")
    parser.add_argument("--limit", type=int, default=2000,
                        help="rows to pull before the image caps apply")
    parser.add_argument("--run", action="store_true",
                        help="actually call the model. Without it this costs nothing.")
    parser.add_argument("--max-images", type=int, default=100)
    parser.add_argument("--max-usd", type=float, default=0.50)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--out", default="")
    parser.add_argument("--sample-flips", type=int, default=20)
    args = parser.parse_args()

    settings = get_settings()
    reason = args.reason.strip()

    print("Reading the checks to replay ...")
    if args.source == "db":
        rows = _rows_from_db(reason, args.limit)
    else:
        rows = _rows_from_csv(args.csv, reason, args.limit, args.images_dir)

    if not rows:
        print("\nNothing to replay.")
        print("  Either no row matches --reason, or none of them still has its original")
        print("  bytes. If the rows were deleted from image_intake, try:")
        print("    --source csv --csv image_data/<export>.csv --images-dir 'test data'")
        return 1

    framing = Counter(str(r.get("building_framing") or "(none)") for r in rows)
    groundworks = sum(1 for r in rows if GROUNDWORKS.search(str(r.get("intake_note") or "")))

    print(f"\n  {len(rows)} check(s) with their original bytes"
          + (f", primary_reason={reason!r}" if reason else ""))
    print(f"  {groundworks} of them name groundworks in the note -- the reported case")
    print("  old building_framing:")
    for value, count in framing.most_common():
        print(f"    {value:<32} {count:>5}")

    # Measured over 213 replayed checks on the candidate prompt: 1,872 input and
    # 86 output tokens, $0.000776 each. The estimate before the run was
    # $0.000665 -- the header clauses and the new field cost more input than that
    # assumed, so this is the measurement and not the projection.
    per_image = 0.000776
    planned = min(len(rows), int(args.max_images)) if args.run else len(rows)
    print(f"\n  replaying {planned} image(s) is about ${planned * per_image:.4f}"
          f", at ~${per_image:.6f} each")

    if not args.run:
        print("\nFree run. Nothing was called and nothing was written.")
        print("Add --run to replay, and keep --max-images / --max-usd on the first pass.")
        return 0

    rows = rows[:int(args.max_images)]
    print(f"\nReplaying {len(rows)} image(s), {args.concurrency} in flight ...")
    done, spent = asyncio.run(_replay(rows, args, settings))

    ok = [d for d in done if "fields" in d]
    failed = [d for d in done if "error" in d]
    if not ok:
        first = failed[0]["error"] if failed else "?"
        print(f"\nEvery call failed. First error: {first}")
        return 1

    _report(ok, failed, spent, settings, args)
    if args.out:
        _write_csv(args.out, ok, settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

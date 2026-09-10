"""What `area_agreement` would find, and where its one unmeasured floor belongs.

`scene_verdict.derive_area_agreement` reads a finding this service has never made:
two photographs logged at ONE SPOT that are not of the same place. It is the
inverse of the duplicate check, and a visit whose photograph is of somewhere else
is as false a record as a photograph filed twice.

It stands on three signals and takes two. Two of the three reuse numbers that were
already measured -- `SITE_CLUSTER_RADIUS_M` for "can these fixes be one site", and
`FRAUD_MISMATCH_THRESHOLD` for "these look nothing alike", which
`scripts/analyze_thresholds.py` read off the 1st percentile of the
same-user-far-apart distribution. **The third has never been measured**: how much
of the questionnaire two photographs of one place have to agree on. This is what
measures it.

**Read-only, and free.** It SELECTs `image_comparisons` and `image_scenes`, both
already paid for at ingest, and calls no model. There is no `--apply` and no
`UPDATE`; the only thing it writes is the CSV named by `--csv`. A stored verdict is
the record of what the service actually did, and editing it would destroy the
evidence the next re-fit reads.

    python scripts/area_disagreement_report.py
    python scripts/area_disagreement_report.py --floor 0.4 --radius-m 100
    python scripts/area_disagreement_report.py --csv logs/area-disagreement.csv

**It calls the shipped derivation rather than reimplementing it**, so a floor
chosen here is a floor fitted on the code that will run.

The question to take to the output: do the pairs INSIDE the radius and the pairs
OUTSIDE it separate on place agreement? Pairs far apart are, by construction,
mostly of different places. If they score the same as pairs at one spot then the
field comparison distinguishes nothing, the floor cannot be fitted, and the flag
must not ship -- keep the column, which is free, and leave the rule out.
"""
import argparse
import csv
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.scene_verdict import (                                   # noqa: E402
    _condition_agreement,
    _day,
    _place_agreement,
    area_agreement_floor,
    derive_area_agreement,
    mismatch_bar,
    site_radius_m,
)

COLUMNS = (
    "comparison_id, compared_at, dealer_id, left_url, right_url, "
    "left_image_id, right_image_id, similarity, distance_m, days_apart, "
    "left_visit_date, right_visit_date, left_dealer_id, right_dealer_id, "
    # Deliberately NOT `area_agreement`: this recomputes the reading rather than
    # reading it back, so it runs before the column exists anywhere and a floor
    # fitted here is fitted on the derivation and not on a stored answer.
    "verdict, pair, fraud, judged"
)

READINGS = ("agrees", "partly_agrees", "disagrees", "not_one_area", "indeterminate")
SWEEP = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7)


def _percentiles(values):
    """p1/p5/p25/p50 without numpy -- this runs on 360 rows, not 3 million."""
    if not values:
        return {}
    ordered = sorted(values)
    out = {}
    for share in (1, 5, 25, 50):
        position = min(len(ordered) - 1, int(len(ordered) * share / 100))
        out[f"p{share}"] = ordered[position]
    return out


def _number(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _load(limit):
    from app.core.record_db import get_record_db
    from app.core.scene_record import get_scene_record_store

    db = get_record_db()
    rows = db.select(
        f"SELECT {COLUMNS} FROM image_comparisons ORDER BY compared_at DESC LIMIT %s",
        (int(limit),),
    )
    ids = {r[side] for r in rows for side in ("left_image_id", "right_image_id") if r.get(side)}
    scenes = get_scene_record_store().get_many(ids) if ids else {}
    return rows, scenes


def _coverage(rows, scenes, radius):
    both = 0
    with_distance = 0
    inside_100 = 0
    inside_radius = 0
    with_similarity = 0
    inside_same_day = 0
    for row in rows:
        left = scenes.get(row.get("left_image_id") or "")
        right = scenes.get(row.get("right_image_id") or "")
        if left and right:
            both += 1
        metres = _number(row.get("distance_m"))
        if metres is not None:
            with_distance += 1
            if metres <= 100:
                inside_100 += 1
            if metres <= radius:
                inside_radius += 1
                if _day(row.get("left_visit_date")) and \
                        _day(row.get("left_visit_date")) == _day(row.get("right_visit_date")):
                    inside_same_day += 1
        if _number(row.get("similarity")) is not None:
            with_similarity += 1

    print("Coverage")
    print(f"  saved comparisons                    {len(rows):>6}")
    print(f"  both photographs have a scene row    {both:>6}")
    print(f"  a distance between the two fixes     {with_distance:>6}")
    print(f"  inside 100 m                         {inside_100:>6}")
    print(f"  inside {radius:.0f} m (SITE_CLUSTER_RADIUS_M)   {inside_radius:>6}")
    print(f"  a similarity on file                 {with_similarity:>6}")
    print(f"  inside the radius AND one visit date {inside_same_day:>6}"
          + ("   <-- if ~0, the capture conditions are decoration here"
             if inside_same_day <= 3 else ""))
    return inside_radius, inside_same_day


def _distributions(rows, scenes, radius):
    """The load-bearing output: do inside and outside the radius separate?"""
    inside, outside = [], []
    conditions_same_day = []
    per_field = defaultdict(lambda: [0, 0])          # name -> [differed, readable]
    similarity_inside = []

    for row in rows:
        left = scenes.get(row.get("left_image_id") or "")
        right = scenes.get(row.get("right_image_id") or "")
        if not left or not right:
            continue
        metres = _number(row.get("distance_m"))
        if metres is None:
            continue
        place, differ = _place_agreement(left, right)
        if place is None:
            continue
        if metres <= radius:
            inside.append(place)
            score = _number(row.get("similarity"))
            if score is not None:
                similarity_inside.append(score)
            same_day = bool(_day(row.get("left_visit_date"))) and \
                _day(row.get("left_visit_date")) == _day(row.get("right_visit_date"))
            if same_day:
                agreement, condition_differ = _condition_agreement(left, right)
                if agreement is not None:
                    conditions_same_day.append(agreement)
                    differ = differ + condition_differ
            for name in differ:
                per_field[name][0] += 1
            per_field["__pairs__"][0] += 1
        else:
            outside.append(place)
            # The same tally for the far pairs, because the only thing that makes
            # a field worth reading is disagreeing MORE out here than in there.
            # `differ` is the place fields only here: the conditions are appended
            # to it in the near branch alone, and they are not admissible anyway
            # unless the two dates match.
            for name in differ:
                per_field[name][1] += 1
            per_field["__pairs__"][1] += 1

    def line(label, values):
        if not values:
            print(f"  {label:<34} (none)")
            return
        quantiles = _percentiles(values)
        mean = sum(values) / len(values)
        print(f"  {label:<34} n={len(values):<5} mean={mean:.3f}  "
              + "  ".join(f"{k}={v:.3f}" for k, v in quantiles.items()))

    print("\nPlace agreement -- THE question. These two must separate.")
    line(f"inside {radius:.0f} m (should be HIGHER)", inside)
    line("outside it (should be LOWER)", outside)
    if inside and outside:
        gap = (sum(inside) / len(inside)) - (sum(outside) / len(outside))
        verdict = "SEPARATES" if gap > 0.05 else "DOES NOT SEPARATE -- do not ship the flag"
        print(f"  gap in means {gap:+.3f}   {verdict}")

    print("\nCondition agreement, same-visit-date pairs inside the radius")
    line("conditions", conditions_same_day)

    print("\nSimilarity inside the radius, against the borrowed "
          f"FRAUD_MISMATCH_THRESHOLD of {mismatch_bar():.2f}")
    line("similarity", similarity_inside)

    near_pairs, far_pairs = per_field.pop("__pairs__", [0, 0])
    if per_field and near_pairs and far_pairs:
        print("")
        print("Which fields disagree, and whether the field DISCRIMINATES")
        print("  A field belongs in the group only if it disagrees MORE on far-apart")
        print("  pairs than on close ones. One that disagrees more on close pairs is")
        print("  measuring something other than the place -- most likely the model")
        print("  answering it inconsistently -- and it must come out.")
        print("")
        print(f"  {'field':<26}{'differs NEAR':>14}{'differs FAR':>13}    verdict")
        for name, (near, far) in sorted(per_field.items(), key=lambda one: -one[1][0])[:14]:
            near_rate, far_rate = near / near_pairs, far / far_pairs
            if far_rate - near_rate > 0.05:
                verdict = "keeps its place"
            elif near_rate - far_rate > 0.05:
                verdict = "BACKWARDS -- drop it"
            else:
                verdict = "separates nothing"
            print(f"  {name:<26}{near_rate:>13.1%}{far_rate:>13.1%}    {verdict}")


def _sweep(rows, scenes, radius):
    print("\nFloor sweep -- what each candidate floor would read")
    header = "  floor  " + "".join(f"{r[:13]:>15}" for r in READINGS)
    print(header)
    for floor in SWEEP:
        counts = Counter()
        for row in rows:
            reading, _ = derive_area_agreement(
                scenes.get(row.get("left_image_id") or ""),
                scenes.get(row.get("right_image_id") or ""),
                left_date=row.get("left_visit_date"),
                right_date=row.get("right_visit_date"),
                similarity=_number(row.get("similarity")),
                distance_m=_number(row.get("distance_m")),
                radius_m=radius,
                floor=floor,
            )
            counts[reading] += 1
        cells = "".join(f"{counts.get(r, 0):>15}" for r in READINGS)
        print(f"  {floor:<6.1f}{cells}")


def _would_flag(rows, scenes, radius, floor, csv_path):
    """Every row the flag would fire on, with both links. Eyeball all of them."""
    found = []
    for row in rows:
        reading, note = derive_area_agreement(
            scenes.get(row.get("left_image_id") or ""),
            scenes.get(row.get("right_image_id") or ""),
            left_date=row.get("left_visit_date"),
            right_date=row.get("right_visit_date"),
            similarity=_number(row.get("similarity")),
            distance_m=_number(row.get("distance_m")),
            radius_m=radius,
            floor=floor,
        )
        if reading == "disagrees":
            found.append((row, note))

    print(f"\nWould flag at floor {floor}: {len(found)} row(s)")
    contradictions = sum(1 for r, _ in found
                         if str(r.get("pair") or "").lower() == "same_photo")
    corroborated = sum(1 for r, _ in found
                       if str(r.get("fraud") or "").lower() in ("fraud", "suspected"))
    print(f"  also read `pair=same_photo`  {contradictions:>4}"
          "   <-- a contradiction; understand these before shipping")
    print(f"  already fraud or suspected   {corroborated:>4}   <-- corroboration")

    if found:
        print("\n  A confusion matrix cannot say whether these are really the wrong")
        print("  site. Open both photographs for every one of them.\n")
        for row, note in found:
            metres = _number(row.get("distance_m"))
            score = _number(row.get("similarity"))
            print(f"    {str(row.get('comparison_id'))[:16]}  "
                  f"dealer {row.get('left_dealer_id') or '?'} / {row.get('right_dealer_id') or '?'}"
                  f"  {row.get('left_visit_date') or '?'} vs {row.get('right_visit_date') or '?'}"
                  f"  {metres if metres is None else round(metres)} m"
                  f"  {score if score is None else round(score, 3)}")
            print(f"      {(note or '')[:150]}")
            print(f"      L {row.get('left_url')}")
            print(f"      R {row.get('right_url')}")

    if csv_path:
        os.makedirs(os.path.dirname(csv_path) or ".", exist_ok=True)
        with open(csv_path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([
                "comparison_id", "left_dealer_id", "right_dealer_id", "left_visit_date",
                "right_visit_date", "distance_m", "similarity", "pair", "fraud",
                "area_note", "left_url", "right_url",
            ])
            for row, note in found:
                writer.writerow([
                    row.get("comparison_id"), row.get("left_dealer_id"),
                    row.get("right_dealer_id"), row.get("left_visit_date"),
                    row.get("right_visit_date"), row.get("distance_m"),
                    row.get("similarity"), row.get("pair"), row.get("fraud"),
                    note or "", row.get("left_url"), row.get("right_url"),
                ])
        print(f"\n  Wrote {len(found)} row(s) to {csv_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--limit", type=int, default=5000,
                        help="how many saved comparisons to read, newest first")
    parser.add_argument("--radius-m", type=float, default=None,
                        help="override SITE_CLUSTER_RADIUS_M for this run")
    parser.add_argument("--floor", type=float, default=None,
                        help="override VERDICT_AREA_AGREEMENT_FLOOR for the flag list")
    parser.add_argument("--csv", default="", help="write the would-flag rows here")
    args = parser.parse_args()

    radius = site_radius_m(args.radius_m)
    floor = area_agreement_floor(args.floor)

    print("Reading the saved comparisons ...")
    rows, scenes = _load(args.limit)
    if not rows:
        print("\nNo saved comparisons. Nothing to fit against.")
        return 1
    print(f"  {len(rows)} comparison(s), {len(scenes)} scene row(s) behind them")
    print(f"  radius {radius:.0f} m, floor {floor}, "
          f"cosine bar {mismatch_bar():.2f}\n")

    inside, _same_day = _coverage(rows, scenes, radius)
    if not inside:
        print("\nNo pair is inside the radius, so there is nothing this rule could")
        print("read. Widen --radius-m, or accept that this corpus cannot fit it.")
        return 0
    _distributions(rows, scenes, radius)
    _sweep(rows, scenes, radius)
    _would_flag(rows, scenes, radius, floor, args.csv)

    print("\nBefore the FLAG_RULES entry is written:")
    print("  1. the two place-agreement distributions above must separate")
    print("  2. the would-flag list must be short enough to review by eye")
    print("  3. a person must open every one and confirm most are the wrong site")
    print("  4. the `pair=same_photo` count must be 0, or understood")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

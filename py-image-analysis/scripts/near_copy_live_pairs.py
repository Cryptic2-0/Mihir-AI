"""How the near-copy check reads honest pairs on the live corpus. Free: pixels only.

    python scripts/near_copy_live_pairs.py fetch 100 3    100 accounts, 3 visits each
    python scripts/near_copy_live_pairs.py measure
    python scripts/near_copy_live_pairs.py edits          the AI cases against their originals

Run from py-image-analysis/. Photographs land under TAMPER_EVAL_DIR (default: a
`tamper_eval` folder in the system temp directory), beside the tamper check's
set, never in the repository.

`docs/near_copy.md` was measured on 354 cached photographs and says to measure
again on the live corpus. This is that: every pair of visits by ONE account is
two photographs of one site, which is the pair the check must not call a copy --
unless it is one, and then the row it prints is a finding.

`edits` needs the AI cases scripts/tamper_eval_set.py makes, and lines each up
against the photograph it was made from.
"""
import glob
import itertools
import json
import os
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.getcwd())

ROOT = os.environ.get("TAMPER_EVAL_DIR") or os.path.join(tempfile.gettempdir(), "tamper_eval")
PAIRS = os.path.join(ROOT, "pairs")


def fetch(accounts, each):
    from app.core.record_db import get_record_db

    db = get_record_db()
    # Accounts with enough visits, spread through the table rather than the busiest.
    picked = db.select(
        "SELECT dealer_id FROM visit_points WHERE dealer_id <> '' GROUP BY dealer_id "
        "HAVING COUNT(*) >= %s ORDER BY md5(dealer_id) LIMIT %s",
        (each, accounts),
    )
    os.makedirs(PAIRS, exist_ok=True)
    got = 0
    for one in picked:
        dealer = one["dealer_id"]
        rows = db.select(
            "SELECT dh_id, source_url, visit_date FROM visit_points WHERE dealer_id = %s "
            "ORDER BY dh_id",
            (dealer,),
        )
        # First, middle and last, so the visits are as far apart as the account allows.
        step = max(1, (len(rows) - 1) // max(1, each - 1))
        for row in rows[::step][:each]:
            path = os.path.join(PAIRS, f"{dealer}__{row['dh_id']}.jpg")
            if os.path.exists(path):
                got += 1
                continue
            try:
                with urllib.request.urlopen(row["source_url"], timeout=20) as response:
                    body = response.read()
                with open(path, "wb") as handle:
                    handle.write(body)
                got += 1
            except Exception as exc:
                print(f"  skipped {row['dh_id']}: {type(exc).__name__}", file=sys.stderr)
    print(f"{got} photographs of {len(picked)} accounts in {PAIRS}")


def _print_of(near_copy, path):
    try:
        return near_copy.fingerprint(open(path, "rb").read())
    except Exception:
        return None


def _row(found):
    return {"verdict": found.verdict, "points": found.points,
            "agreement": None if found.agreement is None else round(found.agreement, 3),
            "perspective": None if found.perspective is None else round(found.perspective, 3)}


def measure():
    from app.core import near_copy

    if not near_copy.available():
        raise SystemExit("OpenCV is not installed, so the check cannot run")
    by_account = {}
    for path in sorted(glob.glob(os.path.join(PAIRS, "*.jpg"))):
        by_account.setdefault(os.path.basename(path).split("__")[0], []).append(path)

    rows = []
    for account, paths in by_account.items():
        prints = [(os.path.basename(p)[:-4].split("__")[1], _print_of(near_copy, p)) for p in paths]
        prints = [(name, one) for name, one in prints if one is not None]
        for (left, a), (right, b) in itertools.combinations(prints, 2):
            rows.append({"account": account, "left": left, "right": right, **_row(near_copy.match(a, b))})
    with open(os.path.join(ROOT, "near_copy_live_pairs.json"), "w", encoding="utf-8") as handle:
        json.dump(rows, handle)

    print(f"{len(rows)} same-account pairs from {len(by_account)} accounts")
    for verdict in (near_copy.SAME_FRAME, near_copy.SAME_VIEW, None):
        group = [r for r in rows if r["verdict"] == verdict]
        print(f"  {str(verdict):<12}{len(group):>5}")
    points = sorted(r["points"] for r in rows)
    print("  points: median", points[len(points) // 2], "| 99th percentile", points[int(len(points) * 0.99)],
          "| most", points[-1])
    lined_up = sorted((r for r in rows if r["points"] >= 20), key=lambda r: -r["points"])
    print(f"  pairs with 20 or more points: {len(lined_up)}")
    for r in lined_up[:25]:
        print("   ", r)


def edits():
    from app.core import near_copy

    made, base = os.path.join(ROOT, "made"), os.path.join(ROOT, "base")
    for path in sorted(glob.glob(os.path.join(made, "ai_edit__*.jpg"))):
        stem = os.path.basename(path).split("__")[1][:-4]
        a, b = _print_of(near_copy, path), _print_of(near_copy, os.path.join(base, f"{stem}.jpg"))
        print(stem, _row(near_copy.match(a, b)) if a and b else "could not be printed")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "fetch":
        fetch(int(sys.argv[2]), int(sys.argv[3]))
    elif command == "measure":
        measure()
    elif command == "edits":
        edits()
    else:
        raise SystemExit(__doc__)

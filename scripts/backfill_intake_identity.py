"""Fill in who filed the photographs already logged in `image_intake`.

The rows this repairs were written by an upload path: bytes went in, a verdict
came out, and nothing on the way knew whose visit the photograph belonged to. So
`dealer_id`, `dh_id`, `post_user` and `source_url` are all empty on them, and a
screen filtering by dealer or by state correctly finds nothing.

**The join is the image itself, not a guess.** `image_id` is the sha256 of the
bytes, so hashing the local corpus gives an exact `image_id -> file` map; the
file's own name is the S3 key the CRM stores in `dealerhistory.selfieimage_s3`;
and that row carries the dealer, the visit and the field user. Every step is an
equality on a content hash or a primary key -- nothing is matched on a timestamp
or a filename resembling another filename.

Ordered the way the checks were taken -- one photograph per field user, then
round again -- so the files that produced these rows come up first and the scan
stops long before the 59,202 on disk have been read.

Dry run unless `--apply` is given, and it only ever fills a field that is EMPTY:
a row that already knows its dealer is left exactly as it is.
"""
import argparse
import glob
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SEED_SAMPLE_IMAGE", "false")

from app.core.image_id import content_id  # noqa: E402
from app.core.record_db import get_record_db  # noqa: E402
from app.core.visit_db import get_visit_db  # noqa: E402

CORPUS = "test data/visit_images_by_user*/**/*.png"
BUCKET = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/"


def in_check_order(paths_by_user, cap):
    """The files in the order the checks were taken: one per user, then round again."""
    users = sorted(paths_by_user)
    picked, depth = [], 0
    while len(picked) < cap and depth < 4000:
        added = False
        for user in users:
            if depth < len(paths_by_user[user]):
                picked.append(paths_by_user[user][depth])
                added = True
                if len(picked) >= cap:
                    break
        if not added:
            break
        depth += 1
    return picked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the rows (default: dry run)")
    parser.add_argument("--scan", type=int, default=4000,
                        help="how many local files to hash before giving up")
    args = parser.parse_args()

    record = get_record_db()
    rows = record.select(
        "SELECT intake_id, image_id, dealer_id, dh_id, post_user, source_url "
        "FROM image_intake WHERE COALESCE(TRIM(dealer_id), '') = ''"
    )
    if not rows:
        print("Every intake row already knows its dealer. Nothing to do.")
        return
    wanted = {row["image_id"] for row in rows if row["image_id"]}
    print(f"{len(rows)} row(s) with no dealer, {len(wanted)} distinct photograph(s).")

    # --- the image_id -> file map, built only as far as it needs to be ---------
    by_user = defaultdict(list)
    for path in sorted(glob.glob(CORPUS, recursive=True)):
        by_user[os.path.basename(os.path.dirname(path))].append(path)

    found = {}
    scanned = 0
    for path in in_check_order(by_user, args.scan):
        scanned += 1
        try:
            key = content_id(open(path, "rb").read())
        except OSError as exc:
            print(f"  ! could not read {path}: {exc}")
            continue
        if key in wanted and key not in found:
            found[key] = path
            if len(found) == len(wanted):
                break
    print(f"Hashed {scanned} file(s); matched {len(found)}/{len(wanted)} photograph(s).")
    if not found:
        print("Nothing matched. The photographs these rows were checked from are not in "
              f"{CORPUS!r}.")
        return

    # --- the file name IS the S3 key, and the CRM is keyed on the whole URL ----
    links = {key: BUCKET + os.path.basename(path) for key, path in found.items()}
    visits = get_visit_db()

    # In chunks of `db_detail_max_urls`, because `details_for_urls` DROPS links
    # past that cap rather than refusing the query -- ask it for a hundred with
    # the cap at sixty-four and it answers about sixty-four and says nothing
    # about the rest. The cap bounds one query, so honour it and send several.
    size = max(1, int(getattr(visits.settings, "db_detail_max_urls", 64) or 64))
    unique = sorted(set(links.values()))
    print(f"Asking the visit database about {len(unique)} link(s), "
          f"{size} at a time.")
    details = {}
    for start in range(0, len(unique), size):
        details.update(visits.details_for_urls(unique[start:start + size]))
    print(f"  {len(details)} of them are in `dealerhistory`.")

    # --- fill, and only where the field is empty ------------------------------
    filled, unresolved = 0, 0
    for row in rows:
        detail = details.get(links.get(row["image_id"], ""))
        if detail is None:
            unresolved += 1
            continue
        sets, params = [], []
        for column, value in (
            ("dealer_id", getattr(detail, "dealer_id", None)),
            ("post_user", getattr(detail, "post_user", None)),
            ("source_url", getattr(detail, "source_url", None)),
        ):
            if str(value or "").strip() and not str(row.get(column) or "").strip():
                sets.append(f"{column} = %s")
                params.append(str(value).strip())
        if getattr(detail, "dh_id", None) and not row.get("dh_id"):
            sets.append("dh_id = %s")
            params.append(int(detail.dh_id))
        if not sets:
            continue
        filled += 1
        if args.apply:
            record.execute(
                f"UPDATE image_intake SET {', '.join(sets)} WHERE intake_id = %s",
                params + [row["intake_id"]],
            )

    print()
    print(f"{filled} row(s) {'updated' if args.apply else 'would be updated'}.")
    if unresolved:
        print(f"{unresolved} row(s) could not be resolved -- no file matched, or the link "
              f"has no row in `dealerhistory`.")
    if not args.apply:
        print("\nDry run. Re-run with --apply to write these.")


if __name__ == "__main__":
    main()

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

# `test data/` was deleted on 2026-09-09 (1.43 GiB: 59,183 selfies and the
# two CSV exports). This path therefore resolves to nothing until the corpus
# is rebuilt -- `scripts/download_visit_images.py` is the rebuild tool, and it
# needs a fresh export from the CRM MySQL, which is still the live source.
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


def _match_files(wanted, cap):
    """`image_id` -> the local file whose bytes hash to it.

    Only for rows that kept no link. `image_id` is the sha256 of the bytes, so
    this is an equality on a content hash rather than a filename resembling
    another filename -- and the scan stops as soon as every wanted photograph
    has been matched.
    """
    by_user = defaultdict(list)
    for path in sorted(glob.glob(CORPUS, recursive=True)):
        by_user[os.path.basename(os.path.dirname(path))].append(path)

    found, scanned = {}, 0
    for path in in_check_order(by_user, cap):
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
    return found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the rows (default: dry run)")
    parser.add_argument("--scan", type=int, default=4000,
                        help="how many local files to hash before giving up")
    args = parser.parse_args()

    record = get_record_db()
    # ANY missing part of the identity, not just the dealer. Selecting on
    # `dealer_id` alone missed the commonest case by far: 832 of 1,025 rows know
    # their dealer and their link and have never known WHO filed the visit,
    # because the ingest path that wrote them had the URL and nothing else. A
    # screen naming the field user then had to re-derive it from the CRM on
    # every page load -- a scan per page for a fact that could have been stored
    # once.
    rows = record.select(
        "SELECT intake_id, image_id, dealer_id, dh_id, post_user, source_url "
        "FROM image_intake "
        "WHERE COALESCE(TRIM(dealer_id), '') = '' "
        "   OR COALESCE(TRIM(post_user), '') = '' "
        "   OR dh_id IS NULL"
    )
    if not rows:
        print("Every intake row already knows who filed it. Nothing to do.")
        return

    # Two routes to the same answer, and the cheap one first. A row that kept its
    # `source_url` needs no file at all -- the link IS the CRM key. Only a row
    # written by an upload path, which kept nothing, has to be found by hashing
    # the local corpus back to the bytes it was checked from.
    direct = [row for row in rows if str(row.get("source_url") or "").strip()]
    by_hash = [row for row in rows if not str(row.get("source_url") or "").strip()]
    print(f"{len(rows)} row(s) missing part of their identity: "
          f"{len(direct)} already carry a link, {len(by_hash)} need the corpus.")

    links = {}
    for row in direct:
        links[row["intake_id"]] = str(row["source_url"]).strip()

    wanted = {row["image_id"] for row in by_hash if row["image_id"]}
    if not wanted:
        print("No file hashing needed.")

    # --- the image_id -> file map, built only as far as it needs to be ---------
    found = {}
    if wanted:
        found = _match_files(wanted, args.scan)
        for row in by_hash:
            path = found.get(row["image_id"])
            if path:
                links[row["intake_id"]] = BUCKET + os.path.basename(path)

    if not links:
        print("Nothing to ask the visit database about.")
        return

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
        detail = details.get(links.get(row["intake_id"], ""))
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

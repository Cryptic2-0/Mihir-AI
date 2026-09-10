"""
Download visit selfie images grouped by post_user into per-user folders.

Usage:
    python download_visit_images.py [--csv PATH] [--out PATH] [--users N] [--all] [--workers N]

Reads a Visit images CSV, groups rows by `post_user`, picks the first N
distinct users (in file order, or all with --all), and downloads each
user's images into out_dir/<post_user>/<original_filename>.
"""
import argparse
import csv
import os
import sys
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed


def parse_args():
    # This used to live inside "test data/" and default to its own directory.
    # That directory was deleted on 2026-09-09 and this script was moved here so
    # the rebuild path survived it, so the defaults now point back at where the
    # corpus is expected to be rather than at scripts/.
    #
    # There is no CSV to read any more: both exports went with the images. Take a
    # fresh one from the CRM MySQL (dealerhistory.selfieimage_s3, the live
    # source) with the columns this script reads --
    # dealer_id, date, post_user, entry_timestamp, selfieimage_s3, latitude,
    # longitude -- and remember DB_MIN_DATE: nothing before 2025-06-01.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    corpus = os.path.join(root, "test data")
    p = argparse.ArgumentParser()
    p.add_argument("--csv", default=os.path.join(corpus, "Visit images.csv"))
    p.add_argument("--out", default=os.path.join(corpus, "visit_images_by_user"))
    p.add_argument("--users", type=int, default=5)
    p.add_argument("--all", action="store_true", help="download for all users, ignore --users")
    p.add_argument("--workers", type=int, default=16)
    return p.parse_args()


def load_rows(csv_path):
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def pick_users(rows, n, all_users=False):
    seen = []
    seen_set = set()
    for row in rows:
        u = row.get("post_user", "").strip()
        if u and u not in seen_set:
            seen.append(u)
            seen_set.add(u)
        if not all_users and len(seen) >= n:
            break
    return seen


def download(url, dest_path, retries=3):
    if os.path.exists(dest_path):
        return "skip"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(dest_path, "wb") as out:
                out.write(resp.read())
            return "ok"
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
            last_err = e
    raise last_err


def main():
    args = parse_args()

    if not os.path.exists(args.csv):
        print(f"CSV not found: {args.csv}")
        sys.exit(1)

    rows = load_rows(args.csv)
    target_users = pick_users(rows, args.users, args.all)
    target_set = set(target_users)
    print(f"Target users ({len(target_users)}){'' if args.all else ': ' + str(target_users)}")

    os.makedirs(args.out, exist_ok=True)

    jobs = []
    for row in rows:
        u = row.get("post_user", "").strip()
        url = row.get("selfieimage_s3", "").strip()
        if u in target_set and url:
            user_dir = os.path.join(args.out, u)
            os.makedirs(user_dir, exist_ok=True)
            filename = url.rsplit("/", 1)[-1]
            dest_path = os.path.join(user_dir, filename)
            jobs.append((u, url, dest_path))

    print(f"Total images to fetch: {len(jobs)}")

    ok = skip = fail = 0
    done = 0
    total = len(jobs)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(download, url, dest): (u, url, dest) for u, url, dest in jobs}
        for fut in as_completed(futures):
            u, url, dest = futures[fut]
            done += 1
            try:
                result = fut.result()
                if result == "ok":
                    ok += 1
                else:
                    skip += 1
            except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
                fail += 1
                print(f"FAIL user={u} url={url} error={e}")
            if done % 200 == 0 or done == total:
                print(f"progress {done}/{total} (ok={ok} skip={skip} fail={fail})")

    print(f"Done. downloaded={ok} skipped(existing)={skip} failed={fail}")
    for u in target_users:
        user_dir = os.path.join(args.out, u)
        count = len(os.listdir(user_dir)) if os.path.isdir(user_dir) else 0
        print(f"  user {u}: {count} files in {user_dir}")


if __name__ == "__main__":
    main()

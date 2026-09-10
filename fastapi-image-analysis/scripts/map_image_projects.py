"""Map every stored photograph to the CRM site it is of.

    python scripts/map_image_projects.py                 # dry run, reports only
    python scripts/map_image_projects.py --apply         # write `image_projects`
    python scripts/map_image_projects.py --limit 200      # a sample first
    python scripts/map_image_projects.py --apply --only-missing

**Nothing here spends.** Two reads of the CRM and one write of our own table; no
model is called and no photograph is fetched.

**What it costs is one unindexed scan per batch.** The photograph's own visit is
found through `dealerhistory.selfieimage_s3`, which carries no index -- about 4
seconds per batch of `DB_DETAIL_MAX_URLS` (64), so roughly five minutes for the
whole corpus of 5,016. That is exactly why the answer is stored rather than
joined at read time, and why this is a script rather than an endpoint.

**The mapping is a judgement and the basis is stored with it.** See
`app/core/image_project.py`: `fix` means matched to the project nearest the
photograph's own GPS fix, `only` that the account had one project, `recent` that
nothing could be matched on the ground -- and `recent` out of 276 projects is
noise, which is why `project_count` is kept and why the summary below breaks the
answers down by basis rather than reporting one total.

**Re-running is expected and safe.** A project created after the photograph
turns a `none` into a `fix`, so the rows are upserted; `--only-missing` skips
what already has a project and is the cheap way to pick up new CRM work.
"""
import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.image_project import (  # noqa: E402
    BASES,
    get_image_project_store,
    resolve_for_urls,
)
from app.core.record_db import get_record_db, record_db_enabled  # noqa: E402
from app.core.visit_db import get_visit_db  # noqa: E402
from app.config import get_settings  # noqa: E402

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")


def photographs(limit: int, only_missing: bool) -> list:
    """Every stored photograph that carries a link, newest first.

    `image_urls` is the register of what has been ingested, so it is the list --
    not `image_scenes`, which holds only what was successfully read, and not
    `image_intake`, whose rows are checks rather than photographs.
    """
    db = get_record_db()
    sql = (
        "SELECT u.image_id, u.source_url FROM image_urls u "
        # Every link, including the 1,029 the gate refused: those carry no
        # image and still carry a visit, a dealer and a site worth naming.
        "WHERE COALESCE(u.source_url, '') <> '' "
    )
    if only_missing:
        # A row already mapped to a project is left alone; a `none` is retried,
        # because that is the one the CRM may have learned something about.
        sql += (
            "AND NOT EXISTS (SELECT 1 FROM image_projects p "
            "WHERE p.url_sha256 = u.url_sha256 AND p.project_id IS NOT NULL) "
        )
    sql += "ORDER BY u.ingested_at DESC"
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return [(row["image_id"], row["source_url"]) for row in db.select(sql)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="write the mapping. Without it nothing is stored.")
    parser.add_argument("--limit", type=int, default=0, help="only the newest N photographs")
    parser.add_argument("--only-missing", action="store_true",
                        help="skip photographs already mapped to a project")
    parser.add_argument("--radius-m", type=float, default=None,
                        help="how close a project must be to match on the ground "
                             "(default SITE_CLUSTER_RADIUS_M)")
    args = parser.parse_args()

    if not record_db_enabled():
        print("No record database is configured, so there is nothing to map or to store.")
        return 2

    settings = get_settings()
    batch = max(1, int(getattr(settings, "db_detail_max_urls", 64) or 64))
    radius = args.radius_m if args.radius_m is not None else getattr(
        settings, "site_cluster_radius_m", 150.0
    )

    wanted = photographs(args.limit, args.only_missing)
    if not wanted:
        print("No photographs to map.")
        return 0

    print(f"{len(wanted)} photograph(s) to map, {batch} per batch, "
          f"radius {radius:.0f} m{'' if args.apply else '  (DRY RUN -- nothing is stored)'}")

    store = get_image_project_store()
    visit_db = get_visit_db()
    counts = {basis: 0 for basis in BASES}
    projects: set = set()
    dealers_without_project: set = set()
    written = 0
    started = time.perf_counter()

    for at in range(0, len(wanted), batch):
        chunk = wanted[at:at + batch]
        mapped = resolve_for_urls(chunk, visit_db=visit_db, radius_m=radius)
        for one in mapped:
            counts[one.basis] = counts.get(one.basis, 0) + 1
            if one.project_id:
                projects.add(one.project_id)
            elif one.dealer_id:
                dealers_without_project.add(one.dealer_id)
        if args.apply:
            written += store.put_many(mapped)
        done = min(at + batch, len(wanted))
        print(f"  {done}/{len(wanted)}  "
              + "  ".join(f"{basis}={counts.get(basis, 0)}" for basis in BASES)
              + f"   {time.perf_counter() - started:.0f}s", flush=True)

    total = sum(counts.values())
    matched = counts.get("fix", 0) + counts.get("only", 0) + counts.get("recent", 0)
    print()
    print(f"Mapped {matched} of {total} photographs to a CRM project, "
          f"{len(projects)} distinct project(s).")
    for basis in BASES:
        n = counts.get(basis, 0)
        if not n:
            continue
        share = (n / total) * 100 if total else 0
        note = {
            "fix": "matched to the project nearest the photograph's own fix -- the only "
                   "basis that is about this site",
            "only": "the account had exactly one project, so there was nothing to choose",
            "recent": "NOTHING MATCHED ON THE GROUND: the newest project on the account. "
                      "Weak evidence about the photograph; read `project_count` per row",
            "none": "the account has no project row at all -- ordinary for a dealer or "
                    "mason with no IHB site",
        }[basis]
        print(f"  {basis:7} {n:>5} ({share:4.1f}%)  {note}")
    if dealers_without_project:
        print(f"\n{len(dealers_without_project)} dealer(s) carried photographs and no project.")
    if args.apply:
        print(f"\nWrote {written} row(s) to `image_projects`.")
        print("On the record now:", store.counts(), f"| with a project: {store.mapped()}")
    else:
        print("\nDry run. Re-run with --apply to store this.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

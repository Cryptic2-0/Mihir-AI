"""Export every image flagged `construction_present` to construction.csv.

Joins image_scenes (construction_present=1) -> image_urls (image_id -> source_url)
-> dealerhistory (source_url -> the visit row), and writes one CSV row per image.
"""
import csv
import sys
import time

from app.config import get_settings
from app.core.record_db import get_record_db
from app.core.visit_db import VisitDatabase, VisitDatabaseError


def main() -> None:
    settings = get_settings()

    record_db = get_record_db()
    rows = record_db.select(
        """
        SELECT s.image_id, u.source_url, s.construction_state, s.construction_stage
        FROM image_scenes s
        JOIN image_urls u ON u.image_id = s.image_id
        WHERE s.construction_present = 1
          AND u.source_url <> ''
        ORDER BY s.image_id
        """
    )
    rows = [
        (row["image_id"], row["source_url"], row["construction_state"], row["construction_stage"])
        for row in rows
    ]

    print(f"{len(rows)} construction-flagged image(s) in image_scenes/image_urls", file=sys.stderr)

    urls = [row[1] for row in rows]
    visit_db = VisitDatabase(settings)
    # details_for_urls caps one call's uncached lookups at DB_DETAIL_MAX_URLS
    # and drops the rest rather than refusing -- fine for a live screen, not
    # for this one-shot export, so the lookup is chunked to that cap instead.
    chunk_size = max(1, int(settings.db_detail_max_urls) or len(urls) or 1)
    details: dict = {}
    for i in range(0, len(urls), chunk_size):
        chunk = urls[i : i + chunk_size]
        print(f"Looking up dealerhistory for {i + 1}-{i + len(chunk)} of {len(urls)}...", file=sys.stderr)
        for attempt in range(3):
            try:
                details.update(visit_db.details_for_urls(chunk))
                break
            except VisitDatabaseError as exc:
                if attempt == 2:
                    print(f"  gave up on this chunk: {exc}", file=sys.stderr)
                    break
                print(f"  retrying ({exc})", file=sys.stderr)
                time.sleep(3)

    fieldnames = [
        "image_id",
        "source_url",
        "construction_state",
        "construction_stage",
        "dealer_id",
        "post_user",
        "visit_date",
        "entry_timestamp",
        "latitude",
        "longitude",
        "location",
        "dealerhistory_match",
    ]

    out_path = "construction.csv"
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for image_id, source_url, construction_state, construction_stage in rows:
            detail = details.get(source_url)
            writer.writerow(
                {
                    "image_id": image_id,
                    "source_url": source_url,
                    "construction_state": construction_state,
                    "construction_stage": construction_stage,
                    "dealer_id": detail.dealer_id if detail else "",
                    "post_user": detail.post_user if detail else "",
                    "visit_date": detail.visit_date if detail else "",
                    "entry_timestamp": detail.entry_timestamp if detail else "",
                    "latitude": detail.latitude if detail else "",
                    "longitude": detail.longitude if detail else "",
                    "location": detail.location if detail else "",
                    "dealerhistory_match": "yes" if detail else "no",
                }
            )

    matched = sum(1 for row in rows if row[1] in details)
    print(f"Wrote {len(rows)} row(s) to {out_path}; {matched} matched a dealerhistory row", file=sys.stderr)


if __name__ == "__main__":
    main()

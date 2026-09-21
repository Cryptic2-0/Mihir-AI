"""Stand the stored corpus upright: the photographs ingested before app/core/upright.py.

For every `image_scenes` row with no `upright_turn` whose `image_orientation` is
not plain `portrait`/`landscape` -- the rows most likely to be turned:

  1. fetch the photograph off its link and confirm the bytes still hash to the
     stored `image_id` (a link whose file changed is skipped, not re-embedded);
  2. ask the 2x2 grid question (`UprightClient.find`, $0.000123);
  3. record `upright_turn`; and if it is not 0, embed the turned copy and replace
     the vector under the SAME id, its metadata kept and `upright_turn` added.

The questionnaire is NOT re-read -- that would be $0.0027 a photograph. Its
answers stay as read off the sideways file; `upright_turn` is what tells a screen
which way to draw it.

Sequential, resumable (a row with `upright_turn` set is never asked again), and
capped: it stops before a call that would take the run over `--max-usd`.

    python scripts/backfill_upright.py --dry-run          # count and price only
    python scripts/backfill_upright.py --limit 20         # a first slice
    python scripts/backfill_upright.py                    # the rest
"""
import argparse
import asyncio
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings  # noqa: E402
from app.core.costing import IMAGE_EMBED_TOKENS, Usage  # noqa: E402
from app.core.gemini_client import get_gemini_client  # noqa: E402
from app.core.image_fetch import fetch_image  # noqa: E402
from app.core.image_id import content_id  # noqa: E402
from app.core.scene_record import get_scene_record_store  # noqa: E402
from app.core.upright import get_upright_client, turned  # noqa: E402
from app.core.vector_store import get_vector_store  # noqa: E402

CHECK_USD = 0.000123  # measured: 352 tokens in, 7 out


def _pending(db, limit):
    """Rows not yet checked, most likely turned first, each with one fetchable link."""
    sql = (
        "SELECT s.image_id, s.image_orientation, "
        "  (SELECT u.source_url FROM image_urls u WHERE u.image_id = s.image_id "
        "     AND (u.source_url LIKE 'http%%' OR u.source_url LIKE 'decoy://%%') "
        "   ORDER BY u.source_url LIMIT 1) AS link "
        "FROM image_scenes s "
        "WHERE s.upright_turn IS NULL "
        "  AND COALESCE(s.image_orientation, '') NOT IN ('portrait', 'landscape') "
        "ORDER BY s.image_id"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    return db.select(sql)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--limit", type=int, default=0, help="rows this run; 0 is all")
    parser.add_argument("--max-usd", type=float, default=1.0, help="stop before exceeding")
    parser.add_argument("--dry-run", action="store_true", help="count and price, spend nothing")
    args = parser.parse_args()

    settings = get_settings()
    embed_usd = IMAGE_EMBED_TOKENS * settings.price_embed_per_m / 1e6
    db = get_scene_record_store().db  # also adds `upright_turn` to an older table
    rows = _pending(db, args.limit)
    print(f"{len(rows)} row(s) to check; up to ${len(rows) * (CHECK_USD + embed_usd):.4f} "
          f"if every one turns out turned (check ${CHECK_USD}, embed ${embed_usd:.6f})")
    by_label = Counter(str(row.get("image_orientation") or "") for row in rows)
    print("by label:", dict(by_label))
    if args.dry_run:
        return

    checker = get_upright_client()
    gemini = get_gemini_client()
    store = get_vector_store()
    spent = 0.0
    outcome = Counter()
    turns = Counter()
    for number, row in enumerate(rows, start=1):
        image_id, link = row["image_id"], row.get("link")
        if spent + CHECK_USD + embed_usd > args.max_usd:
            print(f"stopping: the next photograph could take the run over ${args.max_usd}")
            break
        if not link:
            outcome["no_link"] += 1
            continue
        try:
            data, _mime = await fetch_image(link)
        except Exception as exc:  # noqa: BLE001 -- one dead link must not end the run
            outcome["fetch_failed"] += 1
            print(f"  {image_id}: fetch failed: {str(exc)[:80]}")
            continue
        if content_id(data) != image_id:
            # The file behind the link is not the one that was embedded. Turning
            # and re-embedding it would put another photograph under this id.
            outcome["bytes_changed"] += 1
            continue

        found = await checker.find(data)
        spent += found.usage.cost_usd(settings)
        if found.turn is None:
            outcome["no_answer"] += 1
            print(f"  {image_id}: no answer: {found.error[:80]}")
            continue
        turns[found.turn] += 1

        if found.turn:
            rotated, rotated_mime = turned(data, found.turn)
            vector = await gemini.embed_image(rotated, rotated_mime)
            spent += Usage(image_embed_tokens=IMAGE_EMBED_TOKENS, estimated=False).cost_usd(settings)
            meta = dict(store.get(image_id) or {})
            meta["upright_turn"] = found.turn
            store.upsert(ids=[image_id], embeddings=[vector], metadatas=[meta])
            outcome["re_embedded"] += 1
        else:
            meta = store.get(image_id)
            if meta is not None and "upright_turn" not in meta:
                vector = store.get_vector(image_id)
                if vector:
                    store.upsert(ids=[image_id], embeddings=[vector],
                                 metadatas=[{**meta, "upright_turn": 0}])
            outcome["already_upright"] += 1
        db.execute(
            "UPDATE image_scenes SET upright_turn = %s WHERE image_id = %s",
            (found.turn, image_id),
        )
        if number % 25 == 0:
            print(f"{number}/{len(rows)}  ${spent:.4f}  {dict(outcome)}  turns {dict(turns)}",
                  flush=True)

    print(f"\ndone: {dict(outcome)}")
    print(f"turns applied (degrees clockwise): {dict(turns)}")
    print(f"spent ${spent:.4f}")


if __name__ == "__main__":
    asyncio.run(main())

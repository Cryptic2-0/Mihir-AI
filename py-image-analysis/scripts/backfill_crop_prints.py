"""Add the part hashes to prints written before they existed. Free: no download, no model.

Each print keeps its greyscale thumbnail, and the part hashes -- centre, edges,
corners, see `near_copy.crop_hashes` -- are computed from it. Resumable: a print
that already has them is skipped. Run it again after a fill that was started on
older code.

    python scripts/backfill_crop_prints.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.near_copy import crop_hashes_of  # noqa: E402
from app.core.print_record import get_print_record_store  # noqa: E402


def main() -> int:
    store = get_print_record_store()
    done = failed = 0
    started = time.time()
    while True:
        batch = store.without_crops(500)
        if not batch:
            break
        for image_id, thumb in batch:
            try:
                store.set_crops(image_id, crop_hashes_of(thumb))
                done += 1
            except Exception as exc:  # noqa: BLE001 -- one bad thumbnail must not end the run
                failed += 1
                print(f"skipped {image_id}: {type(exc).__name__}: {exc}", flush=True)
        if failed and failed >= len(batch):
            break
        print(f"{done} prints given their part hashes ({time.time() - started:.0f} s)", flush=True)
    print(f"finished: {done} done, {failed} failed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

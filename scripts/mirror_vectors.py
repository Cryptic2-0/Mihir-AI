"""Copy the vectors already in Pinecone into the local `image_vectors` table.

`VECTOR_BACKEND=both` mirrors every vector written from that moment on. It does
nothing for the ones written before it was switched on, and those are the
expensive ones -- the corpus that has already been paid for. This is the
one-off that closes the gap, and the check that says whether it stayed closed.

    python -m scripts.mirror_vectors               # copy what is missing
    python -m scripts.mirror_vectors --verify      # compare, change nothing
    python -m scripts.mirror_vectors --all         # re-copy every vector

The image namespace is what gets done unless `--namespace` names another. It
used to be two -- the scene descriptions had a namespace of their own -- and
nothing embeds text any more, so there is one. `--namespace scene` still reaches
the old vectors if there is a reason to.

Nothing is ever deleted: a vector in the mirror that Pinecone no longer has is
reported by `--verify` and left alone, because "Pinecone lost it" and "Pinecone
never had it" look identical from here and only one of those is a reason to
delete the backup. To empty the retired scene namespace on purpose, run
`python -m scripts.drop_scene_vectors`.

Reads cost nothing at Gemini -- the vectors already exist, this only moves them
-- but Pinecone's `fetch` is billed as read units by some plans, so `--verify`
on a 59,000-image index is not free. It fetches in pages of `--batch` and
reports as it goes.
"""
import argparse
import logging
import sys
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from app.config import get_settings
from app.core.vector_store import PineconeVectorStore
from app.core.vector_store_pg import PgVectorStore, decode_vector

logger = logging.getLogger("mirror_vectors")

# Pinecone's fetch takes up to 1,000 ids, but each 1,536-float vector is ~6 KiB
# of JSON on the way back, so 1,000 is a 6 MiB response. 200 keeps a page near
# 1 MiB and keeps the progress line moving.
DEFAULT_BATCH = 200

# Two float32 values that differ by less than this are the same number that has
# been through a JSON round trip. float32 carries ~7 significant digits, so
# anything above 1e-6 on a unit vector is a real difference, not a rounding one.
TOLERANCE = 1e-6


def _pinecone_ids(store: PineconeVectorStore, batch: int) -> Iterator[List[str]]:
    """Every vector id in the namespace, in pages.

    `Index.list` paginates for us and yields a list per page. Older clients
    only have `list_paginated`, so both are handled -- this script is the kind
    that gets run once a year, and failing on an AttributeError at that point
    is worse than eight lines here.
    """
    namespace = store.namespace or None
    lister = getattr(store.index, "list", None)
    if lister is not None:
        for page in lister(namespace=namespace, limit=batch):
            if page:
                yield list(page)
        return

    token = None
    while True:
        response = store.index.list_paginated(namespace=namespace, limit=batch, pagination_token=token)
        ids = [getattr(entry, "id", entry) for entry in (getattr(response, "vectors", None) or [])]
        if ids:
            yield ids
        pagination = getattr(response, "pagination", None)
        token = getattr(pagination, "next", None) if pagination else None
        if not token:
            return


def _fetch(store: PineconeVectorStore, ids: Sequence[str]) -> Dict[str, Tuple[List[float], dict]]:
    """The values and metadata for a page of ids."""
    response = store.index.fetch(ids=list(ids), namespace=store.namespace)
    out: Dict[str, Tuple[List[float], dict]] = {}
    for doc_id, vector in (getattr(response, "vectors", {}) or {}).items():
        values = list(getattr(vector, "values", None) or [])
        metadata = getattr(vector, "metadata", None)
        out[doc_id] = (values, dict(metadata) if metadata else {})
    return out


def _first_difference(left: Sequence[float], right: Sequence[float]) -> Optional[str]:
    """Why two vectors differ, or None if they do not."""
    if len(left) != len(right):
        return f"{len(left)} dimensions against {len(right)}"
    for index, (a, b) in enumerate(zip(left, right)):
        if abs(a - b) > TOLERANCE:
            return f"value {index} is {a:.8f} against {b:.8f}"
    return None


def mirror_namespace(namespace: Optional[str], *, verify: bool, copy_all: bool, batch: int, client=None) -> Dict[str, int]:
    """One namespace, copied or compared. Returns the counts for the report."""
    source = PineconeVectorStore(client=client, namespace=namespace)
    target = PgVectorStore(namespace=source.namespace)

    counts = {"seen": 0, "copied": 0, "present": 0, "missing": 0, "differs": 0, "empty": 0}
    pending_ids: List[str] = []
    pending_vectors: List[List[float]] = []
    pending_metadata: List[dict] = []

    for page in _pinecone_ids(source, batch):
        fetched = _fetch(source, page)
        for doc_id in page:
            counts["seen"] += 1
            values, metadata = fetched.get(doc_id, ([], {}))
            if not values:
                # Fetched without values: the id exists but the page did not
                # carry the numbers, which is a Pinecone response this script
                # cannot mirror. Counted rather than guessed at.
                counts["empty"] += 1
                logger.warning("'%s' came back from Pinecone with no values; skipped", doc_id)
                continue

            stored = target.get_vector(doc_id)
            if stored is None:
                counts["missing"] += 1
                needs_write = True
            else:
                counts["present"] += 1
                difference = _first_difference(values, stored)
                if difference:
                    counts["differs"] += 1
                    logger.warning("'%s' differs between Pinecone and the mirror: %s", doc_id, difference)
                # A row that is already identical is rewritten only on --all.
                needs_write = bool(difference) or copy_all

            if verify or not needs_write:
                continue
            pending_ids.append(doc_id)
            pending_vectors.append(values)
            pending_metadata.append(metadata)

        if pending_ids:
            target.upsert(pending_ids, pending_vectors, pending_metadata)
            counts["copied"] += len(pending_ids)
            pending_ids, pending_vectors, pending_metadata = [], [], []

        print(
            f"  namespace '{source.namespace or '(default)'}': "
            f"{counts['seen']} seen, {counts['copied']} copied, "
            f"{counts['missing']} were missing, {counts['differs']} differ",
            end="\r",
            flush=True,
        )

    print()
    counts["mirror_total"] = target.count()
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare only; write nothing")
    parser.add_argument("--all", dest="copy_all", action="store_true", help="re-copy every vector, not only the missing ones")
    parser.add_argument("--namespace", help="one namespace; the image namespace by default")
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH, help=f"ids per Pinecone fetch (default {DEFAULT_BATCH})")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()

    if args.namespace is not None:
        namespaces = [args.namespace]
    else:
        namespaces = [settings.pinecone_namespace]

    # One client, reused across every namespace named, rather than a handshake each.
    from pinecone import Pinecone

    client = Pinecone(api_key=settings.pinecone_api_key)

    action = "Verifying" if args.verify else "Mirroring"
    print(f"{action} Pinecone index '{settings.pinecone_index}' into image_vectors")

    total_differs = 0
    total_missing = 0
    for namespace in namespaces:
        counts = mirror_namespace(
            namespace, verify=args.verify, copy_all=args.copy_all, batch=args.batch, client=client
        )
        label = namespace or "(default)"
        print(
            f"  {label}: {counts['seen']} in Pinecone, {counts['mirror_total']} in the mirror, "
            f"{counts['copied']} copied, {counts['missing']} were missing, "
            f"{counts['differs']} differ, {counts['empty']} unreadable"
        )
        total_differs += counts["differs"]
        total_missing += 0 if not args.verify else counts["missing"]

    if args.verify and (total_missing or total_differs):
        print(f"\n{total_missing} missing and {total_differs} differing. Run without --verify to fix.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

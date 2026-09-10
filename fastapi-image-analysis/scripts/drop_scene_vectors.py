"""Empty the retired scene namespace, once.

The scene descriptions used to be embedded as a second vector each -- one
`embedContent` call per image on top of the image's own -- and those vectors
lived in a Pinecone namespace of their own, `scene`, mirrored into
`image_vectors` under the same name. Nothing writes or reads them any more. This
is the one-off that clears them out.

    python -m scripts.drop_scene_vectors --dry-run    # count them, delete nothing
    python -m scripts.drop_scene_vectors              # ask, then delete
    python -m scripts.drop_scene_vectors --yes        # do not ask

Both sides are handled independently and a failure on one does not stop the
other. That is deliberate, because the likely failure is specific: Pinecone's
free tier caps reads at 1 GB a month and this project's is spent, so `list` and
`describe_index_stats` come back 429 while the local mirror is perfectly
reachable. A run that could not reach Pinecone still empties the mirror, and
says which half it did.

**This deletes vectors and is not reversible.** They cost about $0.000116 each
to produce (~258 tokens at PRICE_EMBED_PER_M) and re-creating them would mean
re-running a pipeline that no longer has the code to do it. Nothing reads them,
which is the argument for deleting them; that they are unrecoverable is the
argument for the confirmation prompt.

The SQL columns that described these vectors are a separate step -- see the
"Retiring the scene vectors" section at the end of scripts/postgres_init.sql.
"""
import argparse
import logging
import sys
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402

logger = logging.getLogger("drop_scene_vectors")

# What the namespace was called. It was `PINECONE_SCENE_NAMESPACE`, a setting
# that no longer exists -- so the name lives here, in the script that is the
# last thing to need it, rather than in the config of a service that does not.
SCENE_NAMESPACE = "scene"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--namespace",
        default=SCENE_NAMESPACE,
        help=f"The namespace to empty (default '{SCENE_NAMESPACE}')",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Report the counts and delete nothing"
    )
    parser.add_argument("--yes", action="store_true", help="Do not ask before deleting")
    return parser.parse_args(argv)


def _stores(namespace: str, settings) -> List[Tuple[str, object]]:
    """The stores that could be holding these vectors, named for reporting.

    Read off `VECTOR_BACKEND` rather than assuming both: an install that only
    ever wrote Pinecone has no `image_vectors` table, and opening a record
    database to prove it is empty would be a connection spent on nothing.
    """
    backend = settings.vector_backend
    stores: List[Tuple[str, object]] = []

    if backend in ("pinecone", "both"):
        from app.core.vector_store import PineconeVectorStore

        stores.append(("Pinecone", PineconeVectorStore(namespace=namespace)))

    if backend in ("postgres", "both"):
        from app.core.vector_store_pg import PgVectorStore

        stores.append(("the local mirror", PgVectorStore(namespace=namespace, settings=settings)))

    return stores


def _count(label: str, store) -> Optional[int]:
    """How many vectors this store holds, or None when it would not say.

    None and 0 are different answers and are kept apart: 0 is "there is nothing
    to delete", None is "this store could not be read", and only the first is a
    reason to skip the delete.
    """
    try:
        return int(store.count())
    except Exception as exc:
        print(f"  {label}: could not be counted -- {exc}")
        return None


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()

    namespace = args.namespace
    stores = _stores(namespace, settings)
    if not stores:
        print(f"VECTOR_BACKEND is '{settings.vector_backend}', which holds no vectors anywhere.")
        return 0

    print(f"\nScene vectors in namespace '{namespace}':")
    counted = [(label, store, _count(label, store)) for label, store in stores]
    for label, _store, count in counted:
        if count is not None:
            print(f"  {label}: {count}")

    # A store that would not answer is still emptied. "Could not be counted" is
    # usually a read quota, and a delete is a write -- refusing to clean up
    # because the count was unavailable would leave the vectors there forever.
    targets = [(label, store) for label, store, count in counted if count != 0]
    if not targets:
        print("\nNothing to delete.")
        return 0

    if args.dry_run:
        print("\nDry run: nothing was deleted.")
        return 0

    if not args.yes:
        print(
            "\nThis permanently deletes those vectors. Nothing reads them -- the scene "
            "descriptions themselves are still in `image_scenes.scene_text` -- but they "
            "cannot be re-created, because the code that embedded them is gone."
        )
        if input("Type DELETE to proceed: ").strip() != "DELETE":
            print("Cancelled.")
            return 1

    failed = 0
    for label, store in targets:
        try:
            store.clear()
            print(f"  {label}: emptied")
        except Exception as exc:
            failed += 1
            print(f"  {label}: FAILED -- {exc}")

    if failed:
        print(f"\n{failed} store(s) were not emptied. Fix the cause and run this again.")
        return 1
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

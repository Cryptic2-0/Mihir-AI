"""Vector database abstraction: Pinecone, local PostgreSQL, or both at once.

`VECTOR_BACKEND` picks which. `both` is the arrangement this service is meant to
run in -- every vector written to Pinecone is written to `image_vectors` in
`uzi_image_analysis` in the same call, so the corpus survives the index being
deleted, the project changing hands or the free tier lapsing. See
`DualVectorStore` below and app/core/vector_store_pg.py.
"""
import abc
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings

logger = logging.getLogger(__name__)

# (id, score, metadata)
SearchHit = Tuple[str, float, Optional[Dict[str, Any]]]


class VectorStoreError(RuntimeError):
    """Raised when the vector database cannot serve a request."""


class VectorStore(abc.ABC):
    """Backend-agnostic vector storage interface.

    Kept deliberately narrow so an alternative backend (pgvector, Qdrant, …)
    can be dropped in without touching the service or endpoint layers.
    """

    @abc.abstractmethod
    def upsert(self, ids: List[str], embeddings: List[List[float]], metadatas: Optional[List[Dict[str, Any]]] = None) -> None:
        pass

    @abc.abstractmethod
    def search(self, query_embedding: List[float], top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[SearchHit]:
        pass

    @abc.abstractmethod
    def delete(self, ids: List[str]) -> None:
        pass

    @abc.abstractmethod
    def clear(self) -> None:
        """Remove every vector in the namespace."""

    @abc.abstractmethod
    def get(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """Return the stored metadata for an id, or None if absent."""

    @abc.abstractmethod
    def exists(self, doc_id: str) -> bool:
        pass

    @abc.abstractmethod
    def count(self) -> int:
        pass


class PineconeVectorStore(VectorStore):
    """Pinecone-backed implementation.

    Note that Pinecone's cosine metric returns a *similarity* in [-1, 1]
    directly -- unlike ChromaDB, which returns a distance. Scores are clamped
    to [0, 1] so the API contract stays "higher is more similar".
    """

    def __init__(self, client=None, namespace: Optional[str] = None):
        settings = get_settings()
        self.namespace = settings.pinecone_namespace if namespace is None else namespace
        self.dimension = settings.embedding_dimension
        self.index_name = settings.pinecone_index

        if client is not None:
            self.client = client
        else:
            from pinecone import Pinecone

            self.client = Pinecone(api_key=settings.pinecone_api_key)

        self._ensure_index(settings)
        self.index = self.client.Index(self.index_name)

    def _ensure_index(self, settings) -> None:
        """Create the index if it is missing, then verify its dimension."""
        from pinecone import ServerlessSpec

        if not self.client.has_index(self.index_name):
            if not settings.pinecone_create_index:
                raise VectorStoreError(
                    f"Pinecone index '{self.index_name}' does not exist and "
                    "PINECONE_CREATE_INDEX is disabled"
                )
            logger.info(
                "Creating Pinecone index '%s' (dim=%d, metric=cosine, %s/%s)",
                self.index_name, self.dimension, settings.pinecone_cloud, settings.pinecone_region,
            )
            self.client.create_index(
                name=self.index_name,
                dimension=self.dimension,
                metric="cosine",
                spec=ServerlessSpec(cloud=settings.pinecone_cloud, region=settings.pinecone_region),
            )
            self._wait_until_ready(settings.pinecone_timeout_seconds)

        described = self.client.describe_index(self.index_name)
        actual = getattr(described, "dimension", None)
        if actual is not None and actual != self.dimension:
            raise VectorStoreError(
                f"Pinecone index '{self.index_name}' has dimension {actual}, but "
                f"{settings.gemini_embedding_model} produces {self.dimension}. "
                "Use a different PINECONE_INDEX or recreate it."
            )

    def _wait_until_ready(self, timeout_seconds: int) -> None:
        """Poll until a freshly created index reports ready."""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            described = self.client.describe_index(self.index_name)
            status = getattr(described, "status", None)
            ready = status.get("ready") if isinstance(status, dict) else getattr(status, "ready", None)
            if ready:
                logger.info("Pinecone index '%s' is ready", self.index_name)
                return
            time.sleep(2)
        raise VectorStoreError(
            f"Pinecone index '{self.index_name}' was not ready within {timeout_seconds}s"
        )

    def upsert(self, ids, embeddings, metadatas=None):
        metadatas = metadatas or [{} for _ in ids]
        vectors = [
            {"id": doc_id, "values": list(embedding), "metadata": dict(metadata or {})}
            for doc_id, embedding, metadata in zip(ids, embeddings, metadatas)
        ]
        self.index.upsert(vectors=vectors, namespace=self.namespace)

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        response = self.index.query(
            vector=list(query_embedding),
            top_k=top_k,
            namespace=self.namespace,
            filter=filter_metadata or None,
            include_metadata=True,
        )
        hits = []
        for match in getattr(response, "matches", []) or []:
            # Pinecone cosine scores are similarities already; clamp for the contract.
            score = max(0.0, min(1.0, float(match.score)))
            hits.append((match.id, score, dict(match.metadata) if match.metadata else None))
        return hits

    def delete(self, ids):
        self.index.delete(ids=list(ids), namespace=self.namespace)

    def clear(self):
        try:
            self.index.delete(delete_all=True, namespace=self.namespace)
        except Exception as exc:
            # Pinecone 404s on delete_all when the namespace has never held a
            # vector. An empty namespace is the state the caller asked for, so
            # that is a success, not a failure.
            if "404" in str(exc) or "not found" in str(exc).lower():
                logger.info("Namespace '%s' was already empty", self.namespace)
                return
            raise

    def get(self, doc_id):
        response = self.index.fetch(ids=[doc_id], namespace=self.namespace)
        vectors = getattr(response, "vectors", {}) or {}
        vector = vectors.get(doc_id)
        if vector is None:
            return None
        metadata = getattr(vector, "metadata", None)
        return dict(metadata) if metadata else {}

    def exists(self, doc_id):
        return self.get(doc_id) is not None

    def count(self):
        """Vectors in *this* namespace.

        `total_vector_count` spans every namespace, so once scene vectors exist
        alongside the images it over-reports -- 10 for 9 images and 1 scene.
        The per-namespace map is the number wanted; the total is only a
        fallback for a response that carries no map at all.

        Writes go to the unnamed namespace as "", but the stats response calls
        that same namespace "__default__", so both keys have to be tried.
        """
        stats = self.index.describe_index_stats()
        namespaces = getattr(stats, "namespaces", None) or {}
        if namespaces:
            keys = [self.namespace] if self.namespace else ["__default__", ""]
            for key in keys:
                summary = namespaces.get(key)
                if summary is not None:
                    return int(getattr(summary, "vector_count", 0) or 0)
            return 0
        return int(getattr(stats, "total_vector_count", 0) or 0)


class MirrorWriteError(VectorStoreError):
    """The mirror refused a write that the read backend accepted.

    Only ever raised when `VECTOR_MIRROR_STRICT` is on. Its own class so a
    caller can tell "the vector is not indexed" from "the vector is indexed but
    is not backed up", which are different incidents with different fixes.
    """


class DualVectorStore(VectorStore):
    """Two backends, written together and read from one.

    The point is durability, not redundancy of reads. Pinecone is the corpus the
    service searches; the mirror exists so that corpus can be rebuilt without
    paying Gemini to embed 59,000 images a second time. So every write goes to
    both and every read goes to exactly one -- `VECTOR_READ_BACKEND`, which is
    the same one every time rather than whichever answers first, because two
    backends that quietly disagree about a fraud threshold must show up as a
    disagreement rather than as a coin toss.

    **A failing mirror does not fail the ingest, by default.** The read backend
    is written first and its failure is raised; the mirror is written second and
    its failure is logged. An ingest run that has already spent money embedding
    an image should not throw that away because the local disk is full -- the
    image is indexed, and the mirror has a hole that
    `python -m scripts.mirror_vectors` fills afterwards. `VECTOR_MIRROR_STRICT`
    inverts that for an install where an un-mirrored vector is the worse
    outcome, and then the write raises `MirrorWriteError`.

    **Deletes go to both, and a failure there is loud either way.** A vector
    deleted from one copy and left in the other is the mirror being wrong rather
    than incomplete, and a later restore would resurrect it.
    """

    def __init__(self, read_store: VectorStore, mirror_store: VectorStore, strict: bool = False, read_name: str = "primary", mirror_name: str = "mirror"):
        self.read_store = read_store
        self.mirror_store = mirror_store
        self.strict = strict
        self.read_name = read_name
        self.mirror_name = mirror_name

    def _mirror(self, operation: str, call, *args) -> None:
        """Run one write against the mirror, and decide what its failure means."""
        try:
            call(*args)
        except Exception as exc:
            message = (
                f"The {self.mirror_name} vector store failed to {operation}: {exc}. "
                f"The {self.read_name} store has the write; the mirror does not. "
                "Backfill with `python -m scripts.mirror_vectors`."
            )
            if self.strict:
                raise MirrorWriteError(message) from exc
            logger.warning("%s", message)

    def upsert(self, ids, embeddings, metadatas=None):
        ids = list(ids)
        embeddings = [list(embedding) for embedding in embeddings]
        metadatas = list(metadatas) if metadatas is not None else None
        self.read_store.upsert(ids, embeddings, metadatas)
        self._mirror("upsert", self.mirror_store.upsert, ids, embeddings, metadatas)

    def delete(self, ids):
        ids = list(ids)
        self.read_store.delete(ids)
        self._mirror("delete", self.mirror_store.delete, ids)

    def clear(self):
        self.read_store.clear()
        self._mirror("clear", self.mirror_store.clear)

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        return self.read_store.search(query_embedding, top_k=top_k, filter_metadata=filter_metadata)

    def get(self, doc_id):
        return self.read_store.get(doc_id)

    def exists(self, doc_id):
        return self.read_store.exists(doc_id)

    def count(self):
        return self.read_store.count()

    def mirror_count(self) -> int:
        """How many vectors the mirror holds. Not part of `VectorStore`.

        The one number that says whether the backup is keeping up, which
        `count()` cannot report because it deliberately answers for the read
        backend alone.
        """
        return self.mirror_store.count()


# --- which backend a caller gets ----------------------------------------------

PINECONE = "pinecone"
POSTGRES = "postgres"
BOTH = "both"


def _build(namespace: Optional[str] = None, pinecone_client=None) -> VectorStore:
    """One namespace's store, as `VECTOR_BACKEND` describes it.

    `namespace` is None for the image corpus, which is every caller there is
    now. It stays a parameter because the backends are per-namespace objects and
    flattening that into the one live value would be a rewrite of both of them
    for no gain.
    """
    settings = get_settings()
    backend = settings.vector_backend

    if backend == POSTGRES:
        from app.core.vector_store_pg import PgVectorStore

        return PgVectorStore(namespace=namespace, settings=settings)

    pinecone = PineconeVectorStore(client=pinecone_client, namespace=namespace)
    if backend == PINECONE:
        return pinecone

    from app.core.vector_store_pg import PgVectorStore

    postgres = PgVectorStore(namespace=namespace, settings=settings)
    reads_pinecone = settings.vector_read_backend == PINECONE
    read_store, mirror_store = (pinecone, postgres) if reads_pinecone else (postgres, pinecone)
    return DualVectorStore(
        read_store=read_store,
        mirror_store=mirror_store,
        strict=settings.vector_mirror_strict,
        read_name=PINECONE if reads_pinecone else POSTGRES,
        mirror_name=POSTGRES if reads_pinecone else PINECONE,
    )


_vector_store: Optional[VectorStore] = None
_store_lock = threading.Lock()


def get_vector_store() -> VectorStore:
    """The one store there is: image vectors, in the default namespace.

    There used to be a second, `get_scene_vector_store()`, holding a text
    embedding of each scene description in a namespace of its own. Nothing
    embeds text any more -- the image is the only thing that goes to
    `embedContent` -- so there is one namespace, and `namespace=None` is not a
    default among several but the only value there is. `scripts/drop_scene_vectors.py`
    is what reaches the old namespace, once, to empty it.
    """
    global _vector_store
    if _vector_store is None:
        with _store_lock:
            if _vector_store is None:
                _vector_store = _build(namespace=None)
    return _vector_store


def reset_vector_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _vector_store
    with _store_lock:
        _vector_store = None

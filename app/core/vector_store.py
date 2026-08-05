"""Vector database abstraction, backed by Pinecone."""
import abc
import logging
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


_vector_store: Optional[VectorStore] = None
_scene_vector_store: Optional[VectorStore] = None


def get_vector_store() -> VectorStore:
    global _vector_store
    if _vector_store is None:
        _vector_store = PineconeVectorStore()
    return _vector_store


def get_scene_vector_store() -> VectorStore:
    """Store for scene-description vectors, in its own namespace.

    Same index and the same 3072 dimensions -- one embedding model produces
    both -- but a separate namespace, because these vectors are text. In the
    image namespace they would surface in every image search and be scored
    against thresholds calibrated on image-to-image similarity.
    """
    global _scene_vector_store
    if _scene_vector_store is None:
        settings = get_settings()
        if settings.pinecone_scene_namespace == settings.pinecone_namespace:
            raise VectorStoreError(
                "PINECONE_SCENE_NAMESPACE must differ from PINECONE_NAMESPACE; "
                "sharing one puts text vectors into every image search"
            )
        # Reuse the image store's connection rather than opening a second one.
        primary = get_vector_store()
        _scene_vector_store = PineconeVectorStore(
            client=getattr(primary, "client", None),
            namespace=settings.pinecone_scene_namespace,
        )
    return _scene_vector_store


def reset_vector_store() -> None:
    """Drop the cached stores. Used by tests and on config change."""
    global _vector_store, _scene_vector_store
    _vector_store = None
    _scene_vector_store = None

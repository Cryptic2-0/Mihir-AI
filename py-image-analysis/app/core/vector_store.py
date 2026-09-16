"""Vector database abstraction over `image_vectors` in `uzi_image_analysis`.

There is one backend. There were two: Pinecone alongside this table, chosen by
`VECTOR_BACKEND`, with a `DualVectorStore` that wrote both so the corpus would
survive the index being deleted or the free tier lapsing. Pinecone is gone --
the index was created at 3072 dimensions against the 1536 this service embeds,
so every write raised, and the free tier's monthly read allowance was spent, so
every read answered 429.

What is left is the interface and the one implementation behind it, in
app/core/vector_store_pg.py. The interface stays abstract because the successor
here is pgvector on the same table -- an `ALTER TABLE` and a different `search`,
not a different service.
"""
import abc
import threading
from typing import Any, Dict, List, Optional, Tuple

from app.config import get_settings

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


def _build(namespace: Optional[str] = None) -> VectorStore:
    """One namespace's store.

    `namespace` is None for the image corpus, which is every caller there is. It
    stays a parameter because the store is a per-namespace object and flattening
    that into the one live value would be a rewrite of it for no gain.
    """
    from app.core.vector_store_pg import PgVectorStore

    return PgVectorStore(namespace=namespace, settings=get_settings())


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

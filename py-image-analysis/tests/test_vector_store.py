"""Tests for the Pinecone-specific parts of the vector store."""
from types import SimpleNamespace

from app.core.vector_store import PineconeVectorStore


def store_with_stats(namespace, namespaces, total):
    """A store whose index reports the given stats, with no network involved."""
    store = PineconeVectorStore.__new__(PineconeVectorStore)
    store.namespace = namespace
    store.index = SimpleNamespace(
        describe_index_stats=lambda: SimpleNamespace(
            namespaces={
                key: SimpleNamespace(vector_count=count) for key, count in namespaces.items()
            },
            total_vector_count=total,
        )
    )
    return store


# Shape of a real response: 9 images in the unnamed namespace, 1 scene vector.
LIVE = {"__default__": 9, "scene": 1}


def test_count_excludes_other_namespaces():
    """Regression: total_vector_count spans every namespace, so with scene
    vectors present the image count read 10 for 9 images."""
    assert store_with_stats("", LIVE, total=10).count() == 9


def test_count_reads_the_named_namespace():
    assert store_with_stats("scene", LIVE, total=10).count() == 1


def test_count_of_a_namespace_that_does_not_exist_yet_is_zero():
    assert store_with_stats("scene", {"__default__": 9}, total=9).count() == 0


def test_count_falls_back_to_the_total_when_no_map_is_returned():
    assert store_with_stats("", {}, total=7).count() == 7

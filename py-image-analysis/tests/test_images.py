"""Tests for the image management routes: file serving, detail, delete, stats."""
from app.config import get_settings

from tests.conftest import ingest, make_image


def test_health_check(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_stats_reports_index_details(client):
    body = client.get("/api/v1/stats").json()
    assert body["total_embeddings"] == 0
    # The configured width, not a literal: stats reports what the index was
    # built for, and that number is allowed to change.
    assert body["dimension"] == get_settings().embedding_dimension
    assert body["index"]

    ingest(client, make_image(32, 32), image_id="a")
    ingest(client, make_image(48, 48), image_id="b")
    assert client.get("/api/v1/stats").json()["total_embeddings"] == 2



def test_image_detail(client):
    ingest(client, make_image(), image_id="img-1", metadata={"source": "unit"})

    body = client.get("/api/v1/images/img-1").json()
    assert body["image_id"] == "img-1"
    # Null: this one was uploaded, so it has no source link and there is no copy
    # of the bytes on this server to point at either.
    assert body["url"] is None
    assert body["metadata"]["source"] == "unit"


def test_image_detail_unknown_id(client):
    assert client.get("/api/v1/images/nope").status_code == 404


def test_delete_removes_vector_and_file(client, fake_store):
    ingest(client, make_image(), image_id="img-1")

    response = client.delete("/api/v1/images/img-1")
    assert response.status_code == 200
    assert response.json() == {"image_id": "img-1", "deleted": True}

    assert not fake_store.exists("img-1")
    assert client.get("/api/v1/images/img-1").status_code == 404


def test_delete_unknown_id_returns_404(client):
    assert client.delete("/api/v1/images/nope").status_code == 404


def test_delete_is_not_silently_idempotent(client):
    ingest(client, make_image(), image_id="img-1")
    assert client.delete("/api/v1/images/img-1").status_code == 200
    assert client.delete("/api/v1/images/img-1").status_code == 404

"""Tests for the image management routes: file serving, detail, delete, stats."""
from tests.conftest import ingest, make_image


def test_health_check(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_stats_reports_index_details(client):
    body = client.get("/api/v1/stats").json()
    assert body["total_embeddings"] == 0
    assert body["dimension"] == 3072
    assert body["index"]

    ingest(client, make_image(32, 32), image_id="a")
    ingest(client, make_image(48, 48), image_id="b")
    assert client.get("/api/v1/stats").json()["total_embeddings"] == 2


def test_serve_file_returns_the_original_bytes(client):
    data = make_image()
    ingest(client, data, image_id="img-1")

    response = client.get("/api/v1/images/img-1/file")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == data


def test_serve_file_unknown_id(client):
    assert client.get("/api/v1/images/nope/file").status_code == 404


def test_serve_file_rejects_traversal(client, tmp_path):
    """A traversal id must 404, never read a file outside the store."""
    for attempt in ["..%2F..%2Fetc%2Fpasswd", "..", "%2e%2e%2fsecret"]:
        response = client.get(f"/api/v1/images/{attempt}/file")
        assert response.status_code in (404, 400), attempt


def test_image_detail(client):
    ingest(client, make_image(), image_id="img-1", metadata={"source": "unit"})

    body = client.get("/api/v1/images/img-1").json()
    assert body["image_id"] == "img-1"
    assert body["url"].endswith("/api/v1/images/img-1/file")
    assert body["metadata"]["source"] == "unit"


def test_image_detail_unknown_id(client):
    assert client.get("/api/v1/images/nope").status_code == 404


def test_delete_removes_vector_and_file(client, fake_store, image_store):
    ingest(client, make_image(), image_id="img-1")

    response = client.delete("/api/v1/images/img-1")
    assert response.status_code == 200
    assert response.json() == {"image_id": "img-1", "deleted": True}

    assert not fake_store.exists("img-1")
    assert not image_store.exists("img-1")
    assert client.get("/api/v1/images/img-1/file").status_code == 404


def test_delete_unknown_id_returns_404(client):
    assert client.delete("/api/v1/images/nope").status_code == 404


def test_delete_is_not_silently_idempotent(client):
    ingest(client, make_image(), image_id="img-1")
    assert client.delete("/api/v1/images/img-1").status_code == 200
    assert client.delete("/api/v1/images/img-1").status_code == 404

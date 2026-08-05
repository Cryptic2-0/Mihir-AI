"""Tests for API 1 -- image ingestion."""
import json

from tests.conftest import EMBED_DIM, ingest, make_image


def test_ingest_missing_file(client):
    assert client.post("/api/v1/images", data={}).status_code == 422


def test_ingest_invalid_file_type(client):
    response = client.post(
        "/api/v1/images",
        files={"file": ("test.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 400
    assert "Invalid file type" in response.json()["detail"]


def test_ingest_empty_file(client):
    response = client.post("/api/v1/images", files={"file": ("e.png", b"", "image/png")})
    assert response.status_code == 400
    assert response.json()["detail"] == "Empty file"


def test_ingest_undecodable_image(client):
    response = client.post(
        "/api/v1/images",
        files={"file": ("fake.png", b"definitely not a png", "image/png")},
    )
    assert response.status_code == 400
    assert "not a readable image" in response.json()["detail"]


def test_ingest_success_returns_url(client, fake_store, image_store):
    result = ingest(client, make_image(), image_id="img-1", metadata={"source": "unit"})

    assert result["status"] == "success"
    assert result["image_id"] == "img-1"
    assert result["dimensions"] == EMBED_DIM
    assert result["url"].endswith("/api/v1/images/img-1/file")

    assert fake_store.exists("img-1")
    assert image_store.exists("img-1")
    metadata = fake_store.get("img-1")
    assert metadata["source"] == "unit"
    assert metadata["mime_type"] == "image/png"
    assert metadata["filename"] == "img-1.png"


def test_ingest_without_id_derives_content_hash(client):
    image = make_image()
    first = ingest(client, image)
    second = ingest(client, image)

    assert first["image_id"].startswith("img-")
    # Same bytes -> same id, so re-uploading deduplicates rather than piling up.
    assert first["image_id"] == second["image_id"]


def test_ingest_different_images_get_different_ids(client, fake_store):
    a = ingest(client, make_image(colour=(255, 0, 0)))
    b = ingest(client, make_image(colour=(0, 255, 0)))
    assert a["image_id"] != b["image_id"]
    assert fake_store.count() == 2


def test_ingest_rejects_unsafe_image_id(client):
    """Ids become filenames, so traversal sequences must be refused."""
    for bad in ["../etc/passwd", "a/b", "a\\b", "..", "with space", "a.b", "-x"]:
        response = client.post(
            "/api/v1/images",
            data={"image_id": bad},
            files={"file": ("a.png", make_image(), "image/png")},
        )
        assert response.status_code in (400, 422), f"{bad!r} was not rejected"


def test_blank_image_id_falls_back_to_content_hash(client):
    """Forms submit omitted text fields as "", which must mean "generate one"."""
    response = client.post(
        "/api/v1/images",
        data={"image_id": "   "},
        files={"file": ("a.png", make_image(), "image/png")},
    )
    assert response.status_code == 200
    assert response.json()["results"][0]["image_id"].startswith("img-")


def test_ingest_rejects_oversized_resolution(client):
    response = client.post(
        "/api/v1/images",
        files={"file": ("big.png", make_image(3001, 10), "image/png")},
    )
    assert response.status_code == 400
    assert "3001x10 exceeds the maximum of 3000x3000" in response.json()["detail"]


def test_ingest_nested_metadata_is_json_encoded(client, fake_store):
    ingest(client, make_image(), image_id="img-1", metadata={"tags": ["a", "b"], "n": 3, "skip": None})
    metadata = fake_store.get("img-1")
    assert metadata["tags"] == '["a","b"]'
    assert metadata["n"] == 3
    assert "skip" not in metadata


def test_ingest_invalid_metadata_json(client):
    response = client.post(
        "/api/v1/images",
        data={"metadata": "{not json"},
        files={"file": ("a.png", make_image(), "image/png")},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid JSON in metadata"


def test_ingest_upstream_failure_reported_per_item(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = client.post("/api/v1/images", files={"file": ("a.png", make_image(), "image/png")})
    assert response.status_code == 200
    body = response.json()
    assert body["total_failed"] == 1
    assert body["results"][0]["status"] == "error"
    assert body["results"][0]["url"] is None


def test_failed_ingest_does_not_leave_a_vector(client, fake_gemini, gemini_error, fake_store):
    fake_gemini.fail_with = gemini_error
    client.post("/api/v1/images", files={"file": ("a.png", make_image(), "image/png")})
    assert fake_store.count() == 0


# --- batch ------------------------------------------------------------------


def test_batch_mixed_results_keep_input_order(client, fake_store):
    response = client.post(
        "/api/v1/images/batch",
        data={"image_ids": "b-1,b-2,b-3,b-4"},
        files=[
            ("files", ("a.png", make_image(32, 32), "image/png")),
            ("files", ("bad.txt", b"nope", "text/plain")),
            ("files", ("c.png", make_image(48, 48), "image/png")),
            ("files", ("big.png", make_image(3001, 10), "image/png")),
        ],
    )
    assert response.status_code == 200
    body = response.json()
    assert [r["image_id"] for r in body["results"]] == ["b-1", "b-2", "b-3", "b-4"]
    assert [r["status"] for r in body["results"]] == ["success", "error", "success", "error"]
    assert body["total_processed"] == 2
    assert fake_store.count() == 2


def test_batch_without_ids_uses_content_hashes(client, fake_store):
    response = client.post(
        "/api/v1/images/batch",
        files=[
            ("files", ("a.png", make_image(32, 32), "image/png")),
            ("files", ("b.png", make_image(48, 48), "image/png")),
        ],
    )
    assert response.status_code == 200
    assert response.json()["total_processed"] == 2
    assert fake_store.count() == 2


def test_batch_id_count_mismatch(client):
    response = client.post(
        "/api/v1/images/batch",
        data={"image_ids": "only-one"},
        files=[
            ("files", ("a.png", make_image(), "image/png")),
            ("files", ("b.png", make_image(16, 16), "image/png")),
        ],
    )
    assert response.status_code == 400
    assert "must match files" in response.json()["detail"]


def test_batch_results_carry_urls(client):
    response = client.post(
        "/api/v1/images/batch",
        data={"image_ids": "b-1"},
        files=[("files", ("a.png", make_image(), "image/png"))],
    )
    assert response.json()["results"][0]["url"].endswith("/api/v1/images/b-1/file")

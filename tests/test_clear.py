"""Tests for DELETE /api/v1/images -- wiping the database.

The operation is unrecoverable, so most of what is worth testing here is what
it *refuses* to do.
"""
from tests.conftest import ingest, make_image

RED = (220, 40, 40)
GREEN = (40, 200, 90)

URL = "/api/v1/images"


def seed(client, count=2):
    colours = [RED, GREEN, (40, 90, 220), (200, 180, 40)]
    for index in range(count):
        ingest(client, make_image(colour=colours[index % len(colours)]), image_id=f"seed-{index}")


# --- the guard ---------------------------------------------------------------


def test_clear_requires_the_confirm_parameter(client, fake_store):
    seed(client)
    response = client.delete(URL)
    assert response.status_code == 422  # missing required query parameter
    assert fake_store.count() == 2


def test_clear_rejects_a_wrong_confirm_value(client, fake_store):
    seed(client)
    response = client.delete(f"{URL}?confirm=yes")
    assert response.status_code == 400
    assert "confirm=DELETE" in response.json()["detail"]
    assert fake_store.count() == 2


def test_clear_is_case_sensitive(client, fake_store):
    seed(client)
    assert client.delete(f"{URL}?confirm=delete").status_code == 400
    assert fake_store.count() == 2


# --- the wipe ----------------------------------------------------------------


def test_clear_empties_the_index(client, fake_store):
    seed(client, 3)
    response = client.delete(f"{URL}?confirm=DELETE")
    assert response.status_code == 200

    body = response.json()
    assert body["deleted_embeddings"] == 3
    assert fake_store.count() == 0
    assert client.get("/api/v1/stats").json()["total_embeddings"] == 0


def test_clear_keeps_the_image_files_by_default(client, image_store):
    """Vectors are derived data; the files may be the only copy in existence."""
    seed(client, 2)
    response = client.delete(f"{URL}?confirm=DELETE")

    assert response.json()["deleted_files"] == 0
    assert image_store.exists("seed-0")
    assert image_store.exists("seed-1")


def test_clear_with_delete_files_removes_them_too(client, image_store):
    seed(client, 2)
    response = client.delete(f"{URL}?confirm=DELETE&delete_files=true")

    assert response.json()["deleted_files"] == 2
    assert not image_store.exists("seed-0")
    assert not image_store.exists("seed-1")


def test_clear_on_an_empty_database_is_not_an_error(client):
    body = client.delete(f"{URL}?confirm=DELETE").json()
    assert body["deleted_embeddings"] == 0
    assert body["deleted_files"] == 0


def test_clear_reports_the_index_it_emptied(client):
    body = client.delete(f"{URL}?confirm=DELETE").json()
    assert isinstance(body["index"], str) and body["index"]


def test_match_after_clear_finds_nothing(client):
    seed(client, 2)
    client.delete(f"{URL}?confirm=DELETE")

    body = client.post(
        "/api/v1/match", files={"file": ("q.png", make_image(colour=RED), "image/png")}
    ).json()
    assert body["match"] is None


def test_clear_does_not_shadow_the_single_delete_route(client, fake_store):
    """DELETE /images and DELETE /images/{id} must stay distinct routes."""
    seed(client, 2)
    response = client.delete("/api/v1/images/seed-0")
    assert response.status_code == 200
    assert response.json() == {"image_id": "seed-0", "deleted": True}
    assert fake_store.count() == 1


# --- the file store's own clear ----------------------------------------------


def test_image_store_clear_leaves_foreign_files_alone(image_store):
    """The storage directory is a real folder someone may keep other things in."""
    image_store.save("keep-me", make_image(), "image/png")
    (image_store.root / "notes.txt").write_text("not ours to delete")
    (image_store.root / "archive").mkdir()

    assert image_store.clear() == 1
    assert not image_store.exists("keep-me")
    assert (image_store.root / "notes.txt").exists()
    assert (image_store.root / "archive").is_dir()

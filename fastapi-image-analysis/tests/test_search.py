"""Tests for the multi-result search endpoint.

There is one, `/search/image`. `/search/text` and `/search/scene` both embedded a
typed query, and an image is now the only thing that goes to `embedContent`, so
both are gone -- see `test_the_text_search_routes_are_gone` in test_scene.py for
the 404, and everything below for the route that is left.
"""
import json

from tests.conftest import ingest, make_image

RED = (220, 40, 40)
GREEN = (40, 200, 90)


def search(client, image=None, **data):
    """POST /search/image. The query is an image, so there is always a file."""
    return client.post(
        "/api/v1/search/image",
        data=data,
        files={"file": ("q.png", image if image is not None else make_image(), "image/png")},
    )


def test_search_missing_file(client):
    assert client.post("/api/v1/search/image", data={}).status_code == 422


def test_search_by_image_finds_the_same_image(client, fake_gemini):
    image = make_image(colour=RED)
    ingest(client, image, image_id="img-1")
    ingest(client, make_image(colour=GREEN), image_id="img-2")

    response = search(client, image, top_k=5)
    assert response.status_code == 200
    body = response.json()
    assert body["total_results"] == 2
    assert body["results"][0]["image_id"] == "img-1"
    assert body["results"][0]["score"] == 1.0
    assert fake_gemini.image_calls[-1][2] == "RETRIEVAL_QUERY"


def test_search_results_carry_the_link_they_were_ingested_from(client):
    """Or null, when there is none -- which is the case for an upload.

    A hit's `url` is its `source_url`, read off the vector's own metadata. This
    service keeps no bytes, so there is no file route to fall back on and a
    picture posted as a file has nowhere to be fetched from.
    """
    image = make_image()
    ingest(client, image, image_id="img-1")
    hit = search(client, image).json()["results"][0]
    assert hit["image_id"] == "img-1"
    assert hit["url"] is None


def test_search_respects_top_k(client):
    for i in range(5):
        ingest(client, make_image(16 + i, 16 + i), image_id=f"img-{i}")

    assert search(client, make_image(16, 16), top_k=2).json()["total_results"] == 2


def test_search_top_k_out_of_range(client):
    assert search(client, top_k=999).status_code == 422


def test_search_metadata_filter(client):
    ingest(client, make_image(32, 32), image_id="img-1", metadata={"source": "a"})
    ingest(client, make_image(64, 64), image_id="img-2", metadata={"source": "b"})

    response = search(client, filter_metadata=json.dumps({"source": "b"}))
    assert [r["image_id"] for r in response.json()["results"]] == ["img-2"]


def test_search_invalid_json_filter(client):
    response = search(client, filter_metadata="{not json")
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid JSON filter"


def test_search_rejects_a_file_that_is_not_an_image(client):
    response = client.post(
        "/api/v1/search/image",
        files={"file": ("notes.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 400
    assert "Invalid file type" in response.json()["detail"]


def test_search_upstream_failure_returns_502(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = search(client)
    assert response.status_code == 502
    assert "Gemini API returned 503" in response.json()["detail"]


def test_search_502_does_not_leak_credentials(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = search(client)
    assert "key=" not in response.text
    assert "googleapis.com" not in response.text


def test_search_empty_store_returns_no_results(client):
    response = search(client)
    assert response.status_code == 200
    assert response.json()["total_results"] == 0

"""Tests for the multi-result search endpoints."""
import json

from tests.conftest import ingest, make_image

RED = (220, 40, 40)
GREEN = (40, 200, 90)


def test_search_missing_file(client):
    assert client.post("/api/v1/search/image", data={}).status_code == 422


def test_search_text_missing_query(client):
    assert client.post("/api/v1/search/text", data={}).status_code == 422


def test_search_by_image_finds_the_same_image(client, fake_gemini):
    image = make_image(colour=RED)
    ingest(client, image, image_id="img-1")
    ingest(client, make_image(colour=GREEN), image_id="img-2")

    response = client.post(
        "/api/v1/search/image",
        data={"top_k": 5},
        files={"file": ("q.png", image, "image/png")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total_results"] == 2
    assert body["results"][0]["image_id"] == "img-1"
    assert body["results"][0]["score"] == 1.0
    assert fake_gemini.image_calls[-1][2] == "RETRIEVAL_QUERY"


def test_search_results_carry_urls(client):
    ingest(client, make_image(), image_id="img-1")
    response = client.post("/api/v1/search/text", data={"query": "anything"})
    assert response.json()["results"][0]["url"].endswith("/api/v1/images/img-1/file")


def test_search_respects_top_k(client):
    for i in range(5):
        ingest(client, make_image(16 + i, 16 + i), image_id=f"img-{i}")

    response = client.post(
        "/api/v1/search/image",
        data={"top_k": 2},
        files={"file": ("q.png", make_image(16, 16), "image/png")},
    )
    assert response.json()["total_results"] == 2


def test_search_top_k_out_of_range(client):
    assert client.post("/api/v1/search/text", data={"query": "hi", "top_k": 999}).status_code == 422


def test_search_by_text_returns_results(client, fake_gemini):
    ingest(client, make_image(), image_id="img-1")
    response = client.post("/api/v1/search/text", data={"query": "a blue square", "top_k": 3})
    assert response.status_code == 200
    assert response.json()["total_results"] == 1
    assert fake_gemini.text_calls[-1] == ("a blue square", "RETRIEVAL_QUERY")


def test_search_metadata_filter(client):
    ingest(client, make_image(32, 32), image_id="img-1", metadata={"source": "a"})
    ingest(client, make_image(64, 64), image_id="img-2", metadata={"source": "b"})

    response = client.post(
        "/api/v1/search/text",
        data={"query": "anything", "filter_metadata": json.dumps({"source": "b"})},
    )
    assert [r["image_id"] for r in response.json()["results"]] == ["img-2"]


def test_search_invalid_json_filter(client):
    response = client.post("/api/v1/search/text", data={"query": "hi", "filter_metadata": "{not json"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid JSON filter"


def test_search_upstream_failure_returns_502(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = client.post("/api/v1/search/text", data={"query": "hi"})
    assert response.status_code == 502
    assert "Gemini API returned 503" in response.json()["detail"]


def test_search_502_does_not_leak_credentials(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = client.post("/api/v1/search/text", data={"query": "hi"})
    assert "key=" not in response.text
    assert "googleapis.com" not in response.text


def test_search_empty_store_returns_no_results(client):
    response = client.post("/api/v1/search/text", data={"query": "hi"})
    assert response.status_code == 200
    assert response.json()["total_results"] == 0

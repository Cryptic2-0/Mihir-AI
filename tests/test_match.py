"""Tests for API 2 -- returning the most similar image plus both links."""
import json

import pytest

from tests.conftest import ingest, make_image

RED = (220, 40, 40)
GREEN = (40, 200, 90)
BLUE = (40, 90, 220)


def match(client, image_bytes, **form):
    response = client.post(
        "/api/v1/match",
        data=form,
        files={"file": ("query.png", image_bytes, "image/png")},
    )
    return response


def test_match_names_the_hit_and_offers_no_link_it_cannot_serve(client):
    """The core contract, minus the links this service can no longer honour.

    Nothing keeps the bytes. Both of these images were uploaded, so neither has a
    source URL either -- and a link that would 404 is worse than no link, so both
    are null. A candidate ingested BY URL does carry one: that is the case
    `test_a_match_links_to_the_source_image_not_to_this_server` covers.
    """
    stored = make_image(colour=RED)
    ingest(client, stored, image_id="red-1")

    response = match(client, stored)
    assert response.status_code == 200
    body = response.json()

    assert body["uploaded_image"]["indexed"] is False
    assert body["match"]["image_id"] == "red-1"
    assert body["match"]["url"] is None
    assert body["match"]["score"] == 1.0


def test_match_picks_the_closest_of_several(client):
    ingest(client, make_image(colour=RED), image_id="red-1")
    ingest(client, make_image(colour=GREEN), image_id="green-1")
    ingest(client, make_image(colour=BLUE), image_id="blue-1")

    body = match(client, make_image(colour=GREEN)).json()
    assert body["match"]["image_id"] == "green-1"
    assert body["match"]["score"] == pytest.approx(1.0)



def test_match_on_empty_database_returns_null_match(client):
    body = match(client, make_image()).json()
    assert body["match"] is None
    assert body["alternatives"] == []
    # The upload is still stored and still gets a link.
    assert body["uploaded_image"]["image_id"]


def test_match_alternatives(client):
    ingest(client, make_image(colour=RED), image_id="red-1")
    ingest(client, make_image(colour=GREEN), image_id="green-1")
    ingest(client, make_image(colour=BLUE), image_id="blue-1")

    body = match(client, make_image(colour=RED), alternatives=2).json()
    assert body["match"]["image_id"] == "red-1"
    assert len(body["alternatives"]) == 2
    scores = [body["match"]["score"]] + [a["score"] for a in body["alternatives"]]
    assert scores == sorted(scores, reverse=True)


def test_alternatives_defaults_to_none(client):
    ingest(client, make_image(colour=RED), image_id="red-1")
    ingest(client, make_image(colour=GREEN), image_id="green-1")
    body = match(client, make_image(colour=RED)).json()
    assert body["alternatives"] == []


# --- index_query: the caller's call -----------------------------------------


def test_a_match_keeps_nothing_by_default(client, fake_store):
    """A match is a read. The upload is embedded, compared and dropped.

    There is no `stored` any more, in either sense: the bytes are never written,
    and the vector is only written when `index_query` asks for it.
    """
    body = match(client, make_image(colour=RED)).json()
    assert body["uploaded_image"]["indexed"] is False
    assert fake_store.count() == 0


def test_index_query_adds_to_the_corpus(client, fake_store):
    body = match(client, make_image(colour=RED), index_query=True).json()
    assert body["uploaded_image"]["indexed"] is True
    assert fake_store.count() == 1
    assert fake_store.exists(body["uploaded_image"]["image_id"])


def test_indexed_query_does_not_match_itself(client):
    """The row this request just wrote is still excluded from its own results."""
    ingest(client, make_image(colour=RED), image_id="red-1")

    body = match(client, make_image(colour=RED), index_query=True).json()
    assert body["uploaded_image"]["indexed"] is True
    assert body["match"]["image_id"] == "red-1"
    assert body["match"]["image_id"] != body["uploaded_image"]["image_id"]


def test_exclusion_does_not_shrink_the_result_count(client):
    """Over-fetching means excluding self still leaves the requested alternatives."""
    for name, colour in [("red-1", RED), ("green-1", GREEN), ("blue-1", BLUE)]:
        ingest(client, make_image(colour=colour), image_id=name)

    body = match(client, make_image(colour=RED), index_query=True, alternatives=2).json()
    returned = [body["match"]["image_id"]] + [a["image_id"] for a in body["alternatives"]]
    assert len(returned) == 3
    assert body["uploaded_image"]["image_id"] not in returned


# --- duplicates: a copy already on file is a result, not noise ---------------


def test_an_identical_copy_stored_under_another_id_is_returned(client):
    """A perfect hit is the answer a check is asking for."""
    stored = make_image(colour=RED)
    ingest(client, stored, image_id="red-1")
    ingest(client, make_image(colour=GREEN), image_id="green-1")

    body = match(client, stored).json()
    assert body["match"]["image_id"] == "red-1"
    assert body["match"]["score"] == pytest.approx(1.0)


def test_every_duplicate_comes_back_not_just_one(client):
    """The same photo filed under three names is three rows, all reachable."""
    stored = make_image(colour=RED)
    for name in ("copy-a", "copy-b", "copy-c"):
        ingest(client, stored, image_id=name)
    ingest(client, make_image(colour=GREEN), image_id="green-1")

    body = match(client, stored, alternatives=5).json()
    returned = [body["match"]["image_id"]] + [a["image_id"] for a in body["alternatives"]]
    assert set(returned) == {"copy-a", "copy-b", "copy-c", "green-1"}
    assert returned[-1] == "green-1"  # the only one that is not a perfect copy


def test_a_copy_is_still_a_match_when_it_is_all_there_is(client):
    stored = make_image(colour=RED)
    ingest(client, stored, image_id="red-1")

    body = match(client, stored).json()
    assert body["match"]["image_id"] == "red-1"
    assert body["match"]["score"] == pytest.approx(1.0)
    assert body["uploaded_image"]["image_id"]


def test_the_upload_then_match_sequence_finds_the_upload(client):
    """POST /images, then /match with the same file: the stored copy is the hit."""
    stored = make_image(colour=RED)
    ingest(client, stored)  # id defaults to the content hash
    ingest(client, make_image(colour=GREEN), image_id="green-1")

    body = match(client, stored).json()
    assert body["match"]["score"] == pytest.approx(1.0)
    assert body["match"]["image_id"] != "green-1"


# --- validation and failure modes -------------------------------------------


def test_match_rejects_non_image(client):
    response = client.post(
        "/api/v1/match",
        files={"file": ("a.txt", b"nope", "text/plain")},
    )
    assert response.status_code == 400


def test_match_rejects_oversized_resolution(client):
    response = match(client, make_image(3001, 10))
    assert response.status_code == 400
    assert "exceeds the maximum" in response.json()["detail"]


def test_match_invalid_filter_json(client):
    response = match(client, make_image(), filter_metadata="{not json")
    assert response.status_code == 400


def test_match_metadata_filter(client):
    ingest(client, make_image(colour=RED), image_id="red-1", metadata={"kind": "a"})
    ingest(client, make_image(colour=GREEN), image_id="green-1", metadata={"kind": "b"})

    body = match(client, make_image(colour=RED), filter_metadata=json.dumps({"kind": "b"})).json()
    assert body["match"]["image_id"] == "green-1"


def test_match_upstream_failure_returns_502(client, fake_gemini, gemini_error):
    fake_gemini.fail_with = gemini_error
    response = match(client, make_image())
    assert response.status_code == 502


def test_match_alternatives_out_of_range(client):
    assert match(client, make_image(), alternatives=999).status_code == 422

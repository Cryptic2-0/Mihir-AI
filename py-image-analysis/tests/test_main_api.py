"""The two main APIs: /api/v1/main/ingest and /api/v1/main/match.

Both take URLs and nothing else. No network anywhere in here: `fetch_image` is
replaced, so what is being tested is that a link is accepted, routed, recorded
and reported -- not that httpx works.
"""
import pytest

from tests.conftest import make_image

INGEST = "/api/v1/main/ingest"
MATCH = "/api/v1/main/match"
URLS = "/api/v1/main/urls"
MATCHES = "/api/v1/main/matches"

SAMPLE_URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png"
OTHER_URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9502.png"
DEAD_URL = "https://example.invalid/missing.png"


@pytest.fixture
def fake_fetch(monkeypatch):
    """Serve canned bytes for a URL, and record what was asked for."""
    served = {}
    requested = []

    async def fetch(url):
        requested.append(url)
        if url not in served:
            from app.core.image_fetch import ImageFetchError

            raise ImageFetchError(f"Could not download the image: {url} is not reachable")
        return served[url], "image/png"

    monkeypatch.setattr("app.api.v1.main_api.fetch_image", fetch)
    fetch.served = served
    fetch.requested = requested
    return fetch


# --- API 1: ingest -----------------------------------------------------------


def test_ingest_a_single_url(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(10, 20, 30))
    response = client.post(INGEST, data={"urls": SAMPLE_URL})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_processed"] == 1
    assert body["total_failed"] == 0

    result = body["results"][0]
    assert result["status"] == "success"
    assert result["source_url"] == SAMPLE_URL
    # No local copy is kept, so the link is the one the image came from.
    assert result["url"] == SAMPLE_URL
    # Both halves ran: the image was embedded and the scene was read. Only the
    # image is embedded -- the answers are metadata and a row, not a vector.
    assert result["scene"]["status"] == "success"
    assert result["scene"]["scene_text"]
    assert fake_fetch.requested == [SAMPLE_URL]

    # The link it came from is kept on the vector too.
    detail = client.get(f"/api/v1/images/{result['image_id']}")
    assert detail.json()["metadata"]["source_url"] == SAMPLE_URL


def test_ingest_a_batch_of_urls(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(1, 2, 3))
    fake_fetch.served[OTHER_URL] = make_image(colour=(200, 10, 10))
    response = client.post(INGEST, data={"urls": f"{SAMPLE_URL}, {OTHER_URL}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_processed"] == 2
    assert len({r["image_id"] for r in body["results"]}) == 2


def test_ingest_accepts_a_json_array_of_urls(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(4, 5, 6))
    fake_fetch.served[OTHER_URL] = make_image(colour=(7, 8, 9))
    response = client.post(INGEST, data={"urls": f'["{SAMPLE_URL}", "{OTHER_URL}"]'})
    assert response.status_code == 200, response.text
    assert response.json()["total_processed"] == 2


def test_ingest_no_longer_accepts_an_upload(client):
    """The whole point of the change: bytes are not an input to the main API.

    An unexpected multipart part is ignored rather than rejected, so the request
    fails on having supplied no URL -- which is the accurate complaint.
    """
    response = client.post(INGEST, files={"files": ("a.png", make_image(), "image/png")})
    assert response.status_code == 400
    assert "at least one image URL" in response.json()["detail"]


def test_match_no_longer_accepts_an_upload(client):
    response = client.post(MATCH, files={"file": ("query.png", make_image(), "image/png")})
    assert response.status_code == 400
    assert "as a `url`" in response.json()["detail"]


def test_the_main_api_advertises_no_upload_field_at_all(client):
    """Nothing in either body renders as a file picker.

    `format: binary` is the spelling Swagger UI draws a file box for; if it
    appears here, something reintroduced an upload.
    """
    spec = client.get("/openapi.json").json()
    for name in ("Body_ingest_api_v1_main_ingest_post", "Body_match_api_v1_main_match_post"):
        schema = spec["components"]["schemas"][name]
        assert "binary" not in str(schema), f"{name} still advertises an upload"

    ingest_fields = spec["components"]["schemas"][
        "Body_ingest_api_v1_main_ingest_post"
    ]["properties"]
    # Every field the ingest body may carry, listed exhaustively so that adding
    # one is a deliberate edit here rather than a silent widening of the surface.
    #
    # `defer` is the deliberate edit. It picks the two-phase path: on, the route
    # answers as soon as the intake gate has ruled and leaves the embed and the
    # probe to the drainer, so the caller waits for one small model call instead
    # of three. None follows INGEST_DEFER. It is a plain boolean and, like the
    # rest of this body, renders as no kind of file picker.
    assert set(ingest_fields) == {"urls", "image_ids", "metadata", "scene", "defer"}
    assert "file" not in spec["components"]["schemas"][
        "Body_match_api_v1_main_match_post"
    ]["properties"]


@pytest.mark.parametrize(
    "body_schema",
    ["Body_ingest_api_v1_main_ingest_post", "Body_match_api_v1_main_match_post"],
)
def test_every_form_field_declares_a_default(client, body_schema):
    """Otherwise Swagger UI invents one and submits it.

    A box with no `default` in the spec is filled by Swagger with a value made
    up from the type -- `"string"`, `0`, `true` -- and sent, because the box is
    not empty. That is how a url-only ingest ended up reporting two images when
    one was submitted. Declaring a default is what makes the box render empty.
    """
    properties = client.get("/openapi.json").json()["components"]["schemas"][body_schema]["properties"]
    missing = [name for name, node in properties.items() if "default" not in node]
    assert missing == [], f"{body_schema}: no default declared for {missing}"


def test_the_match_threshold_is_documented_as_the_configured_one(client):
    """Not as 0, which is what Swagger invents for a bare optional number.

    Sending 0 would put every candidate at or above the bar, so every search
    would report a primary match -- the exact assertion this endpoint exists to
    withhold.
    """
    threshold = client.get("/openapi.json").json()["components"]["schemas"][
        "Body_match_api_v1_main_match_post"
    ]["properties"]["threshold"]
    assert threshold["default"] == 0.90


def test_ingest_with_the_blank_optional_fields_swagger_sends(client, fake_fetch):
    """Swagger UI posts every text box, blank ones included."""
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(30, 30, 140))
    response = client.post(
        INGEST, data={"urls": SAMPLE_URL, "image_ids": "", "metadata": "{}"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_processed"] == 1
    assert body["total_failed"] == 0


def test_ingest_reports_a_dead_link_per_item_not_as_a_failed_request(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image()
    response = client.post(INGEST, data={"urls": f"{SAMPLE_URL}, {DEAD_URL}"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_processed"] == 1
    assert body["total_failed"] == 1
    assert body["results"][1]["status"] == "error"
    assert body["results"][1]["source_url"] == DEAD_URL
    assert "not reachable" in body["results"][1]["message"]


def test_ingest_keeps_result_order(client, fake_fetch):
    """In the order the URLs were given."""
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(5, 5, 5))
    fake_fetch.served[OTHER_URL] = make_image(colour=(6, 6, 6))
    response = client.post(
        INGEST,
        data={"urls": f"{SAMPLE_URL} {OTHER_URL}", "image_ids": "first-url,second-url"},
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [r["image_id"] for r in results] == ["first-url", "second-url"]
    assert [r["source_url"] for r in results] == [SAMPLE_URL, OTHER_URL]


def test_ingest_applies_metadata_to_every_image(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(11, 80, 80))
    fake_fetch.served[OTHER_URL] = make_image(colour=(12, 80, 80))
    response = client.post(
        INGEST,
        data={"urls": f"{SAMPLE_URL},{OTHER_URL}", "metadata": '{"dealer_id": "D-9"}'},
    )
    assert response.status_code == 200, response.text
    for result in response.json()["results"]:
        detail = client.get(f"/api/v1/images/{result['image_id']}")
        assert detail.json()["metadata"]["dealer_id"] == "D-9"


def test_ingest_without_a_url_is_rejected(client):
    response = client.post(INGEST, data={})
    assert response.status_code == 400
    assert "at least one image URL" in response.json()["detail"]


def test_ingest_rejects_mismatched_id_count(client, fake_fetch):
    response = client.post(INGEST, data={"urls": SAMPLE_URL, "image_ids": "one,two"})
    assert response.status_code == 400
    assert "must match the number of URLs" in response.json()["detail"]


def test_ingest_rejects_a_batch_over_the_limit(client):
    urls = ",".join(f"https://example.com/image/{n}.png" for n in range(26))  # cap is 25
    response = client.post(INGEST, data={"urls": urls})
    assert response.status_code == 400
    assert "exceeds the maximum batch" in response.json()["detail"]


def test_ingest_writes_no_image_file(client, fake_fetch, tmp_path):
    """The URL is the copy. Nothing lands on our disk.

    This is what keeps the disk flat across 59,000 selfies: the bytes are
    fetched, embedded and dropped, and the link is what is kept. There is no
    setting that turns this off any more, which is the point of the test -- it
    used to pass while a switch one line away made it false.
    """
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(41, 41, 41))
    ingested = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]

    assert ingested["status"] == "success"
    # The response points at the source, not at a route on this server.
    assert ingested["url"] == SAMPLE_URL
    detail = client.get(f"/api/v1/images/{ingested['image_id']}").json()
    # No filename claiming a copy exists, and the link is the one it came from.
    assert "filename" not in detail["metadata"]
    assert detail["metadata"]["source_url"] == SAMPLE_URL
    assert detail["url"] == SAMPLE_URL


def test_a_match_links_to_the_source_image_not_to_this_server(client, fake_fetch):
    image = make_image(colour=(42, 42, 42))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})

    fake_fetch.served[OTHER_URL] = image
    body = client.post(MATCH, data={"url": OTHER_URL}).json()
    assert body["primary_match"]["url"] == SAMPLE_URL


# --- API 1: the URL log ------------------------------------------------------


def test_ingest_logs_every_url_it_was_given(client, fake_fetch, url_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(21, 21, 21))
    body = client.post(INGEST, data={"urls": f"{SAMPLE_URL}, {DEAD_URL}"}).json()
    ingested_id = body["results"][0]["image_id"]

    assert url_records.count() == 2

    good = url_records.get(SAMPLE_URL)
    assert good["status"] == "success"
    assert good["image_id"] == ingested_id
    assert good["vector_indexed"] is True
    assert good["size_bytes"] > 0
    assert good["mime_type"] == "image/png"
    assert good["total_tokens"] > 0

    # A dead link is logged too -- it is the most useful row in the file.
    dead = url_records.get(DEAD_URL)
    assert dead["status"] == "error"
    assert dead["image_id"] == ""
    assert dead["vector_indexed"] is False
    assert "not reachable" in dead["message"]


def test_the_same_url_twice_is_one_row(client, fake_fetch, url_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(22, 22, 22))
    client.post(INGEST, data={"urls": SAMPLE_URL})
    client.post(INGEST, data={"urls": SAMPLE_URL})
    assert url_records.count() == 1


def test_two_urls_holding_the_same_picture_are_two_rows_one_image(client, fake_fetch, url_records):
    """Content-hash ids deduplicate the image; the log still remembers both links."""
    same = make_image(colour=(23, 23, 23))
    fake_fetch.served[SAMPLE_URL] = same
    fake_fetch.served[OTHER_URL] = same

    body = client.post(INGEST, data={"urls": f"{SAMPLE_URL},{OTHER_URL}"}).json()
    ids = {r["image_id"] for r in body["results"]}
    assert len(ids) == 1

    assert url_records.count() == 2
    assert len(url_records.for_image(ids.pop())) == 2


def test_the_url_log_is_readable_over_http(client, fake_fetch, record_tables):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(24, 24, 24))
    client.post(INGEST, data={"urls": f"{SAMPLE_URL}, {DEAD_URL}"})

    body = client.get(URLS).json()
    assert body["total"] == 2
    assert body["totals"] == {
        "urls": 2, "indexed": 1, "failed": 1, "images": 1,
        "total_tokens": body["totals"]["total_tokens"],
        "total_cost_usd": body["totals"]["total_cost_usd"],
    }
    submitted = {row["source_url"] for row in body["records"]}
    assert submitted == {SAMPLE_URL, DEAD_URL}

    only_failures = client.get(f"{URLS}?status=error").json()
    assert [row["source_url"] for row in only_failures["records"]] == [DEAD_URL]


def test_the_url_log_names_the_table_it_read(client, fake_fetch, record_tables):
    """The log is a table now, and the response says which one.

    `csv_path` used to point at a file on the server; there is no file, and a
    reader who wants the rows wants the table name to join against.
    """
    body = client.get(URLS).json()
    assert body["table"] == "image_urls"


def test_the_url_log_paginates_in_sql(client, fake_fetch, record_tables):
    """`total` counts the table; `records` is only the window asked for."""
    for index in range(4):
        url = f"{SAMPLE_URL}?v={index}"
        fake_fetch.served[url] = make_image(colour=(25, 25, 25 + index))
        client.post(INGEST, data={"urls": url})

    body = client.get(f"{URLS}?limit=2&offset=1").json()
    assert body["total"] == 4
    assert len(body["records"]) == 2


def test_deleting_an_image_drops_the_urls_that_pointed_at_it(client, fake_fetch, url_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(26, 26, 26))
    ingested = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]

    assert client.delete(f"/api/v1/images/{ingested['image_id']}").status_code == 200
    assert url_records.get(SAMPLE_URL) is None


def test_clearing_the_database_clears_the_url_log(client, fake_fetch, url_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(27, 27, 27))
    client.post(INGEST, data={"urls": SAMPLE_URL})

    response = client.delete("/api/v1/images?confirm=DELETE")
    assert response.json()["deleted_url_records"] == 1
    assert url_records.count() == 0


# --- API 2: match ------------------------------------------------------------


def test_match_returns_the_primary_when_it_clears_the_threshold(client, fake_fetch):
    image = make_image(colour=(12, 34, 56))
    fake_fetch.served[SAMPLE_URL] = image
    stored_id = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]["image_id"]

    fake_fetch.served[OTHER_URL] = image
    response = client.post(MATCH, data={"url": OTHER_URL})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["primary_match_found"] is True
    assert body["primary_match"]["image_id"] == stored_id
    assert body["best_score"] == pytest.approx(1.0, abs=1e-6)
    assert body["threshold"] == 0.90
    assert "Matched" in body["message"]
    assert body["query"]["source"] == "url"
    assert body["query"]["source_url"] == OTHER_URL


def test_match_withholds_the_primary_below_the_threshold_but_still_lists_candidates(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(12, 34, 56))
    client.post(INGEST, data={"urls": SAMPLE_URL})

    # A different picture against a threshold only an exact copy could clear,
    # so the demotion path is exercised without depending on what cosine the
    # fake embeddings happen to produce.
    fake_fetch.served[OTHER_URL] = make_image(colour=(200, 5, 5))
    response = client.post(MATCH, data={"url": OTHER_URL, "threshold": "1.0"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["primary_match_found"] is False
    assert body["primary_match"] is None
    # Nothing is hidden: the top candidate moves into the alternatives.
    assert len(body["alternatives"]) == 1
    assert body["best_score"] < 1.0
    assert "No highly similar image in the database" in body["message"]


def test_match_alternatives_hold_every_candidate_when_no_primary(client, fake_fetch):
    for n in range(3):
        url = f"https://example.com/image/seed-{n}.png"
        fake_fetch.served[url] = make_image(colour=(n * 60, 20, 20))
        client.post(INGEST, data={"urls": url})

    fake_fetch.served[OTHER_URL] = make_image(colour=(7, 7, 7))
    response = client.post(
        MATCH, data={"url": OTHER_URL, "alternatives": "2", "threshold": "1.0"}
    )
    body = response.json()
    assert body["primary_match_found"] is False
    # alternatives + 1 candidates are fetched, so the caller still sees the
    # number of rows they asked for after the top one is demoted.
    assert len(body["alternatives"]) == 3
    assert body["total_candidates"] == 3
    scores = [a["score"] for a in body["alternatives"]]
    assert scores == sorted(scores, reverse=True) or body["ranked_by"] == "combined"


def test_match_stores_nothing(client, fake_fetch, url_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(99, 12, 12))
    before = client.get("/api/v1/stats").json()["total_embeddings"]

    response = client.post(MATCH, data={"url": SAMPLE_URL})
    assert response.status_code == 200, response.text
    body = response.json()

    assert client.get("/api/v1/stats").json()["total_embeddings"] == before
    assert body["query"]["image_id"]
    # Not even the URL: nothing was ingested from it, so nothing is claimed.
    assert url_records.count() == 0


def test_match_on_an_empty_database_says_so(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = make_image()
    response = client.post(MATCH, data={"url": SAMPLE_URL})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["primary_match_found"] is False
    assert body["primary_match"] is None
    assert body["alternatives"] == []
    assert body["best_score"] is None
    assert "empty" in body["message"]


def test_match_needs_a_url(client):
    response = client.post(MATCH, data={})
    assert response.status_code == 400
    assert "as a `url`" in response.json()["detail"]


def test_match_reports_a_dead_link_as_a_bad_request(client, fake_fetch):
    response = client.post(MATCH, data={"url": DEAD_URL})
    assert response.status_code == 400
    assert "not reachable" in response.json()["detail"]


def test_match_rejects_a_url_that_is_not_an_image(client, fake_fetch):
    fake_fetch.served[SAMPLE_URL] = b"not an image"
    response = client.post(MATCH, data={"url": SAMPLE_URL})
    assert response.status_code == 400
    assert "not a readable image" in response.json()["detail"]


# --- what a match hands back about the ingest --------------------------------


def test_the_vector_carries_the_whole_ingest_record(client, fake_fetch, fake_store):
    """The vector row is a record of the ingest, not a pointer to one.

    Everything `scenes.csv` and `urls.csv` know is on the vector as well, so a
    hit is answerable from the index alone -- by this service or by anything
    else pointed at the same index.
    """
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(31, 41, 59))
    ingested = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]

    metadata = fake_store.get(ingested["image_id"])
    # Where it came from, and what it is.
    assert metadata["source_url"] == SAMPLE_URL
    assert metadata["mime_type"] == "image/png"
    # The first 32 hex of the SHA-256, which is also what the image_id is built
    # from -- the same picture arriving from a second link lands on one vector.
    assert metadata["content_sha256"] == ingested["image_id"].removeprefix("img-")
    assert len(metadata["content_sha256"]) == 32
    assert metadata["size_bytes"] > 0
    assert metadata["dimensions"] > 0
    # When -- in the one spelling MySQL's DATETIME accepts.
    assert metadata["ingested_at"][4] == "-" and "T" not in metadata["ingested_at"]
    # What the probe said. The description rides here and in `image_scenes`; it
    # is not embedded, so there is no second vector for the metadata to name.
    assert metadata["scene"] == "Building Construction"
    assert metadata["scene_status"] == "success"
    assert metadata["scene_text"]
    assert "scene_vector_id" not in metadata
    # What it cost.
    assert metadata["total_tokens"] > 0
    assert metadata["cost_usd"] > 0


def test_a_match_returns_the_ingest_that_put_the_candidate_there(client, fake_fetch):
    image = make_image(colour=(60, 70, 80))
    fake_fetch.served[SAMPLE_URL] = image
    ingested = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]

    fake_fetch.served[OTHER_URL] = image
    body = client.post(MATCH, data={"url": OTHER_URL}).json()
    ingest = body["primary_match"]["ingest"]

    assert ingest["source_url"] == SAMPLE_URL
    assert ingest["mime_type"] == "image/png"
    assert ingest["content_sha256"] == ingested["image_id"].removeprefix("img-")
    assert ingest["size_bytes"] > 0
    assert ingest["dimensions"] > 0
    assert ingest["ingested_at"]
    assert ingest["scene_status"] == "success"
    assert ingest["vision_model"] == "fake-vision"
    assert ingest["usage"]["total_tokens"] > 0
    assert ingest["usage"]["cost_usd"] > 0
    # The link it came from is the only place the picture exists.
    assert ingest["source_url"] == SAMPLE_URL


def test_a_match_is_complete_without_the_scene_csv(client, fake_fetch, scene_records):
    """The CSV is the readable copy, not the only one.

    Deleted here on purpose: with it gone the answers still come back, because
    the same record is on the vector. That is what makes the two interchangeable
    rather than one depending on the other.
    """
    image = make_image(colour=(90, 20, 120))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})

    assert scene_records.clear() == 1

    fake_fetch.served[OTHER_URL] = image
    body = client.post(MATCH, data={"url": OTHER_URL}).json()
    scene = body["primary_match"]["scene"]

    assert scene["scene"] == "Building Construction"
    assert scene["construction_state"] == "Masonry"
    assert scene["equipment"] == ["concrete mixer"]
    assert scene["summary"]
    assert scene["scene_text"]
    assert scene["model"] == "fake-vision"
    # Honest about which copy answered: the row in `image_scenes` is gone, and
    # everything above came off the vector's own metadata.
    assert scene["recorded"] is False
    assert body["primary_match"]["ingest"]["source_url"] == SAMPLE_URL


# --- API 2: the match log ----------------------------------------------------


def test_a_match_logs_one_row_per_candidate(client, fake_fetch, match_records):
    image = make_image(colour=(15, 25, 35))
    fake_fetch.served[SAMPLE_URL] = image
    stored_id = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]["image_id"]

    fake_fetch.served[OTHER_URL] = image
    body = client.post(MATCH, data={"url": OTHER_URL}).json()

    assert body["match_id"]
    rows = match_records.for_match(body["match_id"])
    assert len(rows) == 1

    row = rows[0]
    assert row["candidate_rank"] == 0
    assert row["is_primary"] is True
    assert row["verdict"] == "match"
    assert row["query_image_id"] == body["query"]["image_id"]
    assert row["query_url"] == OTHER_URL
    assert row["candidate_image_id"] == stored_id
    # The join back to the ingest side, on the row itself.
    assert row["candidate_url"] == SAMPLE_URL
    assert row["candidate_ingested_at"]
    assert row["image_score"] == pytest.approx(1.0, abs=1e-6)
    assert row["threshold"] == pytest.approx(0.90)
    assert row["total_tokens"] > 0


def test_a_match_that_found_nothing_is_logged_too(client, fake_fetch, match_records):
    """The outcome most worth being able to prove later."""
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(70, 70, 70))
    body = client.post(MATCH, data={"url": SAMPLE_URL}).json()

    assert body["primary_match_found"] is False
    rows = match_records.for_match(body["match_id"])
    assert len(rows) == 1
    assert rows[0]["verdict"] == "no_match"
    assert rows[0]["candidate_image_id"] == ""
    assert rows[0]["total_candidates"] == 0
    assert "empty" in rows[0]["message"]


def test_a_demoted_candidate_is_logged_without_being_called_the_match(client, fake_fetch, match_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(12, 34, 56))
    client.post(INGEST, data={"urls": SAMPLE_URL})

    fake_fetch.served[OTHER_URL] = make_image(colour=(200, 5, 5))
    body = client.post(MATCH, data={"url": OTHER_URL, "threshold": "1.0"}).json()

    rows = match_records.for_match(body["match_id"])
    assert len(rows) == 1
    # Ranked first, and still not the match: that distinction is the endpoint.
    assert rows[0]["candidate_rank"] == 0
    assert rows[0]["is_primary"] is False
    assert rows[0]["verdict"] == "no_match"
    assert rows[0]["threshold"] == pytest.approx(1.0)


def test_the_match_log_is_readable_over_http(client, fake_fetch, record_tables):
    image = make_image(colour=(45, 55, 65))
    fake_fetch.served[SAMPLE_URL] = image
    client.post(INGEST, data={"urls": SAMPLE_URL})
    fake_fetch.served[OTHER_URL] = image
    matched = client.post(MATCH, data={"url": OTHER_URL}).json()
    # A second check that finds nothing like it, for the filters to separate.
    fake_fetch.served[DEAD_URL] = make_image(colour=(5, 200, 5))
    client.post(MATCH, data={"url": DEAD_URL, "threshold": "1.0"})

    body = client.get(MATCHES).json()
    assert body["total"] == 2
    assert body["totals"]["checks"] == 2
    assert body["totals"]["matched"] == 1
    assert body["totals"]["unmatched"] == 1

    one = client.get(f"{MATCHES}?match_id={matched['match_id']}").json()
    assert one["total"] == 1
    assert one["records"][0]["verdict"] == "match"

    primaries = client.get(f"{MATCHES}?primary_only=true").json()
    assert [row["match_id"] for row in primaries["records"]] == [matched["match_id"]]

    misses = client.get(f"{MATCHES}?verdict=no_match").json()
    assert misses["total"] == 1


def test_the_match_log_finds_every_check_an_image_was_a_candidate_in(client, fake_fetch, record_tables):
    image = make_image(colour=(33, 33, 99))
    fake_fetch.served[SAMPLE_URL] = image
    stored_id = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]["image_id"]

    fake_fetch.served[OTHER_URL] = image
    client.post(MATCH, data={"url": OTHER_URL})
    client.post(MATCH, data={"url": OTHER_URL, "threshold": "1.0"})

    body = client.get(f"{MATCHES}?candidate_image_id={stored_id}").json()
    assert body["total"] == 2
    assert {row["verdict"] for row in body["records"]} == {"match"}


def test_the_match_log_names_the_table_it_read(client, fake_fetch, record_tables):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(66, 66, 66))
    client.post(MATCH, data={"url": SAMPLE_URL})

    body = client.get(MATCHES).json()
    assert body["table"] == "image_matches"


def test_deleting_an_image_keeps_the_checks_it_was_a_candidate_in(client, fake_fetch, match_records):
    """A check that ran, ran. An audit log that is rewritten is not one."""
    image = make_image(colour=(77, 22, 22))
    fake_fetch.served[SAMPLE_URL] = image
    stored_id = client.post(INGEST, data={"urls": SAMPLE_URL}).json()["results"][0]["image_id"]
    fake_fetch.served[OTHER_URL] = image
    client.post(MATCH, data={"url": OTHER_URL})

    assert client.delete(f"/api/v1/images/{stored_id}").status_code == 200
    assert len(match_records.for_candidate(stored_id)) == 1


def test_clearing_the_database_clears_the_match_log(client, fake_fetch, match_records):
    fake_fetch.served[SAMPLE_URL] = make_image(colour=(88, 33, 33))
    client.post(MATCH, data={"url": SAMPLE_URL})

    response = client.delete("/api/v1/images?confirm=DELETE")
    assert response.json()["deleted_match_records"] == 1
    assert match_records.count() == 0

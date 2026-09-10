"""Tests for the /scenes routes -- browsing and exporting the recorded answers."""
import pytest

from app.core.scene_record import SCENE_COLUMNS
from app.core.vision_client import SceneAnalysis

from tests.conftest import ingest, make_image


@pytest.fixture(autouse=True)
def _needs_the_scene_log(scene_records):
    """Every route in this file reads `image_scenes` back, so all of it needs a server.

    Autouse and file-wide rather than a parameter on nine of the ten tests: what
    these routes DO is serve that table, so a run without it is not testing them
    at all. `scene_records` skips when there is no record database -- which used
    to be impossible, because a SQLite fallback meant there was always one.
    Start the container to run these.
    """


def analysis(**overrides):
    base = dict(
        people_count=2, scene="Building Construction", construction_state="Masonry",
        summary="Workers laying brick.", equipment=["concrete mixer"],
        materials=["bricks", "sand"], activity_level="Moderate", ppe_observed=["helmet"],
        model="fake-vision", prompt_tokens=800, output_tokens=100, thought_tokens=0,
    )
    base.update(overrides)
    return SceneAnalysis(**base)


def test_listing_returns_the_recorded_rows(client):
    ingest(client, make_image(colour=(1, 1, 1)), image_id="s-1")
    ingest(client, make_image(colour=(2, 2, 2)), image_id="s-2")

    body = client.get("/api/v1/scenes").json()
    assert body["total"] == 2
    assert {r["image_id"] for r in body["records"]} == {"s-1", "s-2"}
    assert body["records"][0]["equipment"] == ["concrete mixer"]
    assert body["totals"]["images"] == 2


def test_a_listing_carries_no_link(client):
    """`image_scenes` does not hold the source URL, and a listing will not go and get it.

    Filling `url` in would be one query into `image_urls` per row, for a page of
    fifty. The single-record route pays for that lookup, because it is one row;
    a listing asks `GET /main/urls?image_id=` instead.
    """
    ingest(client, make_image(), image_id="s-3")
    record = client.get("/api/v1/scenes").json()["records"][0]
    assert record["image_id"] == "s-3"
    assert record["url"] is None


def test_listing_filters_by_scene_label(client, fake_vision):
    fake_vision.scene = analysis(scene="Warehouse")
    ingest(client, make_image(colour=(3, 3, 3)), image_id="s-warehouse")
    fake_vision.scene = analysis(scene="Demolition")
    ingest(client, make_image(colour=(4, 4, 4)), image_id="s-demolition")

    body = client.get("/api/v1/scenes", params={"scene": "warehouse"}).json()
    assert [r["image_id"] for r in body["records"]] == ["s-warehouse"]
    assert body["total"] == 1


def test_listing_filters_by_construction_state(client, fake_vision):
    fake_vision.scene = analysis(construction_state="Excavation")
    ingest(client, make_image(colour=(5, 5, 5)), image_id="s-dig")
    fake_vision.scene = analysis(construction_state="Roofing")
    ingest(client, make_image(colour=(6, 6, 6)), image_id="s-roof")

    body = client.get("/api/v1/scenes", params={"construction_state": "Roofing"}).json()
    assert [r["image_id"] for r in body["records"]] == ["s-roof"]


def test_listing_pages(client):
    for index in range(3):
        ingest(client, make_image(colour=(10 + index, 0, 0)), image_id=f"s-page-{index}")

    body = client.get("/api/v1/scenes", params={"limit": 2, "offset": 1}).json()
    assert len(body["records"]) == 2
    # `total` is the unpaged count, so a caller can size the pager.
    assert body["total"] == 3


def test_one_record_by_id(client):
    ingest(client, make_image(), image_id="s-single")
    body = client.get("/api/v1/scenes/s-single").json()
    assert body["image_id"] == "s-single"
    assert body["scene_text"]
    assert body["total_tokens"] > 0


def test_an_unknown_id_is_a_404(client):
    assert client.get("/api/v1/scenes/never-ingested").status_code == 404


def test_the_export_is_csv_with_every_column(client):
    ingest(client, make_image(), image_id="s-export")
    response = client.get("/api/v1/scenes/export.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "scenes.csv" in response.headers["content-disposition"]
    lines = response.text.splitlines()
    assert lines[0] == ",".join(SCENE_COLUMNS)
    assert "s-export" in lines[1]


def test_an_empty_store_exports_a_header_and_nothing_else(client):
    body = client.get("/api/v1/scenes/export.csv").text
    assert body.strip() == ",".join(SCENE_COLUMNS)


def test_image_detail_carries_the_scene_record(client):
    ingest(client, make_image(), image_id="s-detail")
    body = client.get("/api/v1/images/s-detail").json()
    assert body["scene"]["construction_state"] == "Masonry"
    assert body["scene"]["cost_usd"] > 0

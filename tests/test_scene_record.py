"""Tests for the CSV record store -- the readable copy of the scene answers."""
import csv

import pytest

from app.core.scene_record import SCENE_COLUMNS, SceneRecordStore, split_list

from tests.conftest import ingest, make_image


def row(image_id="img-1", **overrides):
    base = {
        "image_id": image_id,
        "created_at": "2026-08-04T10:00:00+00:00",
        "people_count": 3,
        "scene": "Building Construction",
        "construction_state": "Masonry",
        "summary": "Workers laying brick, with sand and cement stacked to one side.",
        "equipment": ["concrete mixer", "scaffolding"],
        "materials": ["bricks", "sand"],
        "activity_level": "Moderate",
        "ppe_observed": "Partially",
        "scene_text": "Scene: Building Construction. Construction state: Masonry.",
        "scene_vector_id": f"{image_id}::scene",
        "scene_indexed": True,
        "vision_model": "gemini-2.5-flash",
        "vision_input_tokens": 803,
        "vision_output_tokens": 107,
        "vision_thought_tokens": 0,
        "image_embed_tokens": 258,
        "scene_embed_tokens": 40,
        "total_tokens": 1208,
        "cost_usd": 0.00053,
        "filename": f"{image_id}.png",
        "mime_type": "image/png",
        "content_sha256": "abc123",
    }
    base.update(overrides)
    return base


@pytest.fixture
def store(tmp_path):
    return SceneRecordStore(str(tmp_path / "scenes.csv"))


def test_a_record_survives_the_round_trip_with_its_types(store):
    """Everything comes off disk as a string; the store puts the types back."""
    store.put(row())
    record = store.get("img-1")

    assert record["people_count"] == 3
    assert record["equipment"] == ["concrete mixer", "scaffolding"]
    assert record["materials"] == ["bricks", "sand"]
    assert record["scene_indexed"] is True
    assert record["cost_usd"] == pytest.approx(0.00053)
    assert record["total_tokens"] == 1208


def test_a_second_store_reads_what_the_first_wrote(store, tmp_path):
    """The file is the store, not the in-memory copy of it."""
    store.put(row())
    assert SceneRecordStore(str(tmp_path / "scenes.csv")).get("img-1")["scene"] == "Building Construction"


def test_re_ingesting_an_image_replaces_its_row(store):
    store.put(row(scene="Building Construction"))
    store.put(row(scene="Demolition"))

    assert store.count() == 1
    assert store.get("img-1")["scene"] == "Demolition"


def test_an_item_containing_a_comma_is_not_split_in_two(store):
    """Regression: joining on "," turned "excavator, tracked" into two items."""
    store.put(row(equipment=["excavator, tracked", "crane"]))
    assert store.get("img-1")["equipment"] == ["excavator, tracked", "crane"]


def test_split_list_also_accepts_the_comma_joined_metadata_form():
    """The Pinecone metadata joins on ", ", so a record rebuilt from it still reads."""
    assert split_list("bricks, sand") == ["bricks", "sand"]


def test_delete_compacts_the_file(store):
    store.put(row("img-1"))
    store.put(row("img-2"))

    assert store.delete("img-1") is True
    assert store.get("img-1") is None
    assert [r["image_id"] for r in store.all()] == ["img-2"]
    with store.path.open(encoding="utf-8", newline="") as handle:
        assert [line["image_id"] for line in csv.DictReader(handle)] == ["img-2"]


def test_deleting_an_unknown_id_is_not_an_error(store):
    assert store.delete("never-existed") is False


def test_clear_removes_the_file_and_reports_what_it_dropped(store):
    store.put(row("img-1"))
    store.put(row("img-2"))

    assert store.clear() == 2
    assert store.count() == 0
    assert not store.path.exists()


def test_totals_add_up_tokens_and_cost(store):
    store.put(row("img-1", total_tokens=1200, cost_usd=0.0005))
    store.put(row("img-2", total_tokens=800, cost_usd=0.0003))

    totals = store.totals()
    assert totals["images"] == 2
    assert totals["total_tokens"] == 2000
    assert totals["total_cost_usd"] == pytest.approx(0.0008)
    assert totals["avg_tokens_per_image"] == 1000.0


def test_get_many_is_the_join_and_skips_ids_with_no_row(store):
    store.put(row("img-1"))
    found = store.get_many(["img-1", "img-missing"])
    assert list(found) == ["img-1"]


def test_a_file_written_with_older_columns_is_rewritten_not_appended_to(tmp_path):
    """Regression: appending under a stale header maps values to wrong names."""
    path = tmp_path / "scenes.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["image_id", "scene"])
        writer.writeheader()
        writer.writerow({"image_id": "old-1", "scene": "Warehouse"})

    store = SceneRecordStore(str(path))
    store.put(row("new-1"))

    with path.open(encoding="utf-8", newline="") as handle:
        assert next(csv.reader(handle)) == SCENE_COLUMNS
    assert store.get("old-1")["scene"] == "Warehouse"
    assert store.get("new-1")["scene"] == "Building Construction"


def test_export_renders_every_column(store):
    store.put(row())
    body = store.to_csv()
    assert body.splitlines()[0] == ",".join(SCENE_COLUMNS)
    assert "Building Construction" in body


# --- through the API --------------------------------------------------------


def test_ingesting_an_image_writes_its_row(client, scene_records):
    result = ingest(client, make_image(), image_id="csv-1")

    assert result["scene"]["recorded"] is True
    record = scene_records.get("csv-1")
    assert record["scene"] == "Building Construction"
    assert record["construction_state"] == "Masonry"
    assert record["people_count"] == 2
    assert record["equipment"] == ["concrete mixer"]
    assert record["materials"] == ["bricks", "sand"]
    assert record["activity_level"] == "Moderate"
    assert record["ppe_observed"] == "Partially"
    assert record["scene_vector_id"] == "csv-1::scene"


def test_the_csv_row_and_the_scene_vector_share_the_image_id(client, scene_records, fake_scene_store):
    """The join key. Both sides have to agree on it or nothing can be joined."""
    ingest(client, make_image(), image_id="csv-2")

    record = scene_records.get("csv-2")
    vector_metadata = fake_scene_store.get("csv-2::scene")
    assert vector_metadata["parent_image_id"] == record["image_id"] == "csv-2"
    assert record["scene_text"] == vector_metadata["scene_text"]


def test_a_failed_probe_writes_no_row(client, scene_records, fake_vision, gemini_error):
    """No answers to record. The image still embeds -- that is the whole point."""
    fake_vision.fail_with = gemini_error
    result = ingest(client, make_image(), image_id="csv-3")

    assert result["status"] == "success"
    assert result["scene"]["status"] == "error"
    assert scene_records.get("csv-3") is None


def test_a_csv_that_cannot_be_written_does_not_fail_the_ingest(client, service, monkeypatch):
    """Best effort, and last: the vectors are already in by this point."""
    def explode(*_args, **_kwargs):
        raise OSError("disk is read-only")

    monkeypatch.setattr(service.records, "put", explode)
    result = ingest(client, make_image(), image_id="csv-4")

    assert result["status"] == "success"
    assert result["scene"]["status"] == "success"
    assert result["scene"]["recorded"] is False


def test_deleting_an_image_deletes_its_row(client, scene_records):
    ingest(client, make_image(), image_id="csv-5")
    assert scene_records.get("csv-5") is not None

    assert client.delete("/api/v1/images/csv-5").status_code == 200
    assert scene_records.get("csv-5") is None


def test_clearing_the_database_clears_the_records(client, scene_records):
    ingest(client, make_image(), image_id="csv-6")
    response = client.delete("/api/v1/images?confirm=DELETE")

    assert response.json()["deleted_scene_records"] == 1
    assert scene_records.count() == 0

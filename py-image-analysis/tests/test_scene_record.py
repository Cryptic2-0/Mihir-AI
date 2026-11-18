"""Tests for the scene log -- the readable copy of the scene answers.

`image_scenes` is a table now, so these need a record database and skip without
one (the `record_tables` fixture falls back to SQLite, so in practice they run).
What is worth asserting is the round trip: a list surviving the join and split,
a `DECIMAL` giving back the cost that went in, and -- the one the CSV could not
express -- a presence flag that was never asked coming back as None rather than
as False.
"""
import csv
import io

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
        "ppe_observed": ["helmet"],
        "scene_text": "Scene: Building Construction. Construction state: Masonry.",
        "vision_model": "gemini-2.5-flash",
        "vision_input_tokens": 803,
        "vision_output_tokens": 107,
        "vision_thought_tokens": 0,
        "image_embed_tokens": 258,
        "total_tokens": 1168,
        "cost_usd": 0.00053,
        "filename": f"{image_id}.png",
        "mime_type": "image/png",
        "content_sha256": "abc123",
    }
    base.update(overrides)
    return base


@pytest.fixture
def store(scene_records):
    return scene_records


def test_a_record_survives_the_round_trip_with_its_types(store):
    """The table types every column; the store puts the Python types back."""
    store.put(row())
    record = store.get("img-1")

    assert record["people_count"] == 3
    assert record["equipment"] == ["concrete mixer", "scaffolding"]
    assert record["materials"] == ["bricks", "sand"]
    assert record["cost_usd"] == pytest.approx(0.00053)
    assert record["total_tokens"] == 1168


def test_the_iso_stamp_lands_in_the_same_shape_as_the_other_two_logs(store):
    """`image_urls.ingested_at` and `image_matches.checked_at` spell it this way."""
    store.put(row())
    assert store.get("img-1")["created_at"] == "2026-08-04 10:00:00"


def test_a_flag_that_was_never_asked_is_none_not_false(store):
    """The distinction the CSV could express and a NOT NULL column could not."""
    store.put(row())
    record = store.get("img-1")
    assert record["steel_visible"] is None

    store.put(row(steel_visible=False))
    assert store.get("img-1")["steel_visible"] is False


def test_a_second_store_reads_what_the_first_wrote(store, record_tables):
    """The table is the store, not an in-memory copy of it."""
    store.put(row())
    assert SceneRecordStore(record_tables).get("img-1")["scene"] == "Building Construction"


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
    """The vector metadata joins on ", ", so a record rebuilt from it still reads.

    Opt-in now: guessing the separator corrupted stored values -- see below.
    """
    assert split_list("bricks, sand", comma_ok=True) == ["bricks", "sand"]


def test_a_one_item_list_keeps_its_own_comma(store):
    """Regression: a one-item list is stored with no separator in it, so the old
    "no semicolon, must be commas" guess split the item's own comma.

    This is the same bug `test_an_item_containing_a_comma_is_not_split_in_two`
    was written for; it passed only because two items put a semicolon in the
    cell. These lists feed `scene_match.jaccard`, so a split item drags down the
    agreement score behind a fraud verdict.
    """
    store.put(row(equipment=["excavator, tracked"], materials=["SISCON TMT, Ltd"]))
    record = store.get("img-1")

    assert record["equipment"] == ["excavator, tracked"]
    assert record["materials"] == ["SISCON TMT, Ltd"]


def test_split_list_does_not_guess_the_separator_by_default():
    assert split_list("SISCON TMT, Ltd") == ["SISCON TMT, Ltd"]
    assert split_list("bricks; sand") == ["bricks", "sand"]


def test_delete_removes_the_row_and_leaves_the_others(store):
    store.put(row("img-1"))
    store.put(row("img-2"))

    assert store.delete("img-1") is True
    assert store.get("img-1") is None
    assert [r["image_id"] for r in store.all()] == ["img-2"]


def test_deleting_an_unknown_id_is_not_an_error(store):
    assert store.delete("never-existed") is False


def test_clear_empties_the_table_and_reports_what_it_dropped(store):
    store.put(row("img-1"))
    store.put(row("img-2"))

    assert store.clear() == 2
    assert store.count() == 0


def test_totals_add_up_tokens_and_cost(store):
    store.put(row("img-1", total_tokens=1200, cost_usd=0.0005))
    store.put(row("img-2", total_tokens=800, cost_usd=0.0003))

    totals = store.totals()
    assert totals["images"] == 2
    assert totals["total_tokens"] == 2000
    assert totals["total_cost_usd"] == pytest.approx(0.0008)
    assert totals["avg_tokens_per_image"] == 1000.0


def test_usage_totals_split_claude_rows_from_the_rest(store):
    """The token columns hold raw counts; the model on the row says how to price them."""
    store.put(row("img-1", vision_model="gemini-2.5-flash", vision_input_tokens=800,
                  vision_output_tokens=100, vision_thought_tokens=30, image_embed_tokens=258))
    store.put(row("img-2", vision_model="claude-haiku-5-5", vision_input_tokens=1000,
                  vision_output_tokens=200, vision_thought_tokens=0, image_embed_tokens=258))
    store.put(row("img-3", vision_model="claude-haiku-5-5", vision_input_tokens=500,
                  vision_output_tokens=50, vision_thought_tokens=0, image_embed_tokens=258))
    # A row that never recorded its model is not a Claude row.
    store.put(row("img-4", vision_model=None, vision_input_tokens=7,
                  vision_output_tokens=3, vision_thought_tokens=1, image_embed_tokens=258))

    totals = store.usage_totals()
    assert totals["vision_input_tokens"] == 807
    assert totals["vision_output_tokens"] == 103
    assert totals["vision_thought_tokens"] == 31
    assert totals["claude_input_tokens"] == 1500
    assert totals["claude_output_tokens"] == 250
    # The embed is a Gemini call whatever model read the photograph.
    assert totals["image_embed_tokens"] == 4 * 258
    assert totals["images"] == 4


def test_usage_totals_of_an_empty_table_are_all_zero(store):
    totals = store.usage_totals()
    assert totals["claude_input_tokens"] == 0
    assert totals["claude_output_tokens"] == 0
    assert totals["images"] == 0


def test_get_many_is_the_join_and_skips_ids_with_no_row(store):
    store.put(row("img-1"))
    found = store.get_many(["img-1", "img-missing"])
    assert list(found) == ["img-1"]


def test_export_renders_every_column(store):
    store.put(row())
    body = store.to_csv()
    assert body.splitlines()[0] == ",".join(SCENE_COLUMNS)
    assert "Building Construction" in body


def test_the_export_still_spells_flags_true_and_false(store):
    """Regression: the flags became SMALLINT, and a raw dump would say 1/0.

    Every scenes.csv anybody has already downloaded says `true`, so a filter on
    `steel_visible == "true"` has to keep working across the storage change.
    """
    store.put(row(steel_visible=True, bricks_visible=False))
    exported = dict(zip(SCENE_COLUMNS, next(csv.reader(io.StringIO(store.to_csv()).readlines()[1:]))))

    assert exported["steel_visible"] == "true"
    assert exported["bricks_visible"] == "false"
    # Never asked is blank, not "false" -- the tri-state survives the export too.
    assert exported["gst_number_visible"] == ""
    # DECIMAL(16,8) would stringify as 0.00053000; the export has always said 0.00053.
    assert exported["cost_usd"] == "0.00053"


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
    assert record["ppe_observed"] == ["helmet"]
    assert record["scene_text"]


def test_the_row_and_the_image_vector_share_the_image_id(client, scene_records, fake_store):
    """The join key. Both sides have to agree on it or nothing can be joined."""
    ingest(client, make_image(), image_id="csv-2")

    record = scene_records.get("csv-2")
    vector_metadata = fake_store.get("csv-2")
    assert record["image_id"] == "csv-2"
    # The same answers by both routes: the table is what gets queried, and the
    # vector's metadata is what makes a search hit complete without a lookup.
    assert record["scene_text"] == vector_metadata["scene_text"]
    assert record["scene"] == vector_metadata["scene"]


def test_a_claude_made_row_stores_the_calls_raw_token_counts(
    client, scene_records, fake_store, fake_vision
):
    """The columns hold what the call spent; `vision_model` says how to price it.

    The row used to carry the vision line of the ingest's `Usage`, which a Claude
    call never fills -- so every Claude row stored zero tokens and the Corpus
    screen, which re-prices the columns, read a free corpus.
    """
    from dataclasses import replace

    from app.config import get_settings

    fake_vision.scene = replace(fake_vision.scene, model="claude-haiku-5-5")
    ingest(client, make_image(), image_id="claude-1")

    record = scene_records.get("claude-1")
    assert record["vision_model"] == "claude-haiku-5-5"
    assert record["vision_input_tokens"] == 803
    assert record["vision_output_tokens"] == 107
    assert record["vision_thought_tokens"] == 0
    assert record["image_embed_tokens"] == 258
    assert record["total_tokens"] == 803 + 107 + 258
    # The dollar column is what the call cost at Claude's rates, and the stored
    # counts re-price to it: the two cannot be allowed to disagree.
    settings = get_settings()
    expected = (803 * settings.price_claude_input_per_m
                + 107 * settings.price_claude_output_per_m
                + 258 * settings.price_embed_per_m) / 1_000_000
    assert record["cost_usd"] == pytest.approx(expected)

    # The vector's own metadata is the same record, so it says the same.
    metadata = fake_store.get("claude-1")
    assert metadata["vision_input_tokens"] == 803
    assert metadata["vision_output_tokens"] == 107
    assert metadata["cost_usd"] == pytest.approx(expected)


def test_a_gemini_made_row_stores_its_tokens_as_it_always_did(
    client, scene_records, fake_store, fake_vision
):
    from dataclasses import replace

    from app.config import get_settings

    fake_vision.scene = replace(fake_vision.scene, model="gemini-2.5-flash", thought_tokens=40)
    ingest(client, make_image(), image_id="gemini-1")

    record = scene_records.get("gemini-1")
    assert record["vision_model"] == "gemini-2.5-flash"
    assert record["vision_input_tokens"] == 803
    assert record["vision_output_tokens"] == 107
    # Thought tokens keep their own column for a Gemini call.
    assert record["vision_thought_tokens"] == 40
    settings = get_settings()
    expected = (803 * settings.price_vision_input_per_m
                + (107 + 40) * settings.price_vision_output_per_m
                + 258 * settings.price_embed_per_m) / 1_000_000
    assert record["cost_usd"] == pytest.approx(expected)

    metadata = fake_store.get("gemini-1")
    assert (metadata["vision_input_tokens"], metadata["vision_output_tokens"],
            metadata["vision_thought_tokens"]) == (803, 107, 40)


@pytest.mark.anyio
async def test_a_claude_retry_adds_its_counts_to_the_stored_vision_columns(service):
    """A later admission check on a held photograph adds its spend to the row.

    That add walks `Usage.to_dict`, whose Claude counts live under Claude keys
    the row has no column for -- so a Claude retry grew the row's cost and total
    and left the token columns the Corpus screen prices exactly where they were.
    """
    from app.core.costing import Usage

    service.records.put(row("retry-1", vision_model="claude-haiku-5-5", vision_input_tokens=1000,
                            vision_output_tokens=200, total_tokens=1458, cost_usd=0.0002))
    stored = service.records.get("retry-1")
    spent = Usage(claude_input_tokens=300, claude_output_tokens=40, estimated=False)

    await service._refresh_cached_intake("retry-1", {}, stored, spent, None)

    after = service.records.get("retry-1")
    assert after["vision_input_tokens"] == 1300
    assert after["vision_output_tokens"] == 240
    assert after["vision_thought_tokens"] == 0
    assert after["total_tokens"] == 1458 + 340
    assert after["cost_usd"] == pytest.approx(0.0002 + spent.cost_usd(service.settings))


def test_a_failed_probe_writes_no_row(client, scene_records, fake_vision, gemini_error):
    """No answers to record. The image still embeds -- that is the whole point."""
    fake_vision.fail_with = gemini_error
    result = ingest(client, make_image(), image_id="csv-3")

    assert result["status"] == "success"
    assert result["scene"]["status"] == "error"
    assert scene_records.get("csv-3") is None


def test_a_row_that_cannot_be_written_does_not_fail_the_ingest(client, service, monkeypatch):
    """Best effort, and last: the vectors are already in by this point."""
    def explode(*_args, **_kwargs):
        raise OSError("the database went away")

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

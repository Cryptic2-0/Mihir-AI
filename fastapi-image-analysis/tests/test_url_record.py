"""`image_urls`: the table the ingest writes a row to for every link.

These run against a real MySQL and skip without one -- see tests/conftest.py.
A fake would test the fake, and every assertion here is about something only a
server does: that a `DECIMAL(16,8)` gives back the cost that went in, that a
`VARCHAR(2048)` is not handed 2,300 characters, that `ON DUPLICATE KEY UPDATE`
turns a re-submitted link into an update rather than an error, and that utf8mb4
carries a Bengali filename through unchanged.
"""
import pytest

from app.core.url_record import MAX_MESSAGE_LENGTH, MAX_URL_LENGTH, url_key

URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png"


@pytest.fixture
def store(url_records):
    return url_records


def row(**overrides):
    base = {
        "source_url": URL,
        "image_id": "img-abc",
        "ingested_at": "2026-08-05 11:22:33",
        "status": "success",
        "mime_type": "image/png",
        "content_sha256": "a" * 64,
        "size_bytes": 23074,
        "vector_indexed": True,
        "dimensions": 3072,
        "total_tokens": 1168,
        "cost_usd": 0.00027435,
        "metadata_json": '{"dealer_id":"D-9"}',
    }
    base.update(overrides)
    return base


# --- the round trip ----------------------------------------------------------


def test_a_row_survives_the_round_trip(store):
    store.put(row())
    back = store.get(URL)

    assert back["source_url"] == URL
    assert back["image_id"] == "img-abc"
    assert back["size_bytes"] == 23074          # int, not Decimal
    assert back["cost_usd"] == pytest.approx(0.00027435)
    assert back["vector_indexed"] is True       # bool, not 1
    assert back["url_sha256"] == url_key(URL)


def test_the_url_is_the_key_not_the_image(store):
    """Two links to one picture are two rows that share an image_id."""
    store.put(row())
    store.put(row(source_url=f"{URL}?v=2"))

    assert store.count() == 2
    assert len(store.for_image("img-abc")) == 2


def test_resubmitting_a_url_updates_its_row(store):
    """ON DUPLICATE KEY UPDATE -- not a second row, and not a duplicate-key error."""
    store.put(row(status="error", image_id="", message="timed out"))
    store.put(row(status="success"))

    assert store.count() == 1
    assert store.get(URL)["status"] == "success"
    assert store.get(URL)["message"] == ""


def test_a_row_needs_a_url(store):
    with pytest.raises(ValueError):
        store.put(row(source_url=""))


def test_an_unknown_url_is_none_not_an_error(store):
    assert store.get("https://example.com/never-submitted.png") is None


def test_deleting_by_image_id_drops_every_link_to_it(store):
    store.put(row())
    store.put(row(source_url=f"{URL}?v=2"))
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    assert store.delete_by_image_id("img-abc") == 2
    assert store.count() == 1
    assert store.get("https://example.com/other.png") is not None


def test_deleting_one_url_leaves_the_others(store):
    store.put(row())
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    assert store.delete(URL) is True
    assert store.delete(URL) is False       # already gone, and not an error
    assert store.count() == 1


def test_clear_reports_what_it_removed(store):
    store.put(row())
    store.put(row(source_url="https://example.com/other.png"))

    assert store.clear() == 2
    assert store.count() == 0


def test_totals_count_what_landed(store):
    store.put(row())
    store.put(row(source_url="https://example.com/dead.png", status="error", image_id="",
                  vector_indexed=False, total_tokens=0, cost_usd=0))

    totals = store.totals()
    assert totals["urls"] == 2
    assert totals["indexed"] == 1
    assert totals["failed"] == 1
    assert totals["images"] == 1            # the blank image_id is not one
    assert totals["total_tokens"] == 1168
    assert totals["total_cost_usd"] == pytest.approx(0.00027435)


def test_totals_of_an_empty_table_are_zero_not_null(store):
    """COALESCE, not NULL: the Ingest screen renders these straight."""
    assert store.totals() == {
        "urls": 0, "indexed": 0, "failed": 0, "images": 0,
        "total_tokens": 0, "total_cost_usd": 0.0,
    }


# --- what the columns will and will not take ---------------------------------


def test_an_over_long_url_is_truncated_to_the_column_width(store):
    """VARCHAR(2048) rejects 2,300 characters in strict mode; cut it first."""
    long_url = "https://example.com/" + "x" * (MAX_URL_LENGTH + 100) + ".png"
    store.put(row(source_url=long_url))

    stored = store.all()[0]["source_url"]
    assert len(stored) == MAX_URL_LENGTH
    assert stored.endswith("...")


def test_an_over_long_message_is_truncated_too(store):
    store.put(row(message="x" * (MAX_MESSAGE_LENGTH + 500)))
    stored = store.get(URL)["message"]
    assert len(stored) == MAX_MESSAGE_LENGTH
    assert stored.endswith("...")


def test_a_quote_or_a_backslash_in_a_url_reads_back_whole(store):
    """Bound parameters, so there is no escaping left to get wrong."""
    awkward = 'https://example.com/a"b\\c,d.png'
    store.put(row(source_url=awkward))
    assert store.get(awkward)["source_url"] == awkward


def test_a_newline_in_a_value_is_flattened(store):
    """Inherited from the CSV and kept: a bare CR still ruins a terminal."""
    store.put(row(message="download failed\nsecond line\rthird"))
    assert store.get(URL)["message"] == "download failed second line third"


def test_non_latin_text_survives_utf8mb4(store):
    """Odia and Bengali filenames are real input, not a hypothetical."""
    bengali = "https://example.com/ছবি-১২৩.png"
    store.put(row(source_url=bengali, message="ଓଡ଼ିଆ"))
    back = store.get(bengali)
    assert back["source_url"] == bengali
    assert back["message"] == "ଓଡ଼ିଆ"


def test_an_iso_timestamp_becomes_a_mysql_datetime(store):
    """A DATETIME column rejects `2026-08-05T11:22:33+00:00`."""
    store.put(row(ingested_at="2026-08-05T11:22:33+00:00"))
    written = store.get(URL)["ingested_at"]
    assert written == "2026-08-05 11:22:33"
    assert "T" not in written and "+" not in written


def test_a_missing_timestamp_is_null_not_the_epoch(store):
    store.put(row(ingested_at=None))
    assert store.get(URL)["ingested_at"] is None


def test_a_numeric_column_is_never_handed_none(store):
    """The columns are NOT NULL; None from a failed fetch becomes 0."""
    store.put(row(size_bytes=None, dimensions=None, total_tokens=None, cost_usd=None))
    back = store.get(URL)
    assert back["size_bytes"] == 0
    assert back["dimensions"] == 0
    assert back["total_tokens"] == 0
    assert back["cost_usd"] == 0.0


def test_the_cost_keeps_eight_decimals(store):
    """DECIMAL(16,8). The per-image bill is 0.002828, and it is quoted later."""
    store.put(row(cost_usd=0.00282801))
    assert store.get(URL)["cost_usd"] == pytest.approx(0.00282801, abs=1e-9)


# --- reading a page of it ----------------------------------------------------


def links(count_wanted, **overrides):
    return [
        row(source_url=f"https://example.com/{index:03d}.png",
            ingested_at=f"2026-08-05 11:{index:02d}:00", **overrides)
        for index in range(count_wanted)
    ]


def test_the_window_is_applied_in_sql(store):
    for record in links(5):
        store.put(record)

    page = store.all(limit=2, offset=1)
    assert [row_["source_url"] for row_ in page] == [
        "https://example.com/001.png",
        "https://example.com/002.png",
    ]


def test_rows_come_back_oldest_first(store):
    store.put(row(source_url="https://example.com/late.png", ingested_at="2026-08-05 12:00:00"))
    store.put(row(source_url="https://example.com/early.png", ingested_at="2026-08-05 09:00:00"))

    assert [r["source_url"] for r in store.all()] == [
        "https://example.com/early.png",
        "https://example.com/late.png",
    ]


def test_the_status_filter_is_applied_in_sql(store):
    for record in links(3):
        store.put(record)
    store.put(row(source_url="https://example.com/dead.png", status="error", image_id=""))

    assert store.count() == 4
    assert store.count(status="error") == 1
    assert store.count(status="success") == 3
    assert [r["source_url"] for r in store.all(status="error")] == [
        "https://example.com/dead.png"
    ]


def test_the_image_filter_is_applied_in_sql(store):
    for record in links(2):
        store.put(record)
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    assert store.count(image_id="img-other") == 1
    assert store.all(image_id="img-abc")[0]["image_id"] == "img-abc"


def test_many_images_are_joined_in_one_query(store):
    store.put(row())
    store.put(row(source_url=f"{URL}?v=2"))
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    found = store.for_images(["img-abc", "img-other", "img-missing"])
    assert sorted(found) == ["img-abc", "img-other"]
    assert len(found["img-abc"]) == 2
    assert len(found["img-other"]) == 1


def test_for_images_of_nothing_asks_nothing(store):
    assert store.for_images([]) == {}
    assert store.for_image("") == []


def test_known_reports_which_links_have_been_seen(store):
    """What the check run asks before it spends anything on a link."""
    store.put(row())
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    asked = [URL, "https://example.com/other.png", "https://example.com/never-seen.png"]
    assert store.known(asked) == {URL, "https://example.com/other.png"}


def test_known_of_nothing_asks_nothing(store):
    assert store.known([]) == set()
    assert store.known(["", None]) == set()


def test_the_same_url_with_a_different_query_string_is_a_different_link(store):
    """Keyed by the URL, so a re-signed S3 link is genuinely a new link.

    Worth pinning down rather than leaving implied: it is the one case where
    "already seen" answers no for two links to the same object, and a caller
    skipping work on the strength of this needs to know which way it falls.
    """
    store.put(row())
    assert store.known([URL, f"{URL}?v=2"]) == {URL}


def test_a_link_that_failed_is_still_a_link_that_was_seen(store):
    """An error row counts. The fetch was attempted and the outcome recorded, so
    re-submitting the same dead link is the repeat this is meant to catch."""
    store.put(row(source_url="https://example.com/dead.png", status="error", image_id=""))
    assert store.known(["https://example.com/dead.png"]) == {"https://example.com/dead.png"}


# --- the join the area search runs -------------------------------------------


def test_image_ids_for_urls_maps_each_link_to_what_it_became(store):
    """`known` the other way round: not "have I seen this link" but "what is it
    in the corpus". It is the lookup that lets a search read a stored vector
    instead of embedding the image again."""
    store.put(row())
    store.put(row(source_url="https://example.com/b.png", image_id="img-b"))
    found = store.image_ids_for_urls([URL, "https://example.com/b.png"])
    assert found == {URL: "img-abc", "https://example.com/b.png": "img-b"}


def test_image_ids_for_urls_omits_a_link_that_was_never_ingested(store):
    store.put(row())
    assert store.image_ids_for_urls([URL, "https://example.com/never.png"]) == {URL: "img-abc"}


def test_a_failed_ingest_carries_no_image_id_and_is_omitted(store):
    """`known` counts a dead link, because the fetch was attempted. This does
    not, because there is no vector behind it to compare -- and the caller must
    report it as unindexed rather than embed it."""
    dead = "https://example.com/dead.png"
    store.put(row(source_url=dead, status="error", image_id=""))
    assert store.known([dead]) == {dead}
    assert store.image_ids_for_urls([dead]) == {}


def test_image_ids_for_urls_of_nothing_is_empty(store):
    assert store.image_ids_for_urls([]) == {}
    assert store.image_ids_for_urls(["", None]) == {}


def test_two_links_to_one_image_both_resolve_to_it(store):
    """The same picture reaching the corpus from two links is two rows sharing
    one `image_id` -- and inside a geofence, the finding."""
    store.put(row())
    store.put(row(source_url="https://example.com/copy.png"))
    found = store.image_ids_for_urls([URL, "https://example.com/copy.png"])
    assert set(found.values()) == {"img-abc"}
    assert len(found) == 2

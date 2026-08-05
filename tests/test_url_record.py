"""The URL CSV: the file MySQL has to be able to read back.

Every assertion in here is really one assertion -- that `LOAD DATA` will take
this file without a warning and without a mangled row -- taken apart into the
individual decisions that make it true.
"""
import csv

import pytest

from app.core.url_record import (
    MAX_URL_LENGTH,
    URL_COLUMNS,
    UrlRecordStore,
    load_data_sql,
    schema_sql,
    url_key,
)

URL = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_4110-1782879050-9501.png"


@pytest.fixture
def store(tmp_path):
    return UrlRecordStore(str(tmp_path / "urls.csv"))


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
        "scene_indexed": True,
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
    assert back["size_bytes"] == 23074          # int, not "23074"
    assert back["cost_usd"] == pytest.approx(0.00027435)
    assert back["vector_indexed"] is True       # bool, not "1"
    assert back["url_sha256"] == url_key(URL)


def test_the_url_is_the_key_not_the_image(store):
    """Two links to one picture are two rows that share an image_id."""
    store.put(row())
    store.put(row(source_url=f"{URL}?v=2"))

    assert store.count() == 2
    assert len(store.for_image("img-abc")) == 2


def test_resubmitting_a_url_overwrites_its_row(store):
    store.put(row(status="error", image_id="", message="timed out"))
    store.put(row(status="success"))

    assert store.count() == 1
    assert store.get(URL)["status"] == "success"
    assert store.get(URL)["message"] == ""


def test_a_row_needs_a_url(store):
    with pytest.raises(ValueError):
        store.put(row(source_url=""))


def test_deleting_by_image_id_drops_every_link_to_it(store):
    store.put(row())
    store.put(row(source_url=f"{URL}?v=2"))
    store.put(row(source_url="https://example.com/other.png", image_id="img-other"))

    assert store.delete_by_image_id("img-abc") == 2
    assert store.count() == 1
    assert store.get("https://example.com/other.png") is not None


def test_totals_count_what_landed(store):
    store.put(row())
    store.put(row(source_url="https://example.com/dead.png", status="error", image_id="",
                  vector_indexed=False, scene_indexed=False, total_tokens=0, cost_usd=0))

    totals = store.totals()
    assert totals == {
        "urls": 2,
        "indexed": 1,
        "failed": 1,
        "images": 1,
        "total_tokens": 1168,
        "total_cost_usd": pytest.approx(0.00027435),
    }


# --- the shape MySQL reads ---------------------------------------------------


def test_the_header_is_the_column_list_in_order(store):
    store.put(row())
    with store.path.open("r", encoding="utf-8", newline="") as handle:
        assert next(csv.reader(handle)) == URL_COLUMNS


def test_every_field_is_quoted(store):
    """`FIELDS ENCLOSED BY '"'` is what the generated LOAD DATA declares.

    Checked by re-quoting what the line parses back to and comparing: if any
    field on disk had been left bare, the two would differ.
    """
    import io

    store.put(row())
    line = store.path.read_text(encoding="utf-8").splitlines()[1]
    fields = next(csv.reader([line]))
    assert len(fields) == len(URL_COLUMNS)

    buffer = io.StringIO()
    csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator="").writerow(fields)
    assert buffer.getvalue() == line


def test_rows_end_in_a_bare_newline(store):
    """`LINES TERMINATED BY '\\n'`. A CR would be read into the last column."""
    store.put(row())
    assert b"\r" not in store.path.read_bytes()


def test_a_newline_in_a_value_cannot_split_a_row(store):
    store.put(row(message="download failed\nsecond line\rthird"))
    assert len(store.path.read_bytes().splitlines()) == 2
    assert store.get(URL)["message"] == "download failed second line third"


def test_a_quote_in_a_url_is_doubled_and_reads_back_whole(store):
    """The dialect is `ESCAPED BY ''`, so doubling is the only escape there is."""
    awkward = 'https://example.com/a"b,c.png'
    store.put(row(source_url=awkward))

    assert '""' in store.path.read_text(encoding="utf-8")
    assert store.get(awkward)["source_url"] == awkward


def test_a_backslash_in_a_url_stays_literal(store):
    """MySQL's default escape processing would eat it; the dialect turns it off."""
    awkward = "https://example.com/a\\b.png"
    store.put(row(source_url=awkward))
    assert store.get(awkward)["source_url"] == awkward


def test_the_timestamp_is_a_mysql_datetime_not_an_iso_string(store):
    """A DATETIME column rejects `2026-08-05T11:22:33+00:00`."""
    store.put(row())
    written = store.get(URL)["ingested_at"]
    assert written == "2026-08-05 11:22:33"
    assert "T" not in written and "+" not in written


def test_booleans_are_written_as_one_and_zero(store):
    store.put(row(vector_indexed=True, scene_indexed=False))
    line = store.path.read_text(encoding="utf-8").splitlines()[1]
    assert '"1"' in line and '"0"' in line


def test_a_numeric_column_is_never_left_blank(store):
    """LOAD DATA turns '' into 0 *and* a warning; write the 0 instead."""
    store.put(row(size_bytes=None, dimensions=None, total_tokens=None, cost_usd=None))
    written = next(csv.DictReader(store.path.open("r", encoding="utf-8", newline="")))
    assert written["size_bytes"] == "0"
    assert written["dimensions"] == "0"
    assert written["total_tokens"] == "0"
    assert written["cost_usd"] == "0.00000000"


def test_an_over_long_url_is_truncated_to_the_column_width(store):
    long_url = "https://example.com/" + "x" * (MAX_URL_LENGTH + 100) + ".png"
    store.put(row(source_url=long_url))
    stored = store.all()[0]["source_url"]
    assert len(stored) == MAX_URL_LENGTH
    assert stored.endswith("...")


# --- the generated SQL -------------------------------------------------------


def test_the_schema_file_is_written_next_to_the_csv(store):
    store.put(row())
    sql = store.schema_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS image_urls" in sql
    assert "LOAD DATA LOCAL INFILE" in sql
    assert "IGNORE 1 LINES" in sql


def test_the_load_statement_names_every_column_in_file_order():
    sql = load_data_sql("/tmp/urls.csv")
    listed = [line.strip().rstrip(",") for line in sql.split("(\n", 1)[1].split("\n") if line.strip() not in (");",)]
    assert listed == URL_COLUMNS


def test_the_load_statement_declares_the_dialect_that_was_written():
    sql = load_data_sql("/tmp/urls.csv")
    assert "FIELDS TERMINATED BY ',' ENCLOSED BY '\"' ESCAPED BY ''" in sql
    assert "LINES TERMINATED BY '\\n'" in sql
    # An append log re-imported has to update, not collide on the primary key.
    assert "REPLACE INTO TABLE" in sql


def test_a_windows_path_is_escaped_for_the_sql_literal():
    sql = schema_sql(r"C:\image_data\urls.csv")
    assert r"C:\\image_data\\urls.csv" in sql

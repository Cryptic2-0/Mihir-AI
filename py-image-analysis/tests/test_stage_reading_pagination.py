"""Exercise projected SQL and current filing eligibility without external DBs."""
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import stage_detection
from app.core import floor_stage_source
from app.core.floor_stage_record import (
    FLOOR_READINGS_COLUMNS,
    FloorReadingStore,
    to_floor_reading_row,
)
from app.core.record_db import RecordDatabaseError

# The table as the baseline migration makes it (the CREATE alone; SQLite needs no index).
FLOOR_READINGS_DDL = re.search(
    r"CREATE TABLE IF NOT EXISTS floor_readings \(.*?\n\);",
    (Path(__file__).resolve().parents[1] / "migrations" / "record" / "0001_baseline.sql")
    .read_text(encoding="utf-8"), re.S).group(0)


class QueryDatabase:
    """Run the store's SELECTs against an in-memory SQL table; record projections."""
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(FLOOR_READINGS_DDL)
        self.queries = []

    def select(self, sql, params=()):
        rows = [dict(row) for row in self.connection.execute(sql.replace("%s", "?"), params)]
        self.queries.append((sql, list(params), rows))
        return rows

    def add(self, image_id, subject="", read_at="2026-01-01 00:00:00", **fields):
        row = to_floor_reading_row({
            "image_id": image_id, "subject": subject, "read_at": read_at,
            "dealer_id": "dealer-a", "headline_stage": "brickwork",
            "source_url": "https://photos.example/" + image_id,
            "floor_stages": [{"floor_index": 0, "evidence": "detail " * 1000}],
            **fields,
        })
        self.connection.execute(
            f"INSERT INTO floor_readings ({', '.join(FLOOR_READINGS_COLUMNS)}) "
            f"VALUES ({', '.join(['?'] * len(FLOOR_READINGS_COLUMNS))})",
            [row[column] for column in FLOOR_READINGS_COLUMNS],
        )


@pytest.fixture
def readings(monkeypatch):
    monkeypatch.setattr(stage_detection, "_ELIGIBILITY_BATCH_SIZE", 2)
    db = QueryDatabase()
    yield db, FloorReadingStore(db)
    db.connection.close()


def gate(monkeypatch, allowed):
    calls = []

    def candidates(*, image_ids, filing_keys, subject=None, failures=None, **kwargs):
        calls.append(set(image_ids))
        assert len(image_ids) <= 2 and len(filing_keys) <= 2
        assert image_ids == {key[0] for key in filing_keys}
        return [SimpleNamespace(image_id=key[0], subject=key[1]) for key in allowed
                if key in filing_keys and (subject is None or key[1] == subject)]

    monkeypatch.setattr(floor_stage_source, "candidates", candidates)
    return calls


def test_keyset_projection_handles_tied_subjects_and_null_dates(readings):
    db, store = readings
    db.add("last-null", "visit-b", read_at=None)
    db.add("same", "visit-b", read_at="2026-02-01 00:00:00")
    db.add("newest", read_at="2026-03-01 00:00:00")
    db.add("first-null", read_at=None)
    db.add("same", "visit-a", read_at="2026-02-01 00:00:00")
    db.add("older")
    after, keys = None, []
    while True:
        page = store.key_page(limit=2, after=after)
        if not page:
            break
        keys.extend((row["image_id"], row["subject"]) for row in page)
        after = page[-1]
    assert keys == [("newest", ""), ("same", "visit-a"), ("same", "visit-b"),
                    ("older", ""), ("first-null", ""), ("last-null", "visit-b")]
    for sql, _, rows in db.queries:
        assert sql.startswith("SELECT image_id, subject, read_at FROM floor_readings")
        assert "OFFSET" not in sql and "LIMIT %s" in sql
        assert len(rows) <= 2
        assert all(set(row) == {"image_id", "subject", "read_at"} for row in rows)


def test_authorized_total_and_page_only_materialize_requested_payloads(readings, monkeypatch):
    db, store = readings
    for index in range(8):
        db.add(f"photo-{index}", f"visit-{index}")
    allowed = {(f"photo-{index}", f"visit-{index}") for index in (1, 3, 4, 6, 7)}
    calls = gate(monkeypatch, allowed)
    total, page = stage_detection._visible_readings(store, offset=1, limit=2)
    assert total == 5
    assert [row["image_id"] for row in page] == ["photo-3", "photo-4"]
    assert len(calls) == 4
    payload_reads = [(sql, params, rows) for sql, params, rows in db.queries if sql.startswith("SELECT *")]
    assert len(payload_reads) == 1 and len(payload_reads[0][2]) == 2
    assert payload_reads[0][1] == ["photo-3", "visit-3", "photo-4", "visit-4"]
    assert all(row["floor_stages"] for row in page)


def test_reversal_is_effective_next_request_and_pagination_still_fills(readings, monkeypatch):
    db, store = readings
    for index in range(5):
        db.add(f"photo-{index}", f"visit-{index}")
    allowed = {(f"photo-{index}", f"visit-{index}") for index in range(5)}
    gate(monkeypatch, allowed)
    first_total, first = stage_detection._visible_readings(store, offset=1, limit=2)
    assert first_total == 5 and [row["image_id"] for row in first] == ["photo-1", "photo-2"]
    allowed.remove(("photo-1", "visit-1"))
    second_total, second = stage_detection._visible_readings(store, offset=1, limit=2)
    assert second_total == 4 and [row["image_id"] for row in second] == ["photo-2", "photo-3"]


def test_exact_subject_and_source_filters_do_not_borrow_another_filing(readings, monkeypatch):
    db, store = readings
    db.add("shared", "visit-a", source_url="https://photos.example/first")
    db.add("shared", "visit-b", source_url="https://photos.example/second")
    gate(monkeypatch, {("shared", "visit-a")})
    assert stage_detection._visible_readings(store, source_url="https://photos.example/second") == (0, [])
    total, rows = stage_detection._visible_readings(
        store, image_id="shared", subject="visit-a", source_url="https://photos.example/first",
    )
    assert total == 1 and len(rows) == 1 and rows[0]["subject"] == "visit-a"
    sql, params, _ = db.queries[-1]
    assert "subject = %s" in sql and "source_url = %s" in sql
    assert "https://photos.example/first" in params
    assert store.get_many([("shared", "visit-a")], source_url="https://photos.example/second") == []


def test_key_and_payload_queries_share_dealer_and_stage_alias_filters(readings, monkeypatch):
    db, store = readings
    monkeypatch.setattr("app.core.stage_ladder.stage_filter",
                        lambda column, stage: (f"{column} IN (%s, %s)", [stage, "old_" + stage]))
    db.add("right", "visit-a", headline_stage="old_brickwork")
    db.add("wrong-dealer", "visit-b", dealer_id="dealer-b")
    db.add("wrong-stage", "visit-c", headline_stage="roof")
    gate(monkeypatch, {("right", "visit-a"), ("wrong-dealer", "visit-b"), ("wrong-stage", "visit-c")})
    total, rows = stage_detection._visible_readings(store, dealer_id="dealer-a", headline_stage="brickwork")
    assert total == 1 and [row["image_id"] for row in rows] == ["right"]
    assert all("dealer_id = %s" in sql and "headline_stage IN (%s, %s)" in sql
               for sql, _, _ in db.queries)


def test_out_of_range_page_counts_without_loading_any_payloads(readings, monkeypatch):
    db, store = readings
    db.add("photo", "visit")
    gate(monkeypatch, {("photo", "visit")})
    assert stage_detection._visible_readings(store, offset=99, limit=1) == (1, [])
    assert not any(sql.startswith("SELECT *") for sql, _, _ in db.queries)


def test_unavailable_gate_never_materializes_readings(readings, monkeypatch):
    db, store = readings
    db.add("photo", "visit")

    def unavailable(*args, failures, **kwargs):
        failures.append("record database unavailable")
        return []

    monkeypatch.setattr(floor_stage_source, "candidates", unavailable)
    with pytest.raises(RecordDatabaseError, match="eligibility gate is unavailable"):
        stage_detection._visible_readings(store, limit=1)
    assert not any(sql.startswith("SELECT *") for sql, _, _ in db.queries)

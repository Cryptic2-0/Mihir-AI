"""Unit tests for floor_stage_record.py and stage_db.py schema contracts."""
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.config import Settings
from app.core.floor_stage_record import (
    CREATE_FLOOR_READINGS_SQL,
    CREATE_PROJECT_FLOORS_SQL,
    FLOOR_READINGS_COLUMNS,
    FLOOR_READINGS_TABLE,
    PROJECT_FLOORS_COLUMNS,
    PROJECT_FLOORS_TABLE,
    FloorReadingStore,
    ProjectFloorStore,
    _FR_INSERT_SQL,
    _PF_INSERT_SQL,
    _floor_stages_from_json,
    _floor_stages_to_json,
    normalise_floor_reading,
    normalise_project_floor,
    stage_db_enabled,
    to_floor_reading_row,
    to_project_floor_row,
)
from app.core.stage_db import StageDatabaseError

STAGE_MIGRATION = Path(__file__).resolve().parent.parent / "scripts" / "stage_init.sql"


def _clean_sql(sql: str) -> str:
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    return re.sub(r"\s+", " ", body).strip()


def test_stage_migration_file_exists():
    assert STAGE_MIGRATION.exists()


def test_floor_readings_insert_placeholders_match_columns():
    """Every column in FLOOR_READINGS_COLUMNS must have a %s placeholder in _FR_INSERT_SQL."""
    # Count %s placeholders in values part
    values_match = re.search(r"VALUES\s*\((.*?)\)", _FR_INSERT_SQL, re.DOTALL)
    assert values_match is not None
    placeholders = [p.strip() for p in values_match.group(1).split(",")]
    assert len(placeholders) == len(FLOOR_READINGS_COLUMNS)


def test_project_floors_insert_placeholders_match_columns():
    """Every column in PROJECT_FLOORS_COLUMNS must have a %s placeholder in _PF_INSERT_SQL."""
    values_match = re.search(r"VALUES\s*\((.*?)\)", _PF_INSERT_SQL, re.DOTALL)
    assert values_match is not None
    placeholders = [p.strip() for p in values_match.group(1).split(",")]
    assert len(placeholders) == len(PROJECT_FLOORS_COLUMNS)


def test_floor_stages_json_roundtrip():
    """floor_stages must serialize to valid JSON text and deserialize back to dict list."""
    stages = [
        {"floor_index": 0, "stage": "plaster_finishing", "work_complete": True, "evidence": "painted"},
        {"floor_index": 1, "stage": "structural_frame", "work_complete": False, "evidence": "columns"},
    ]
    encoded = _floor_stages_to_json(stages)
    assert isinstance(encoded, str)
    assert encoded.startswith("[{")
    
    decoded = _floor_stages_from_json(encoded)
    assert len(decoded) == 2
    assert decoded[0]["floor_index"] == 0
    assert decoded[0]["work_complete"] is True
    assert decoded[1]["stage"] == "structural_frame"


def test_to_floor_reading_row_and_normalise():
    """to_floor_reading_row converts domain dict to DB row, normalise restores it."""
    raw = {
        "image_id": "test-img-123",
        "source_url": "https://example.com/photo.jpg",
        "comparison_id": "comp-abc",
        "dealer_id": "D12345",
        "visit_date": "2026-08-15",
        "project_id": 422943,
        "floors_estimated": 4,
        "floor_estimate_raw": 7,
        "floor_estimate_alt": 5,
        "project_count": 2,
        "crm_current_stage": 7,
        "floors_observed": 3,
        "headline_floor": 2,
        "headline_stage": "structural_frame",
        "headline_basis": "floor_stages",
        "beyond_estimate": False,
        "floor_stages": [
            {"floor_index": 0, "stage": "complete", "work_complete": True},
            {"floor_index": 1, "stage": "structural_frame", "work_complete": False},
        ],
        "whole_building_stage": "structural_frame",
        "note": "Topmost floor active",
    }
    
    row = to_floor_reading_row(raw)
    assert row["image_id"] == "test-img-123"
    assert isinstance(row["floor_stages"], str)
    assert row["beyond_estimate"] == 0  # False maps to 0

    normalised = normalise_floor_reading(row)
    assert normalised["image_id"] == "test-img-123"
    assert normalised["beyond_estimate"] is False
    assert len(normalised["floor_stages"]) == 2
    assert normalised["floors_estimated"] == 4


def test_beyond_estimate_three_state():
    """beyond_estimate is 3-state: True -> 1, False -> 0, None -> None."""
    assert to_floor_reading_row({"image_id": "1", "beyond_estimate": True})["beyond_estimate"] == 1
    assert to_floor_reading_row({"image_id": "1", "beyond_estimate": False})["beyond_estimate"] == 0
    assert to_floor_reading_row({"image_id": "1", "beyond_estimate": None})["beyond_estimate"] is None

    assert normalise_floor_reading({"image_id": "1", "beyond_estimate": 1})["beyond_estimate"] is True
    assert normalise_floor_reading({"image_id": "1", "beyond_estimate": 0})["beyond_estimate"] is False
    assert normalise_floor_reading({"image_id": "1", "beyond_estimate": None})["beyond_estimate"] is None


def test_to_project_floor_row_and_normalise():
    """to_project_floor_row and normalise_project_floor preserve fields."""
    raw = {
        "dealer_id": "D999",
        "project_id": 1001,
        "project_date": "2026-05-20",
        "total_floor_raw": 10,
        "floors_estimated": 6,
        "noof_floor": 6,
        "pro_current_status": 6,
        "project_count": 1,
        "account_type_id": 10,
        "message": "Only project attached",
    }
    row = to_project_floor_row(raw)
    assert row["dealer_id"] == "D999"
    assert row["floors_estimated"] == 6

    normalised = normalise_project_floor(row)
    assert normalised["dealer_id"] == "D999"
    assert normalised["floors_estimated"] == 6
    assert normalised["message"] == "Only project attached"


def test_stage_db_enabled_checks():
    from types import SimpleNamespace

    assert stage_db_enabled(SimpleNamespace(stage_db_host="localhost")) is True
    assert stage_db_enabled(SimpleNamespace(stage_db_host=None)) is False
    assert stage_db_enabled(SimpleNamespace(stage_db_host="")) is False


def test_floor_reading_store_mock_crud():
    mock_db = MagicMock()
    mock_db.select_one.return_value = {
        "image_id": "img-001",
        "dealer_id": "D1",
        "headline_stage": "structural_frame",
        "floor_stages": '[{"floor_index": 0, "stage": "structural_frame"}]',
        "beyond_estimate": 0,
    }
    mock_db.select.return_value = [
        {
            "image_id": "img-001",
            "dealer_id": "D1",
            "headline_stage": "structural_frame",
            "floor_stages": "[]",
            "beyond_estimate": None,
        }
    ]
    mock_db.scalar.return_value = 1

    store = FloorReadingStore(db=mock_db)
    
    # put
    store.put({"image_id": "img-001", "dealer_id": "D1"})
    assert mock_db.execute.called

    # get
    reading = store.get("img-001")
    assert reading is not None
    assert reading["image_id"] == "img-001"
    assert reading["beyond_estimate"] is False

    # list
    items = store.list(limit=10)
    assert len(items) == 1
    assert items[0]["image_id"] == "img-001"

    # count
    assert store.count() == 1


def test_project_floor_store_mock_crud():
    mock_db = MagicMock()
    mock_db.select_one.return_value = {
        "dealer_id": "D1",
        "project_id": 555,
        "floors_estimated": 4,
        "total_floor_raw": 7,
    }
    mock_db.select.return_value = [
        {"dealer_id": "D1", "project_id": 555, "floors_estimated": 4}
    ]
    mock_db.scalar.return_value = 1

    store = ProjectFloorStore(db=mock_db)
    
    # put
    store.put({"dealer_id": "D1", "project_id": 555, "floors_estimated": 4})
    assert mock_db.execute.called

    # get
    res = store.get("D1")
    assert res is not None
    assert res["dealer_id"] == "D1"
    assert res["floors_estimated"] == 4

    # list and count
    assert len(store.list()) == 1
    assert store.count() == 1


def _stamp_written(mock_db, columns):
    """The `read_at` value the store sent to the database on its last INSERT."""
    params = mock_db.execute.call_args[0][1]
    return params[columns.index("read_at")]


def test_a_written_reading_carries_when_it_was_read():
    """`read_at` has no default, and nothing set it: all 26 live rows were NULL, so
    "newest first" fell back to image_id order."""
    from datetime import datetime

    mock_db = MagicMock()
    row = FloorReadingStore(db=mock_db).put({"image_id": "img-001", "dealer_id": "D1"})

    written = _stamp_written(mock_db, FLOOR_READINGS_COLUMNS)
    assert written and row["read_at"] == written
    assert datetime.strptime(written, "%Y-%m-%d %H:%M:%S")


def test_a_written_project_floor_carries_when_it_was_read():
    from datetime import datetime

    mock_db = MagicMock()
    row = ProjectFloorStore(db=mock_db).put({"dealer_id": "D1", "project_id": 555})

    written = _stamp_written(mock_db, PROJECT_FLOORS_COLUMNS)
    assert written and row["read_at"] == written
    assert datetime.strptime(written, "%Y-%m-%d %H:%M:%S")


def test_a_reading_that_names_its_own_time_keeps_it():
    mock_db = MagicMock()
    FloorReadingStore(db=mock_db).put({"image_id": "img-001", "read_at": "2026-10-01 09:30:00"})
    assert _stamp_written(mock_db, FLOOR_READINGS_COLUMNS) == "2026-10-01 09:30:00"

"""The stage step: a reading written, a photo the gate refuses, a database that is down.

Free: the stage reading is arithmetic over answers already bought, so no model is
called. The real gate runs, over stand-in stores.
"""
from unittest.mock import MagicMock

import pytest

from app.core import floor_stage_source, step_stage
from app.core.record_db import RecordDatabaseError
from app.core.steps import StepFailure
from tests.test_floor_stage_source import FakeReadingStore, _row, gate_db


def _job():
    return {"job_id": 9, "step": "stage", "subject": "dh:900000002", "image_id": "img-1",
            "dh_id": 900000002, "source_url": "https://example.invalid/a.jpg",
            "dealer_id": "D1", "post_user": "U1", "state": "running", "attempts": 1, "meta": {"review_subject": ""}}


@pytest.fixture
def marks(monkeypatch):
    seen = []

    class Pipeline:
        def mark(self, image_id, state, **fields):
            seen.append((image_id, state))
            return {}

    monkeypatch.setattr(step_stage, "get_pipeline_store", lambda: Pipeline())
    monkeypatch.setattr("app.core.floor_stage_record.stage_db_enabled", lambda: True)
    return seen


def _use(monkeypatch, **stores):
    real = floor_stage_source.refresh_for_image
    monkeypatch.setattr(step_stage, "refresh_for_image", lambda image_id, **scope: real(image_id, **scope, **stores))


async def test_a_passing_photo_gets_its_reading(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1", fraud="suspected", approved=1, reviewer="head office")])
    keeper = FakeReadingStore()
    scenes = MagicMock()
    scenes.get_many.return_value = {
        "img-1": {"construction_present": True, "construction_stage": "structural_frame"}}
    monkeypatch.setattr("app.core.floor_stage_source.read_floors", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr("app.core.project_floors.read_floors", lambda *a, **k: {}, raising=False)
    _use(monkeypatch, record_db=db, scene_store=scenes, reading_store=keeper,
         visit_db=MagicMock(details_for_urls=MagicMock(return_value={})))

    result = await step_stage.run_stage(_job())

    assert (result.next_step, result.pipeline_state, result.image_id) == (None, "staged", "img-1")
    assert "img-1" in keeper.rows
    assert marks == [("img-1", "staged")]


async def test_a_photo_the_gate_refuses_is_done_without_a_reading(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1")], disapproved=["img-1"])
    keeper = FakeReadingStore()
    _use(monkeypatch, record_db=db, reading_store=keeper)

    result = await step_stage.run_stage(_job())

    assert (result.next_step, result.pipeline_state) == (None, "cleared")
    assert result.note and "\n" not in result.note
    assert keeper.rows == {}
    assert marks == []


async def test_a_database_error_is_retried(monkeypatch, marks):
    def down(image_id, *, subject):
        raise RecordDatabaseError("connection refused")

    monkeypatch.setattr(step_stage, "refresh_for_image", down)

    with pytest.raises(StepFailure):
        await step_stage.run_stage(_job())
    assert marks == []


async def test_an_unreadable_gate_is_retried_and_not_cleared(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1")])
    real_select = db.select.side_effect

    def broken(sql, params=None):
        if "c.left_image_id IN (" in sql:
            raise RecordDatabaseError("connection refused")
        return real_select(sql, params)

    db.select.side_effect = broken
    _use(monkeypatch, record_db=db, reading_store=FakeReadingStore())

    with pytest.raises(StepFailure):
        await step_stage.run_stage(_job())
    assert marks == []


async def test_a_reading_that_cannot_be_written_is_retried(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1", fraud="suspected", approved=1, reviewer="head office")])
    keeper = FakeReadingStore()

    def refuse(record):
        raise RuntimeError("stage database down")

    keeper.put = refuse
    scenes = MagicMock()
    scenes.get_many.return_value = {
        "img-1": {"construction_present": True, "construction_stage": "structural_frame"}}
    monkeypatch.setattr("app.core.floor_stage_source.read_floors", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr("app.core.project_floors.read_floors", lambda *a, **k: {}, raising=False)
    _use(monkeypatch, record_db=db, scene_store=scenes, reading_store=keeper,
         visit_db=MagicMock(details_for_urls=MagicMock(return_value={})))

    with pytest.raises(StepFailure):
        await step_stage.run_stage(_job())
    assert marks == []


async def test_no_stage_database_is_cleared_with_a_note_and_not_retried(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1", fraud="suspected", approved=1, reviewer="head office")])
    scenes = MagicMock()
    scenes.get_many.return_value = {
        "img-1": {"construction_present": True, "construction_stage": "structural_frame"}}
    monkeypatch.setattr("app.core.floor_stage_source.read_floors", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr("app.core.project_floors.read_floors", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr("app.core.floor_stage_record.stage_db_enabled", lambda: False)
    _use(monkeypatch, record_db=db, scene_store=scenes, reading_store=FakeReadingStore(),
         visit_db=MagicMock(details_for_urls=MagicMock(return_value={})))

    result = await step_stage.run_stage(_job())

    assert result.pipeline_state == "cleared"
    assert "no stage database" in result.note
    assert marks == []


async def test_an_unreadable_gate_leaves_an_existing_reading_alone(monkeypatch, marks):
    db = gate_db([_row("img-1", "comp-1")])
    real_select = db.select.side_effect

    def broken(sql, params=None):
        if "c.left_image_id IN (" in sql:
            raise RecordDatabaseError("connection refused")
        return real_select(sql, params)

    db.select.side_effect = broken
    keeper = FakeReadingStore(held=["img-1"])
    _use(monkeypatch, record_db=db, reading_store=keeper)

    with pytest.raises(StepFailure):
        await step_stage.run_stage(_job())
    assert "img-1" in keeper.rows
    assert keeper.deleted == []


async def test_the_reading_is_marked_against_its_visit(monkeypatch):
    """The stage step says which visit it moves, so a copy's reading cannot move
    the row of the visit that filed the photo first. A ruling's stage job names
    its visit in `review_subject`."""
    from app.core.step_stage import _visit_of

    assert _visit_of({"subject": "dh:900000002", "dh_id": 900000002, "meta": {}}) == 900000002
    assert _visit_of({"subject": "review:ab12", "dh_id": None,
                      "meta": {"review_subject": "dh:77"}}) == 77
    assert _visit_of({"subject": "url:https://x/a.jpg", "dh_id": None, "meta": {}}) is None

"""A decision authorizes checked bytes; model unavailability never authorizes them."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.api.v1 import main_api
from app.config import get_settings
from app.core import step_intake
from app.core.costing import Usage
from app.core.image_id import content_id
from app.core.intake_gate import IntakeResult
from app.core.steps import StepFailure
from app.models.schemas import EmbedResult


@pytest.mark.parametrize("rate_limited", [False, True])
async def test_unavailable_door_never_queues_or_embeds(monkeypatch, rate_limited):
    settings = get_settings().model_copy(update={"intake_gate_ingest": True})
    service = SimpleNamespace(_already_held=AsyncMock(return_value=(None, None)),
                              _record_intake=Mock(), ingest_image=AsyncMock())
    queue = Mock()
    monkeypatch.setattr(main_api, "get_job_store", queue)
    monkeypatch.setattr(main_api, "check_intake_once", AsyncMock(return_value=(
        IntakeResult(status="error", message="temporarily unavailable",
                     rate_limited=rate_limited, usage=Usage(vision_input_tokens=5)), False)))
    result = await main_api._ingest_at_the_door(
        service, b"photo", "image/png", None, "https://example.test/a", {}, False, settings)
    assert result.status == "error"
    assert result.rate_limited is rate_limited
    assert result.usage.vision_input_tokens == 5
    queue.assert_not_called()
    service.ingest_image.assert_not_called()


@pytest.fixture
def ingest(monkeypatch):
    service = SimpleNamespace(
        ingest_image=AsyncMock(return_value=EmbedResult(image_id="custom", status="success")),
        record_url=AsyncMock())
    monkeypatch.setattr(step_intake, "validate_image", Mock())
    monkeypatch.setattr(step_intake, "get_pipeline_store", lambda: Mock())
    return service


async def test_changed_payload_fails_before_ingest(monkeypatch, ingest):
    monkeypatch.setattr(step_intake, "fetch_image", AsyncMock(return_value=(b"changed", "image/png")))
    job = {"source_url": "https://example.test/photo", "image_id": content_id(b"checked"),
           "meta": {"door_answered": True}}
    with pytest.raises(StepFailure, match="changed after intake"):
        await step_intake.run_intake(job, service=ingest)
    ingest.ingest_image.assert_not_called()
    ingest.record_url.assert_not_called()


async def test_custom_id_preserved_and_only_matching_hash_skips_gate(monkeypatch, ingest):
    monkeypatch.setattr(step_intake, "fetch_image", AsyncMock(return_value=(b"checked", "image/png")))
    job = {"source_url": "https://example.test/photo", "image_id": "custom",
           "meta": {"door_answered": True, "expected_content_id": content_id(b"checked")}}
    await step_intake.run_intake(job, service=ingest)
    assert ingest.ingest_image.call_args.kwargs["image_id"] == "custom"
    assert ingest.ingest_image.call_args.kwargs["with_intake"] is False
    job["meta"].pop("expected_content_id")
    await step_intake.run_intake(job, service=ingest)
    assert ingest.ingest_image.call_args.kwargs["with_intake"] is None


async def test_stored_original_survives_expired_url(monkeypatch, ingest):
    fetch = AsyncMock(side_effect=AssertionError("expired URL must not be fetched"))
    monkeypatch.setattr(step_intake, "fetch_image", fetch)
    photos = Mock()
    photos.get.return_value = {"served": "original", "content": b"checked", "content_type": "image/png"}
    monkeypatch.setattr("app.core.intake_photo.get_intake_photo_store", lambda: photos)
    job = {"source_url": "https://example.test/expired", "image_id": "custom",
           "meta": {"door_answered": True, "intake_id": "intake-1",
                    "expected_content_id": content_id(b"checked")}}
    await step_intake.run_intake(job, service=ingest)
    assert ingest.ingest_image.call_args.kwargs["image_bytes"] == b"checked"
    fetch.assert_not_called()


async def test_cached_asset_still_queues_each_new_visit(monkeypatch):
    settings = get_settings().model_copy(update={"intake_gate_ingest": True})
    service = SimpleNamespace(_already_held=AsyncMock(return_value=({"id": "asset"}, {})))
    monkeypatch.setattr(main_api, "check_intake_once", AsyncMock(return_value=(
        IntakeResult(status="ok", verdict="accept"), True)))
    monkeypatch.setattr(main_api, "_stored_intake_id", lambda _: "")
    jobs = Mock()
    jobs.add.return_value = {"state": "waiting"}
    monkeypatch.setattr(main_api, "get_job_store", lambda: jobs)
    for visit in (1, 2):
        result = await main_api._ingest_at_the_door(
            service, b"same", "image/png", None, "https://example.test/same",
            {"dh_id": visit}, False, settings)
        assert result.status == "queued"
    assert [call.kwargs["subject"] for call in jobs.add.call_args_list] == ["dh:1", "dh:2"]

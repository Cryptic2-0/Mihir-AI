"""Gate failures and blocking stores, exercised without a configured database."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import intake_reuse
from app.core.costing import Usage
from app.core.gemini_client import GeminiAPIError
from app.core.image_id import content_id
from app.core.intake_gate import IntakeResult
from app.services import embedding_service
from tests.conftest import make_image


@pytest.fixture
def isolated_service(monkeypatch, fake_gemini, fake_store, fake_vision):
    service = embedding_service.EmbeddingService(
        gemini_client=fake_gemini, vector_store=fake_store, vision_client=fake_vision,
    )
    service.settings = service.settings.model_copy(update={
        "intake_enabled": True, "intake_gate_ingest": True, "intake_local_gate": False,
        "intake_log_enabled": False, "intake_reuse_checks": True,
        "scene_analysis_enabled": True, "scene_log_enabled": False,
        "pipeline_state_enabled": False, "near_copy_enabled": False,
        "tamper_check_enabled": False, "upright_enabled": False,
        "quality_gate_enabled": False,
    })
    monkeypatch.setattr(service, "_release", lambda image_id: None)
    monkeypatch.setattr(intake_reuse, "last_check", lambda *args, **kwargs: None)
    return service


@pytest.mark.anyio
@pytest.mark.parametrize("probe_first", [False, True])
@pytest.mark.parametrize("status_code", [429, 503])
async def test_gate_error_and_retry_never_admit_or_run_tamper(
    isolated_service, fake_gemini, fake_vision, monkeypatch, probe_first, status_code,
):
    service = isolated_service
    service.settings.ingest_probe_before_gate = probe_first
    calls = []

    async def fail(*args, **kwargs):
        calls.append(True)
        raise GeminiAPIError(
            "gate unavailable", status_code=status_code,
            usage={"promptTokenCount": 11, "candidatesTokenCount": 7},
        )

    monkeypatch.setattr("app.core.intake_gate.get_intake_client", lambda: SimpleNamespace(check_image=fail))
    tamper = AsyncMock(return_value=(None, Usage(estimated=False)))
    monkeypatch.setattr(service, "_tamper", tamper)
    image = make_image()
    results = [await service.ingest_image(
        image, "image/png", with_intake=True, metadata={"intake_verdict": "accept"},
    ) for _ in range(2)]
    assert len(calls) == 2, "each failed admission is retried once, even with a cached vector"
    for result in results:
        assert result.status == "error"
        assert result.rate_limited is (status_code == 429)
        assert result.embedded is False
        assert result.tamper is None
        assert result.usage.vision_input_tokens >= 11
        assert result.usage.vision_output_tokens >= 7
    assert not tamper.await_count
    assert len(fake_gemini.image_calls) == int(probe_first)
    if probe_first:
        assert service.store.get(content_id(image)).get("intake_verdict") is None
        assert results[0].usage.image_embed_tokens == 258
        assert results[1].usage.image_embed_tokens == 0
        assert len(fake_vision.calls) == 1
        assert results[1].usage.vision_input_tokens == 11
        assert results[1].usage.vision_output_tokens == 7
    else:
        assert not service.store.records
        assert not fake_vision.calls


@pytest.mark.anyio
@pytest.mark.parametrize("probe_first", [False, True])
async def test_a_preexisting_ungated_vector_requires_a_successful_gate(
    isolated_service, fake_gemini, monkeypatch, probe_first,
):
    service = isolated_service
    service.settings.ingest_probe_before_gate = probe_first
    image = make_image()
    image_id = content_id(image)
    service.store.upsert([image_id], [[0.2, 0.3]], [{"dimensions": 2, "scene_status": "success"}])
    check = AsyncMock(return_value=IntakeResult(status="error", message="unavailable"))
    monkeypatch.setattr(intake_reuse, "check_intake", check)
    result = await service.ingest_image(image, "image/png", with_intake=True)
    assert result.status == "error" and not result.reused
    assert check.await_count == 1
    assert not fake_gemini.image_calls


@pytest.mark.anyio
@pytest.mark.parametrize("probe_first", [False, True])
async def test_successful_gate_is_reused_without_another_model_call(isolated_service, monkeypatch, probe_first):
    service = isolated_service
    service.settings.ingest_probe_before_gate = probe_first
    check = AsyncMock(return_value=IntakeResult(status="ok", verdict="accept"))
    monkeypatch.setattr(intake_reuse, "check_intake", check)
    first = await service.ingest_image(make_image(), "image/png")
    second = await service.ingest_image(make_image(), "image/png")
    assert first.status == second.status == "success"
    assert second.reused and check.await_count == 1


@pytest.mark.anyio
async def test_release_still_bypasses_the_gate(isolated_service, monkeypatch):
    service = isolated_service
    monkeypatch.setattr(service, "_release", lambda image_id: {"intake_id": "released"})
    check = AsyncMock(side_effect=AssertionError("released photos must not be checked"))
    monkeypatch.setattr(intake_reuse, "check_intake", check)
    result = await service.ingest_image(make_image(), "image/png")
    assert result.status == "success"
    assert check.await_count == 0


async def with_heartbeat(operation):
    ticks = []

    async def beat():
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.005)

    task = asyncio.create_task(beat())
    await asyncio.sleep(0)
    try:
        result = await operation
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return result, ticks


@pytest.mark.anyio
async def test_slow_intake_history_does_not_stop_heartbeat(monkeypatch, isolated_service):
    main_thread = threading.get_ident()
    threads = []

    def history(image_id):
        threads.append(threading.get_ident())
        time.sleep(0.08)
        return [{"status": "ok", "verdict": "accept"}]

    # Exercise last_check itself, including the store.history call.
    monkeypatch.setattr(intake_reuse, "last_check", _real_last_check)
    check = AsyncMock(side_effect=AssertionError("stored acceptance should be reused"))
    monkeypatch.setattr(intake_reuse, "check_intake", check)
    result, ticks = await with_heartbeat(intake_reuse.check_intake_once(
        make_image(), "image/png", isolated_service.settings, store=SimpleNamespace(history=history),
    ))
    assert result[1] is True and result[0].verdict == "accept"
    assert len(ticks) >= 4
    assert threads and all(thread != main_thread for thread in threads)


@pytest.mark.anyio
@pytest.mark.parametrize("probe_first", [False, True])
async def test_slow_ingestion_stores_and_factories_stay_off_loop(
    isolated_service, monkeypatch, probe_first,
):
    service = isolated_service
    service.settings = service.settings.model_copy(update={
        "ingest_probe_before_gate": probe_first, "intake_log_enabled": True,
        "intake_photo_enabled": True, "pipeline_state_enabled": True,
        "scene_log_enabled": True, "url_log_enabled": True,
    })
    main_thread = threading.get_ident()
    calls = []

    def slow(name, result):
        def run(*args, **kwargs):
            calls.append((name, threading.get_ident()))
            time.sleep(0.025)
            return result
        return run

    # Exercise the real release/history/record helpers and their lazy factories.
    monkeypatch.setattr(service, "_release", embedding_service.EmbeddingService._release.__get__(service))
    monkeypatch.setattr(intake_reuse, "last_check", _real_last_check)
    records = SimpleNamespace(history=slow("history", []), put=slow("intake_put", "intake-id"))
    monkeypatch.setattr(intake_reuse, "get_intake_record_store", slow("intake_factory", records))
    monkeypatch.setattr(embedding_service, "get_intake_record_store", slow("record_factory", records))
    challenge = SimpleNamespace(db=SimpleNamespace(select_one=slow("release", None)))
    monkeypatch.setattr(intake_reuse, "get_intake_challenge_store", slow("release_factory", challenge))
    visits = SimpleNamespace(details_for_urls=slow("crm", {}))
    monkeypatch.setattr("app.core.visit_db.get_visit_db", slow("crm_factory", visits))
    photo = SimpleNamespace(put=slow("photo_put", None))
    monkeypatch.setattr("app.core.intake_photo.get_intake_photo_store", slow("photo_factory", photo))
    scene = SimpleNamespace(put=slow("scene_put", None), get=slow("scene_get", None))
    monkeypatch.setattr(embedding_service, "get_scene_record_store", slow("scene_factory", scene))
    urls = SimpleNamespace(put=slow("url_put", None))
    monkeypatch.setattr(embedding_service, "get_url_record_store", slow("url_factory", urls))
    pipeline = SimpleNamespace(get=slow("pipeline_get", None), mark=slow("pipeline_mark", None))
    monkeypatch.setattr(embedding_service, "get_pipeline_store", slow("pipeline_factory", pipeline))
    monkeypatch.setattr(intake_reuse, "check_intake", AsyncMock(return_value=IntakeResult(status="ok", verdict="accept")))
    for name in ("get", "upsert"):
        original = getattr(service.store, name)

        def store_call(*args, _name=name, _original=original, **kwargs):
            slow("vector_" + _name, None)()
            return _original(*args, **kwargs)

        monkeypatch.setattr(service.store, name, store_call)

    async def ingest_and_record():
        result = await service.ingest_image(
            make_image(), "image/png", metadata={"source_url": "https://photos.example/image"},
        )
        await service.record_url("https://photos.example/image", result)
        return result

    result, ticks = await with_heartbeat(ingest_and_record())
    assert result.status == "success"
    assert len(ticks) >= 8
    assert calls and all(thread != main_thread for _, thread in calls), calls
    names = [name for name, _ in calls]
    for required in ("release_factory", "release", "history", "crm", "intake_put", "photo_put", "scene_factory", "scene_put", "vector_get", "vector_upsert", "url_factory", "url_put"):
        assert required in names
    assert names.index("history") < names.index("intake_put") < names.index("photo_put")
    assert names.count("crm") == 1 and names.count("release") == 1
    if probe_first:
        assert "pipeline_factory" in names and "pipeline_mark" in names


_real_last_check = intake_reuse.last_check


@pytest.mark.anyio
@pytest.mark.parametrize("scene_log", [False, True])
async def test_cached_outage_retries_only_intake_then_returns_original_scene(
    isolated_service, fake_gemini, fake_vision, monkeypatch, scene_log,
):
    service = isolated_service
    service.settings.ingest_probe_before_gate = True
    service.settings.scene_log_enabled = scene_log
    service.settings.pipeline_state_enabled = True
    rows = {}
    service._records = SimpleNamespace(
        get=lambda image_id: rows.get(image_id),
        put=lambda row: rows.update({row["image_id"]: dict(row)}),
    )
    states = {}

    async def mark(image_id, state, **fields):
        states[image_id] = state

    monkeypatch.setattr(service, "_mark", mark)
    monkeypatch.setattr(service, "_pipeline_row", AsyncMock(return_value=None))
    check = AsyncMock(side_effect=[
        IntakeResult(status="error", rate_limited=True, message="429", usage=Usage(vision_input_tokens=11, estimated=False)),
        IntakeResult(status="error", message="503", usage=Usage(vision_input_tokens=13, estimated=False)),
        IntakeResult(status="ok", verdict="accept", usage=Usage(vision_input_tokens=17, vision_output_tokens=5, estimated=False)),
    ])
    monkeypatch.setattr(intake_reuse, "check_intake", check)
    image = make_image()
    custom_id = "custom-photo-id"
    results = [await service.ingest_image(image, "image/png", image_id=custom_id) for _ in range(3)]
    assert [result.status for result in results] == ["error", "error", "success"]
    assert [result.rate_limited for result in results] == [True, False, False]
    assert all(result.image_id == custom_id for result in results)
    assert check.await_count == 3
    assert len(fake_gemini.image_calls) == len(fake_vision.calls) == 1
    accepted = results[-1]
    assert accepted.reused and not accepted.embedded
    assert accepted.scene.status == "reused"
    assert accepted.scene.summary == fake_vision.scene.summary
    assert accepted.scene.scene == fake_vision.scene.scene
    assert accepted.scene.materials == fake_vision.scene.materials
    assert accepted.scene.recorded is scene_log
    assert accepted.usage.total_tokens == 22
    assert accepted.usage.image_embed_tokens == 0
    assert accepted.usage.estimated is False
    assert results[1].usage.total_tokens == 13
    assert content_id(image) in states and custom_id not in states
    expected_total = sum(result.usage.total_tokens for result in results)
    held = service.store.get(custom_id)
    assert held["total_tokens"] == expected_total
    assert held["image_embed_tokens"] == 258
    assert held["intake_verdict"] == "accept"
    if scene_log:
        assert rows[custom_id]["total_tokens"] == expected_total
        assert rows[custom_id]["image_embed_tokens"] == 258
        assert rows[custom_id]["summary"] == fake_vision.scene.summary
    again = await service.ingest_image(image, "image/png", image_id=custom_id)
    assert again.status == "success" and again.reused
    assert again.usage.total_tokens == 0
    assert check.await_count == 3

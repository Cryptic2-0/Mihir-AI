"""The intake step. The paid behaviour is proved live (tests_live/test_intake_live.py)."""
import asyncio

import pytest

from app.config import get_settings
from app.core import step_intake
from app.core.image_fetch import ImageFetchError
from app.core.steps import RateLimited, StepFailure


class _Service:
    def __init__(self):
        self.calls = []
        self.recorded = []

    async def record_url(self, *args, **kwargs):
        self.recorded.append(args)

    async def ingest_image(self, **kwargs):
        self.calls.append(kwargs)
        raise AssertionError("ingest_image must not be reached")


def test_dead_link_fails_without_spending(monkeypatch):
    # The download is what answers 404; injecting that failure at the fetch seam
    # needs no network and is exactly what fetch_image raises for a 404.
    async def dead(url):
        raise ImageFetchError("the link answered 404")

    monkeypatch.setattr(step_intake, "fetch_image", dead)
    service = _Service()
    job = {"source_url": "https://example.test/gone.jpg", "dh_id": 1, "dealer_id": "d",
           "post_user": "u", "meta": {}}
    with pytest.raises(StepFailure, match="photo could not be downloaded"):
        asyncio.run(step_intake.run_intake(job, service=service))
    assert service.calls == []
    assert service.recorded == []  # a failed download writes no image_urls row


# --- the ingest outcomes, with a stand-in service ---------------------------

from app.models.schemas import EmbedResult, IntakeSummary, UsageReport  # noqa: E402


class _Ingest:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.recorded = []

    async def ingest_image(self, **kwargs):
        self.calls.append(kwargs)
        return self.result

    async def record_url(self, link, result=None, **kwargs):
        self.recorded.append((link, result))


JOB = {"source_url": "https://example.test/a.jpg", "dh_id": 5, "dealer_id": "d",
       "post_user": "u", "meta": {"visit_date": "2026-10-01", "source": "feeder"}}


@pytest.fixture
def live_photo(monkeypatch):
    async def fetch(url):
        return b"bytes", "image/jpeg"

    marks = []

    class Store:
        def mark(self, image_id, state, **fields):
            marks.append((image_id, state, fields))

    monkeypatch.setattr(step_intake, "fetch_image", fetch)
    monkeypatch.setattr(step_intake, "validate_image", lambda data: None)
    monkeypatch.setattr(step_intake, "get_pipeline_store", lambda: Store())
    return marks


def _run(service, job=JOB):
    return asyncio.run(step_intake.run_intake(job, service=service))


def test_an_ingest_error_is_a_failure_and_is_logged(live_photo):
    service = _Ingest(EmbedResult(image_id="img-1", status="error", message="gemini down"))
    with pytest.raises(StepFailure, match="gemini down"):
        _run(service)
    assert service.recorded == [(JOB["source_url"], service.result)]


def test_an_ingest_error_after_paid_calls_carries_what_they_cost(live_photo):
    # The probe, the door and the upright check are billed before the embed fails.
    service = _Ingest(EmbedResult(image_id="img-1", status="error", message="upsert failed",
                                  usage=UsageReport(cost_usd=0.0021)))
    with pytest.raises(StepFailure) as raised:
        _run(service)
    assert raised.value.cost_usd == 0.0021


def test_a_rate_limited_ingest_waits_without_an_attempt_and_keeps_its_cost(live_photo):
    service = _Ingest(EmbedResult(image_id="img-1", status="error", rate_limited=True,
                                  message="Gemini API returned 429 for model 'x'",
                                  usage=UsageReport(cost_usd=0.0019)))
    with pytest.raises(RateLimited) as raised:
        _run(service)
    assert raised.value.wait_s == 60.0
    assert raised.value.cost_usd == 0.0019


def test_a_failed_intake_job_records_what_the_failed_run_spent(live_photo, record_tables):
    """The daily cap reads `cost_usd` off the job, failed attempts included."""
    from app.core.job_store import JobStore
    from app.core.queue_worker import QueueWorker

    class On:
        def enabled(self, step):
            return True

        def cap_inr(self, step):
            return None

    store = JobStore(db=record_tables)
    job = store.add("intake", subject="dh:5", dh_id=5, source_url=JOB["source_url"],
                    dealer_id="d", post_user="u", meta=JOB["meta"])
    service = _Ingest(EmbedResult(image_id="img-1", status="error", message="embed failed",
                                  usage=UsageReport(cost_usd=0.0021)))
    worker = QueueWorker("intake", lambda one: step_intake.run_intake(one, service=service),
                         store=store, switches=On(), settings=get_settings(),
                         boundary=lambda: "2000-01-01 00:00:00")

    assert asyncio.run(worker.tick()) == "retry"
    assert store.get(job["job_id"])["cost_usd"] == pytest.approx(0.0021)


def test_a_local_rejection_is_rejected_local(live_photo):
    result = EmbedResult(image_id="img-1", status="refused", message="blurry",
                         intake=IntakeSummary(stage="local"), usage=UsageReport(cost_usd=0.0))
    service = _Ingest(result)
    out = _run(service)
    assert (out.next_step, out.pipeline_state) == (None, "rejected_local")
    assert len(service.recorded) == 1


def test_a_door_refusal_is_held(live_photo):
    result = EmbedResult(image_id="img-1", status="refused", message="selfie",
                         intake=IntakeSummary(stage="model"), usage=UsageReport(cost_usd=0.001))
    service = _Ingest(result)
    out = _run(service)
    assert (out.next_step, out.pipeline_state, out.cost_usd) == (None, "held", 0.001)
    assert len(service.recorded) == 1


def test_an_answered_door_is_not_asked_again(live_photo):
    service = _Ingest(EmbedResult(image_id="img-1", status="success"))
    from app.core.image_id import content_id
    _run(service, {**JOB, "meta": {"door_answered": True,
                                  "expected_content_id": content_id(b"bytes")}})
    assert service.calls[0]["with_intake"] is False
    _run(service)
    # None, not True: INTAKE_GATE_INGEST decides, as it did for the watcher.
    assert service.calls[1]["with_intake"] is None


def test_the_photo_is_marked_by_the_id_ingest_filed_it_under_off_the_loop(
        live_photo, monkeypatch):
    import threading

    threads = []
    loop_thread = threading.get_ident()
    service = _Ingest(EmbedResult(image_id="img-filed", status="success"))

    class Store:
        def mark(self, image_id, state, **fields):
            threads.append(threading.get_ident())
            live_photo.append((image_id, state, fields))

    monkeypatch.setattr(step_intake, "get_pipeline_store", lambda: Store())
    _run(service)

    (image_id, state, _), = live_photo
    assert (image_id, state) == ("img-filed", "queued_fraud")
    assert threads and loop_thread not in threads


def test_success_marks_queued_fraud_and_goes_to_verdict(live_photo):
    service = _Ingest(EmbedResult(image_id="img-1", status="success",
                                  usage=UsageReport(cost_usd=0.0028)))
    out = _run(service)
    assert (out.next_step, out.pipeline_state, out.image_id) == ("verdict", "queued_fraud", "img-1")
    assert out.cost_usd == 0.0028
    (_, state, fields), = live_photo
    assert state == "queued_fraud" and fields["dh_id"] == 5 and fields["dealer_id"] == "d"
    assert service.recorded == [(JOB["source_url"], service.result)]
    assert service.calls[0]["metadata"]["content_sha256"]

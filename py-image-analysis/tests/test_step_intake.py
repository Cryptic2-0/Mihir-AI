"""The intake step. The paid behaviour is proved live (tests_live/test_intake_live.py)."""
import asyncio

import pytest

from app.core import step_intake
from app.core.image_fetch import ImageFetchError
from app.core.steps import StepFailure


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
    _run(service, {**JOB, "meta": {"door_answered": True}})
    assert service.calls[0]["with_intake"] is False
    _run(service)
    assert service.calls[1]["with_intake"] is True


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

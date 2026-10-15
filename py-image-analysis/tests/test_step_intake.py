"""The intake step. The paid behaviour is proved live (tests_live/test_intake_live.py)."""
import asyncio

import pytest

from app.core import step_intake
from app.core.image_fetch import ImageFetchError
from app.core.steps import StepFailure


class _Service:
    def __init__(self):
        self.calls = []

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

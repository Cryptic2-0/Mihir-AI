"""Tests for the database-driven ingest driver.

The driver's own logic is the budget guard and the per-image error handling;
everything else it does is `EmbeddingService.ingest_image`, which is tested
elsewhere. So that is what is covered here, plus the one thing a spend ceiling
has to get right: reserving the worst case *before* dispatching, because a call
in flight cannot be recalled.
"""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import get_settings  # noqa: E402
from app.core.costing import IMAGE_EMBED_TOKENS, Usage  # noqa: E402
from app.core.uploads import UploadValidationError  # noqa: E402
from app.models.schemas import EmbedResult, UsageReport  # noqa: E402

import ingest_from_db  # noqa: E402
from ingest_from_db import (  # noqa: E402
    EST_VISION_INPUT_TOKENS,
    Budget,
    _usage_from_result,
    ingest_one,
    parse_args,
)


def priced_settings(**overrides):
    base = {
        # The prices below are Gemini's, so the vision model is pinned to a Gemini
        # one: the default is Claude now, which is priced apart.
        "gemini_vision_model": "gemini-2.5-flash",
        "price_vision_input_per_m": 0.30,
        "price_vision_output_per_m": 2.50,
        "price_embed_per_m": 0.45,
        "scene_max_output_tokens": 2000,
        "scene_retry_temperatures": "0.5",
    }
    base.update(overrides)
    return get_settings().model_copy(update=base)


# --- the budget guard ----------------------------------------------------------


def test_worst_case_counts_every_rung_of_the_retry_ladder():
    """A truncated answer is billed in full and then asked again."""
    settings = priced_settings(scene_retry_temperatures="0.5")
    two_rungs = Budget(1.0, settings).worst_case_image

    settings_one = priced_settings(scene_retry_temperatures="")
    one_rung = Budget(1.0, settings_one).worst_case_image

    vision_only = (
        EST_VISION_INPUT_TOKENS * 0.30 + 2000 * 2.50
    ) / 1_000_000.0
    assert two_rungs - one_rung == pytest.approx(vision_only)


def test_worst_case_prices_the_output_cap_not_the_average():
    settings = priced_settings(scene_retry_temperatures="")
    expected = (
        EST_VISION_INPUT_TOKENS * 0.30
        + 2000 * 2.50
        + IMAGE_EMBED_TOKENS * 0.45
    ) / 1_000_000.0
    assert Budget(1.0, settings).worst_case_image == pytest.approx(expected)


def test_the_guard_reserves_before_dispatch_rather_than_checking_after():
    settings = priced_settings()
    budget = Budget(0.0, settings)
    budget.max_cost = budget.worst_case_image * 1.5

    assert budget.can_afford_one_more()
    budget.record(Usage(vision_input_tokens=2223, vision_output_tokens=632))
    # Still well under the ceiling on what has been *spent* -- a check made
    # after the fact would wave several more images through.
    assert budget.spent < budget.max_cost / 2
    assert budget.can_afford_one_more()

    budget.record(Usage(vision_input_tokens=2223, vision_output_tokens=2000))
    assert budget.spent < budget.max_cost      # the ceiling is not breached...
    assert not budget.can_afford_one_more()    # ...but one more image could breach it


def test_images_in_flight_are_reserved_so_concurrency_cannot_overrun_the_ceiling():
    """Five workers admitted at once must not all pass on the same headroom."""
    settings = priced_settings()
    budget = Budget(0.0, settings)
    budget.max_cost = budget.worst_case_image * 3

    # Three dispatch; the fourth is refused even though nothing has been spent.
    assert [budget.reserve() for _ in range(4)] == [True, True, True, False]
    assert budget.spent == 0.0
    assert budget.committed == pytest.approx(budget.worst_case_image * 3)


def test_a_reservation_is_replaced_by_what_was_actually_spent():
    settings = priced_settings()
    budget = Budget(0.0, settings)
    budget.max_cost = budget.worst_case_image * 2.5

    assert budget.reserve()
    assert budget.reserve()
    # Two reservations leave less than a third one's worth of headroom.
    assert not budget.reserve()

    # A real answer costs a fraction of its reservation, so giving the
    # reservation back and booking the actual spend frees room for another.
    budget.record(Usage(vision_input_tokens=2223, vision_output_tokens=632))
    assert budget.spent < budget.worst_case_image
    assert budget.reserve()


def test_a_released_reservation_does_not_leak():
    budget = Budget(1.0, priced_settings())
    assert budget.reserve()
    budget.release()
    assert budget.committed == 0.0
    # Releasing more than was reserved cannot drive it negative.
    budget.release()
    assert budget.committed == 0.0


def test_a_zero_ceiling_means_no_ceiling():
    budget = Budget(0.0, priced_settings())
    for _ in range(1000):
        budget.record(Usage(vision_input_tokens=100_000, vision_output_tokens=100_000))
    assert budget.can_afford_one_more()


def test_spend_is_summed_across_images():
    budget = Budget(1.0, priced_settings())
    budget.record(Usage(vision_input_tokens=1000))
    budget.record(Usage(vision_input_tokens=1000))
    assert budget.images == 2
    assert budget.spent == pytest.approx(2000 * 0.30 / 1_000_000.0)


# --- one image through the driver -----------------------------------------------


class FakeService:
    """Stands in for EmbeddingService: records what it was asked to do."""

    def __init__(self, result=None, settings=None):
        self.settings = settings or priced_settings()
        self.result = result
        self.ingested = []
        self.url_records = []

    async def ingest_image(self, image_bytes, mime_type, image_id=None, metadata=None):
        self.ingested.append({
            "bytes": image_bytes, "mime_type": mime_type, "image_id": image_id,
            "metadata": metadata,
        })
        return self.result

    async def record_url(self, source_url, result=None, message=None, size_bytes=0,
                         mime_type=None, metadata=None):
        self.url_records.append({
            "url": source_url, "result": result, "message": message,
            "size_bytes": size_bytes, "metadata": metadata,
        })


def success_result(image_id="img-1") -> EmbedResult:
    return EmbedResult(
        image_id=image_id,
        status="success",
        dimensions=3072,
        usage=UsageReport(
            vision_input_tokens=2223, vision_output_tokens=632, vision_thought_tokens=0,
            image_embed_tokens=258, estimated=True,
        ),
    )


@pytest.fixture
def fetches_ok(monkeypatch):
    async def fetch(url):
        return b"\x89PNG-not-really", "image/png"

    monkeypatch.setattr(ingest_from_db, "fetch_image", fetch)
    monkeypatch.setattr(ingest_from_db, "validate_image", lambda _b: None)


def test_a_good_link_is_ingested_under_a_content_hash(fetches_ok):
    service = FakeService(result=success_result())
    row = asyncio.run(ingest_one(service, 1, "https://example.invalid/a.png", "run-1"))

    assert row.status == "success"
    assert row.image_id == "img-1"
    # image_id None means ingest_image hashes the bytes, so the same photograph
    # arriving on two links becomes one vector.
    assert service.ingested[0]["image_id"] is None
    assert service.ingested[0]["metadata"]["source_url"] == "https://example.invalid/a.png"
    assert service.ingested[0]["metadata"]["ingest_run"] == "run-1"


def test_the_url_is_logged_on_success_with_the_bytes_it_fetched(fetches_ok):
    service = FakeService(result=success_result())
    asyncio.run(ingest_one(service, 1, "https://example.invalid/a.png", "run-1"))

    record = service.url_records[0]
    assert record["url"] == "https://example.invalid/a.png"
    assert record["size_bytes"] == len(b"\x89PNG-not-really")
    assert record["metadata"]["content_sha256"]


def test_a_dead_link_is_logged_and_never_reaches_a_model(monkeypatch):
    async def fetch(url):
        raise UploadValidationError("HTTP 404 fetching the image")

    monkeypatch.setattr(ingest_from_db, "fetch_image", fetch)
    service = FakeService(result=success_result())

    row = asyncio.run(ingest_one(service, 3, "https://example.invalid/gone.png", "run-1"))

    assert row.status == "error"
    assert "404" in row.message
    assert row.usage.total_tokens == 0
    assert service.ingested == []          # no Gemini call was made
    assert service.url_records[0]["message"] == "HTTP 404 fetching the image"


def test_an_image_that_fails_downstream_still_carries_what_it_spent(fetches_ok):
    """ingest_image never raises; it returns an error result with its usage."""
    failed = EmbedResult(
        image_id="img-2", status="error", message="The vector store rejected the vector",
        usage=UsageReport(vision_input_tokens=2223, vision_output_tokens=2000, estimated=False),
    )
    service = FakeService(result=failed)
    row = asyncio.run(ingest_one(service, 1, "https://example.invalid/a.png", "run-1"))

    assert row.status == "error"
    assert row.usage.vision_output_tokens == 2000




def test_an_unexpected_exception_becomes_an_error_row_not_a_dead_run(monkeypatch):
    """One malformed link out of 2.5 million must not take the run with it."""
    async def fetch(url):
        # Real: a hostname too long for IDNA raises UnicodeError, which is a
        # ValueError and not an UploadValidationError.
        raise UnicodeError("label empty or too long")

    monkeypatch.setattr(ingest_from_db, "fetch_image", fetch)
    service = FakeService(result=success_result())

    row = asyncio.run(ingest_one(service, 7, "https://" + "a" * 300 + ".example.com/x.png", "run-1"))

    assert row.status == "error"
    assert "UnicodeError" in row.message
    assert row.index == 7


def test_every_record_of_an_image_carries_the_run_it_belongs_to(fetches_ok):
    """The vector, the URL log and the failure path all get the same dict."""
    service = FakeService(result=success_result())
    asyncio.run(ingest_one(service, 1, "https://example.invalid/a.png", "run-7"))

    vector_meta = service.ingested[0]["metadata"]
    log_meta = service.url_records[0]["metadata"]
    for key in ("source_url", "ingest_run", "source"):
        assert vector_meta[key] == log_meta[key]
    assert log_meta["ingest_run"] == "run-7"


def test_a_dead_link_is_still_attributed_to_its_run(monkeypatch):
    async def fetch(url):
        raise UploadValidationError("HTTP 404 fetching the image")

    monkeypatch.setattr(ingest_from_db, "fetch_image", fetch)
    service = FakeService(result=success_result())
    asyncio.run(ingest_one(service, 1, "https://example.invalid/gone.png", "run-7"))

    # "Which links failed in run 7" is the question the log exists to answer.
    assert service.url_records[0]["metadata"]["ingest_run"] == "run-7"
    assert service.url_records[0]["metadata"]["source"] == "visit_db"


def test_usage_from_a_result_without_one_is_zero_and_not_an_estimate():
    bare = EmbedResult(image_id="img-1", status="success", usage=None)
    assert _usage_from_result(bare) == Usage(estimated=False)


def test_usage_from_a_result_keeps_every_line_so_a_claude_run_is_not_free():
    """The ceiling and the per-row cost read this, so a dropped line is spend that never trips it."""
    settings = priced_settings(price_claude_input_per_m=0.10, price_claude_output_per_m=0.50,
                               price_tamper_input_per_m=0.25, price_tamper_output_per_m=1.50)
    report = UsageReport(
        vision_input_tokens=1_000_000, vision_output_tokens=1_000_000,
        image_embed_tokens=IMAGE_EMBED_TOKENS,
        tamper_input_tokens=1_000_000, tamper_output_tokens=1_000_000,
        claude_input_tokens=1_000_000, claude_output_tokens=1_000_000,
        estimated=False,
    )
    usage = _usage_from_result(EmbedResult(image_id="img-1", status="success", usage=report))

    assert (usage.claude_input_tokens, usage.claude_output_tokens) == (1_000_000, 1_000_000)
    assert (usage.tamper_input_tokens, usage.tamper_output_tokens) == (1_000_000, 1_000_000)
    assert usage.cost_usd(settings) == pytest.approx(
        0.30 + 2.50 + 258 * 0.45 / 1_000_000 + 0.25 + 1.50 + 0.10 + 0.50
    )


def test_a_claude_only_result_trips_the_spend_ceiling():
    settings = priced_settings(price_claude_input_per_m=0.10, price_claude_output_per_m=0.50)
    report = UsageReport(claude_input_tokens=1_000_000, claude_output_tokens=1_000_000,
                         estimated=False)
    budget = Budget(0.50, settings)

    assert budget.reserve() is True
    budget.record(_usage_from_result(EmbedResult(image_id="img-1", status="success", usage=report)))

    # $0.60 spent against a $0.50 ceiling: nothing more is admitted.
    assert budget.spent == pytest.approx(0.60)
    assert budget.can_afford_one_more() is False


# --- the command line ------------------------------------------------------------


def test_the_defaults_are_twenty_images_under_a_fifty_cent_ceiling():
    args = parse_args([])
    assert args.limit == 20
    assert args.max_cost == 0.50
    assert args.reset is False
    assert args.dry_run is False


def test_reset_and_yes_are_separate_flags():
    """--reset alone still asks; the confirmation is not implied by asking for one."""
    assert parse_args(["--reset"]).yes is False
    assert parse_args(["--reset", "--yes"]).yes is True

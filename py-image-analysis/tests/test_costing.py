"""Tests for token accounting and the dollar figure derived from it."""
import pytest

from app.config import get_settings
from app.core import costing
from app.core.costing import IMAGE_EMBED_TOKENS, Usage

from tests.conftest import ingest, make_image


def test_total_tokens_is_the_sum_of_every_call():
    usage = Usage(
        vision_input_tokens=803,
        vision_output_tokens=107,
        vision_thought_tokens=12,
        image_embed_tokens=258,
    )
    assert usage.total_tokens == 1180


def test_cost_prices_input_output_and_embedding_at_their_own_rates():
    settings = get_settings().model_copy(update={
        "price_vision_input_per_m": 0.30,
        "price_vision_output_per_m": 2.50,
        "price_embed_per_m": 0.15,
    })
    usage = Usage(
        vision_input_tokens=800, vision_output_tokens=100, image_embed_tokens=258
    )
    expected = (800 * 0.30 + 100 * 2.50 + 258 * 0.15) / 1_000_000
    assert usage.cost_usd(settings) == pytest.approx(expected)


def test_thought_tokens_bill_at_the_output_rate():
    """The line that quietly triples a bill, so it is worth pinning down."""
    settings = get_settings().model_copy(update={
        "price_vision_input_per_m": 0.30, "price_vision_output_per_m": 2.50,
    })
    thinking = Usage(vision_thought_tokens=1000).cost_usd(settings)
    answering = Usage(vision_output_tokens=1000).cost_usd(settings)
    assert thinking == answering == pytest.approx(0.0025)


def test_usages_add_up():
    total = costing.total([
        Usage(vision_input_tokens=800, image_embed_tokens=258),
        Usage(vision_input_tokens=810, image_embed_tokens=258),
    ])
    assert total.vision_input_tokens == 1610
    assert total.image_embed_tokens == 516


def test_an_empty_batch_costs_nothing():
    assert costing.total([]).total_tokens == 0


def test_usage_is_flagged_estimated_because_embedcontent_reports_none():
    """embedContent returns the vector and no usageMetadata. Say so."""
    usage = costing.from_scene(None) + Usage(image_embed_tokens=IMAGE_EMBED_TOKENS)
    assert usage.estimated is True


def test_from_scene_reads_the_probes_reported_usage(fake_vision):
    usage = costing.from_scene(fake_vision.scene)
    assert usage.vision_input_tokens == 803
    assert usage.vision_output_tokens == 107
    # promptTokenCount already includes the image; counting it again here would
    # double-bill every ingest.
    assert usage.image_embed_tokens == 0


# --- through the API --------------------------------------------------------


def test_an_ingest_reports_what_it_spent(client):
    usage = ingest(client, make_image(), image_id="cost-1")["usage"]

    assert usage["vision_input_tokens"] == 803
    assert usage["vision_output_tokens"] == 107
    # The image is the only thing embedded, so this is the whole of the embed
    # line -- there is no second `embedContent` call on the scene description.
    assert usage["image_embed_tokens"] == IMAGE_EMBED_TOKENS
    assert "scene_embed_tokens" not in usage
    assert usage["total_tokens"] == sum(
        usage[key] for key in (
            "vision_input_tokens", "vision_output_tokens", "vision_thought_tokens",
            "image_embed_tokens",
        )
    )
    assert usage["cost_usd"] > 0


def test_a_batch_reports_the_sum_of_its_images(client):
    response = client.post(
        "/api/v1/images/batch",
        files=[
            ("files", ("a.png", make_image(colour=(10, 20, 30)), "image/png")),
            ("files", ("b.png", make_image(colour=(40, 50, 60)), "image/png")),
        ],
    )
    body = response.json()
    per_image = [result["usage"]["total_tokens"] for result in body["results"]]
    assert body["usage"]["total_tokens"] == sum(per_image)
    assert body["usage"]["cost_usd"] == pytest.approx(
        sum(result["usage"]["cost_usd"] for result in body["results"]), abs=1e-9
    )


def test_a_failed_probe_is_not_billed_for_tokens_it_never_spent(client, fake_vision, gemini_error):
    fake_vision.fail_with = gemini_error
    usage = ingest(client, make_image(), image_id="cost-2")["usage"]

    assert usage["vision_input_tokens"] == 0
    assert usage["vision_output_tokens"] == 0
    # The image embed still happened, so it is still charged.
    assert usage["image_embed_tokens"] == IMAGE_EMBED_TOKENS


def test_stats_totals_what_the_corpus_has_cost(client, url_records):
    # `url_records` for the skip, not for the handle: the totals are summed out
    # of `image_urls`, so without a record database this asserts on zeroes.
    ingest(client, make_image(colour=(1, 2, 3)), image_id="cost-3")
    ingest(client, make_image(colour=(4, 5, 6)), image_id="cost-4")

    stats = client.get("/api/v1/stats").json()
    assert stats["total_scene_records"] == 2
    assert stats["total_tokens"] > 0
    assert stats["avg_tokens_per_image"] == pytest.approx(stats["total_tokens"] / 2)
    assert stats["avg_cost_per_image_usd"] == pytest.approx(stats["total_cost_usd"] / 2, rel=1e-6)


# --- what a failed ingest reports having spent ---------------------------------
#
# Google bills a call that answered, whatever happened to the ingest afterwards.
# An error result that says nothing about its spend is how a run of nothing but
# failures reports itself as free -- which is exactly the shape of the failure
# the free tier produces, because it caps embedContent and leaves
# generateContent working.


@pytest.mark.asyncio
async def test_a_failed_embed_still_reports_what_the_probe_was_billed(
    service, fake_gemini, fake_vision, gemini_error
):
    """The two calls run together: one failing does not make the other free."""
    fake_gemini.fail_with = gemini_error

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.status == "error"
    assert result.usage is not None
    # The probe answered, and 803 + 107 tokens were spent whatever the embed did.
    assert result.usage.vision_input_tokens == fake_vision.scene.prompt_tokens
    assert result.usage.vision_output_tokens == fake_vision.scene.output_tokens
    # The embed itself never produced a vector, so it is not charged for one.
    assert result.usage.image_embed_tokens == 0
    assert result.usage.cost_usd > 0


@pytest.mark.asyncio
async def test_a_failure_before_any_call_reports_zero_rather_than_nothing(service):
    """Zero is an answer. A missing usage block is not."""
    result = await service.ingest_image(
        image_bytes=make_image(), mime_type="image/png", image_id="not a valid id!"
    )

    assert result.status == "error"
    assert result.usage is not None
    assert result.usage.total_tokens == 0
    assert result.usage.cost_usd == 0.0


@pytest.mark.asyncio
async def test_a_batch_total_includes_what_the_failures_spent(
    service, fake_gemini, fake_vision, gemini_error
):
    """main_api._batch_usage documents this; now it is true."""
    from app.api.v1.main_api import _batch_usage

    good = await service.ingest_image(image_bytes=make_image(colour=(9, 9, 9)), mime_type="image/png")
    fake_gemini.fail_with = gemini_error
    bad = await service.ingest_image(image_bytes=make_image(colour=(8, 8, 8)), mime_type="image/png")

    assert good.status == "success" and bad.status == "error"
    totals = _batch_usage([good, bad])
    assert totals.vision_input_tokens == 2 * fake_vision.scene.prompt_tokens


def test_the_tamper_check_is_priced_at_its_own_rates_and_counted_in_the_total():
    """It need not run on the vision model, so it cannot borrow the vision price."""
    settings = get_settings().model_copy(update={
        "price_vision_input_per_m": 0.30, "price_vision_output_per_m": 2.50,
        "price_tamper_input_per_m": 0.25, "price_tamper_output_per_m": 1.50,
    })
    usage = Usage(vision_input_tokens=800, tamper_input_tokens=1600, tamper_output_tokens=60)
    expected = (800 * 0.30 + 1600 * 0.25 + 60 * 1.50) / 1_000_000
    assert usage.cost_usd(settings) == pytest.approx(expected)
    assert usage.total_tokens == 800 + 1600 + 60
    report = usage.to_dict(settings)
    assert (report["tamper_input_tokens"], report["tamper_output_tokens"]) == (1600, 60)


def test_tamper_tokens_survive_adding_and_the_round_trip_through_a_report():
    from app.services.embedding_service import _usage_from_report, usage_report

    both = Usage(tamper_input_tokens=1600, tamper_output_tokens=60, estimated=False) + Usage(
        tamper_input_tokens=10, tamper_output_tokens=5, estimated=False
    )
    assert (both.tamper_input_tokens, both.tamper_output_tokens) == (1610, 65)
    back = _usage_from_report(usage_report(both))
    assert (back.tamper_input_tokens, back.tamper_output_tokens) == (1610, 65)


def test_from_tamper_folds_thought_tokens_into_output():
    from app.core.tamper_check import TamperFinding

    usage = costing.from_tamper(TamperFinding(prompt_tokens=1600, output_tokens=50, thought_tokens=7))
    assert (usage.tamper_input_tokens, usage.tamper_output_tokens) == (1600, 57)
    assert usage.estimated is False
    assert costing.from_tamper(None).total_tokens == 0

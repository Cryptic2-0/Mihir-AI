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


# --- each call is priced by the model that made it ----------------------------

HAIKU = "claude-haiku-5-5"
FLASH = "gemini-2.5-flash"


def _priced():
    """The rates this section computes by hand, whatever the defaults become."""
    return get_settings().model_copy(update={
        "price_vision_input_per_m": 0.30, "price_vision_output_per_m": 2.50,
        "price_claude_input_per_m": 0.10, "price_claude_output_per_m": 0.50,
        "price_embed_per_m": 0.45,
    })


def test_usage_for_claude():
    usage = costing.usage_for(HAIKU, 1_000_000, 1_000_000)
    assert usage.cost_usd(_priced()) == pytest.approx(0.60)
    assert usage.vision_input_tokens == 0 and usage.vision_output_tokens == 0
    assert (usage.claude_input_tokens, usage.claude_output_tokens) == (1_000_000, 1_000_000)


def test_usage_for_gemini():
    usage = costing.usage_for(FLASH, 1_000_000, 1_000_000)
    assert usage.cost_usd(_priced()) == pytest.approx(2.80)
    assert (usage.claude_input_tokens, usage.claude_output_tokens) == (0, 0)
    assert (usage.vision_input_tokens, usage.vision_output_tokens) == (1_000_000, 1_000_000)


def test_usage_for_keeps_thought_tokens_apart_for_gemini_and_folds_them_for_claude():
    gemini = costing.usage_for(FLASH, 100, 20, thought_tokens=7)
    assert (gemini.vision_output_tokens, gemini.vision_thought_tokens) == (20, 7)
    # Claude has no separate thought line: its output already includes them.
    claude = costing.usage_for(HAIKU, 100, 20, thought_tokens=7)
    assert (claude.claude_output_tokens, claude.vision_thought_tokens) == (27, 0)


def test_usage_for_is_estimated_only_when_told_to_be():
    assert costing.usage_for(HAIKU, 1, 1).estimated is False
    assert costing.usage_for(FLASH, 1, 1).estimated is False
    assert costing.usage_for(HAIKU, 1, 1, estimated=True).estimated is True
    assert costing.usage_for(FLASH, 1, 1, estimated=True).estimated is True


def test_mixed_usage_prices_each_model():
    """One job sums several calls; each keeps the rate of the model that made it."""
    mixed = costing.usage_for(HAIKU, 1_000_000, 0) + costing.usage_for(FLASH, 1_000_000, 0)
    assert mixed.cost_usd(_priced()) == pytest.approx(0.40)
    assert (mixed.claude_input_tokens, mixed.vision_input_tokens) == (1_000_000, 1_000_000)
    assert mixed.total_tokens == 2_000_000


def test_claude_tokens_survive_total_and_add():
    summed = costing.total([costing.usage_for(HAIKU, 10, 2), costing.usage_for(HAIKU, 5, 1)])
    assert (summed.claude_input_tokens, summed.claude_output_tokens) == (15, 3)
    assert summed.total_tokens == 18


def test_from_usage_metadata_reads_provider():
    usage = costing.from_usage_metadata(
        {"promptTokenCount": 10, "candidatesTokenCount": 2, "provider": "anthropic"}
    )
    assert (usage.claude_input_tokens, usage.claude_output_tokens) == (10, 2)
    assert usage.vision_input_tokens == 0 and usage.vision_output_tokens == 0
    assert usage.estimated is False


def test_from_usage_metadata_without_a_provider_is_still_gemini():
    usage = costing.from_usage_metadata(
        {"promptTokenCount": 10, "candidatesTokenCount": 2, "thoughtsTokenCount": 3}
    )
    assert (usage.vision_input_tokens, usage.vision_output_tokens, usage.vision_thought_tokens) == (10, 2, 3)
    assert (usage.claude_input_tokens, usage.claude_output_tokens) == (0, 0)


def test_from_scene_reads_model(fake_vision):
    from dataclasses import replace

    claude_scene = replace(fake_vision.scene, model=HAIKU)
    usage = costing.from_scene(claude_scene)
    assert usage.claude_input_tokens == claude_scene.prompt_tokens
    assert usage.claude_output_tokens == claude_scene.output_tokens + (claude_scene.thought_tokens or 0)
    assert usage.vision_input_tokens == 0

    gemini = costing.from_scene(replace(fake_vision.scene, model=FLASH))
    assert gemini.vision_input_tokens == fake_vision.scene.prompt_tokens
    assert gemini.claude_input_tokens == 0


def test_to_dict_has_claude_fields():
    report = costing.usage_for(HAIKU, 1_000_000, 1_000_000).to_dict(_priced())
    assert (report["claude_input_tokens"], report["claude_output_tokens"]) == (1_000_000, 1_000_000)
    assert report["total_tokens"] == 2_000_000
    assert report["cost_usd"] == pytest.approx(0.60)


def test_claude_tokens_survive_the_round_trip_through_a_report():
    from app.services.embedding_service import _usage_from_report, usage_report
    from app.api.v1.main_api import _as_usage

    original = costing.usage_for(HAIKU, 40, 6) + costing.usage_for(FLASH, 10, 2)
    report = usage_report(original, _priced())
    assert (report.claude_input_tokens, report.claude_output_tokens) == (40, 6)
    for back in (_usage_from_report(report), _as_usage(report)):
        assert (back.claude_input_tokens, back.claude_output_tokens) == (40, 6)
        assert (back.vision_input_tokens, back.vision_output_tokens) == (10, 2)


def test_a_report_round_trips_through_usage_from_report_on_every_line():
    """One copy of the field list: a line it misses is spend that prices as zero."""
    from app.api.v1.main_api import _as_usage
    from app.services.embedding_service import _usage_from_report, usage_report

    original = Usage(
        vision_input_tokens=11, vision_output_tokens=12, vision_thought_tokens=13,
        image_embed_tokens=14, tamper_input_tokens=15, tamper_output_tokens=16,
        claude_input_tokens=17, claude_output_tokens=18, estimated=False,
    )
    report = usage_report(original, _priced())
    assert Usage.from_report(report) == original
    # The two callers that keep their own name for it go through the same copy.
    assert _usage_from_report(report) == original
    assert _as_usage(report) == original
    assert Usage.from_report(report).cost_usd(_priced()) == pytest.approx(original.cost_usd(_priced()))


def test_a_claude_only_report_keeps_its_cost_through_usage_from_report():
    from app.models.schemas import UsageReport

    report = costing.usage_for(HAIKU, 1_000_000, 1_000_000).to_dict(_priced())
    back = Usage.from_report(UsageReport(**report))
    assert (back.claude_input_tokens, back.claude_output_tokens) == (1_000_000, 1_000_000)
    assert back.cost_usd(_priced()) == pytest.approx(0.60)


def test_usage_from_report_of_nothing_is_zero_and_not_an_estimate():
    assert Usage.from_report(None) == Usage(estimated=False)


def test_the_batch_sums_carry_the_claude_fields():
    from app.api.v1.endpoints.images import _batch_usage as images_batch
    from app.api.v1.main_api import _batch_usage as main_batch
    from app.models.schemas import EmbedResult
    from app.services.embedding_service import usage_report

    per = usage_report(costing.usage_for(HAIKU, 40, 6), _priced())
    results = [EmbedResult(image_id="a", status="success", usage=per),
               EmbedResult(image_id="b", status="success", usage=per)]
    for batch in (images_batch, main_batch):
        totals = batch(results)
        assert (totals.claude_input_tokens, totals.claude_output_tokens) == (80, 12)


# --- the estimates price with the step's own model ---------------------------


def _step_settings(**models):
    return _priced().model_copy(update=models)


def test_the_worst_case_image_prices_the_vision_model():
    from app.core.budget import Budget

    flash = Budget(1.0, _step_settings(gemini_vision_model=FLASH)).worst_case_image
    haiku = Budget(1.0, _step_settings(gemini_vision_model=HAIKU)).worst_case_image
    assert haiku < flash
    # Vision tokens at Claude's rates; the embedding stays at the embedding rate.
    # The output reserved is the cap as Claude is sent it: 2000 widened by 1.5.
    settings = _step_settings(gemini_vision_model=HAIKU, scene_retry_temperatures="",
                              scene_max_output_tokens=2000)
    expected = (2223 * 0.10 + 3000 * 0.50 + costing.IMAGE_EMBED_TOKENS * 0.45) / 1_000_000
    assert Budget(1.0, settings).worst_case_image == pytest.approx(expected)


def test_the_expected_image_prices_the_vision_model():
    from app.core.budget import expected_image_cost

    flash = expected_image_cost(_step_settings(gemini_vision_model=FLASH))
    haiku = expected_image_cost(_step_settings(gemini_vision_model=HAIKU))
    assert flash == pytest.approx((2223 * 0.30 + 632 * 2.50 + costing.IMAGE_EMBED_TOKENS * 0.45) / 1e6)
    assert haiku == pytest.approx((2223 * 0.10 + 632 * 0.50 + costing.IMAGE_EMBED_TOKENS * 0.45) / 1e6)


def test_the_judgement_ceiling_prices_the_resolved_judge_model():
    from app.core.judgement import worst_case_cost

    on_flash = worst_case_cost(_step_settings(judge_model="", gemini_vision_model=FLASH), candidates=3)
    inherits = worst_case_cost(_step_settings(judge_model="", gemini_vision_model=HAIKU), candidates=3)
    named = worst_case_cost(_step_settings(judge_model=HAIKU, gemini_vision_model=FLASH), candidates=3)
    assert inherits < on_flash
    # A named judge model wins over the vision model it would otherwise fall back to.
    assert named == pytest.approx(inherits)


def test_the_takeoff_ceiling_prices_the_takeoff_model():
    from app.api.v1.endpoints.takeoff import _worst_case_cost

    flash = _worst_case_cost(_step_settings(takeoff_model="", gemini_vision_model=FLASH))
    haiku = _worst_case_cost(_step_settings(takeoff_model=HAIKU, gemini_vision_model=FLASH))
    inherits = _worst_case_cost(_step_settings(takeoff_model="", gemini_vision_model=HAIKU))
    assert haiku < flash
    assert inherits == pytest.approx(haiku)


def _output_only(**models):
    """Prices that bill output at $1 per million tokens and nothing else.

    So a ceiling's dollar figure, times a million, is the output tokens it reserved.
    """
    return _priced().model_copy(update={
        "price_vision_input_per_m": 0.0, "price_vision_output_per_m": 1.0,
        "price_claude_input_per_m": 0.0, "price_claude_output_per_m": 1.0,
        "price_embed_per_m": 0.0, **models,
    })


def test_the_reserved_output_is_the_cap_as_the_adapter_sends_it():
    from app.core import claude_adapter

    assert costing.reserved_output_tokens(HAIKU, 2000) == claude_adapter.max_tokens_for(2000) == 3000
    assert costing.reserved_output_tokens(HAIKU, 50) == claude_adapter.MIN_MAX_TOKENS
    assert costing.reserved_output_tokens(FLASH, 2000) == 2000
    assert claude_adapter.OUTPUT_CAP_FACTOR == 1.5


def test_a_claude_worst_case_reserves_a_scaled_output_for_the_scene_probe():
    from app.core.budget import Budget

    for model, factor in ((HAIKU, 1.5), (FLASH, 1.0)):
        settings = _output_only(gemini_vision_model=model, scene_retry_temperatures="0.5",
                                scene_max_output_tokens=2000)
        # Two rungs, each reserving the cap (Claude's widened by 1.5).
        assert Budget(1.0, settings).worst_case_image * 1_000_000 == pytest.approx(2 * 2000 * factor)


def test_a_claude_worst_case_reserves_a_scaled_output_for_the_judge():
    from app.core.judgement import _ladder, worst_case_cost

    for model, factor in ((HAIKU, 1.5), (FLASH, 1.0)):
        settings = _output_only(judge_model=model, judge_max_output_tokens=2400)
        rungs = 1 + len(_ladder(str(settings.judge_retry_temperatures)))
        assert worst_case_cost(settings, candidates=2) * 1_000_000 == pytest.approx(
            rungs * 2400 * factor
        )


def test_a_claude_worst_case_reserves_a_scaled_output_for_the_takeoff():
    from app.api.v1.endpoints.takeoff import _worst_case_cost

    for model, factor in ((HAIKU, 1.5), (FLASH, 1.0)):
        settings = _output_only(takeoff_model=model, takeoff_max_output_tokens=3000,
                                takeoff_retry_temperatures="0.5")
        assert _worst_case_cost(settings) * 1_000_000 == pytest.approx(2 * 3000 * factor)


def test_the_expected_image_is_not_scaled():
    """The expectation is a measured mean, not a cap: only the ceiling widens."""
    from app.core.budget import expected_image_usage

    usage = expected_image_usage(True, _output_only(gemini_vision_model=HAIKU))
    assert usage.claude_output_tokens == 632


# --- a sum of attempts keeps the provider that billed them ------------------


def _claude_block(**extra):
    return {"promptTokenCount": 1000, "candidatesTokenCount": 200, "totalTokenCount": 1200,
            "provider": "anthropic", **extra}


def _sums():
    from app.core import judgement, vision_client

    return [judgement._sum_usage, vision_client._sum_usage]


@pytest.mark.parametrize("which", [0, 1], ids=["judgement", "vision_client"])
def test_two_claude_attempts_sum_to_claude_spend_at_claude_rates(which):
    """A retried call is billed once per attempt, at the rates of the model that ran it."""
    add = _sums()[which]
    one = costing.from_usage_metadata(add([_claude_block()]))
    two_blocks = add([_claude_block(), _claude_block()])
    two = costing.from_usage_metadata(two_blocks)

    assert two_blocks["provider"] == "anthropic"
    assert (two.claude_input_tokens, two.claude_output_tokens) == (2000, 400)
    assert (two.vision_input_tokens, two.vision_output_tokens) == (0, 0)
    assert two.cost_usd(_priced()) == pytest.approx(2 * one.cost_usd(_priced()))
    assert two.cost_usd(_priced()) == pytest.approx((2000 * 0.10 + 400 * 0.50) / 1_000_000)


@pytest.mark.parametrize("which", [0, 1], ids=["judgement", "vision_client"])
def test_attempts_that_disagree_on_the_provider_carry_none(which):
    add = _sums()[which]
    gemini = {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12}
    mixed = add([_claude_block(), gemini])
    assert "provider" not in mixed
    assert mixed["promptTokenCount"] == 1010


@pytest.mark.parametrize("which", [0, 1], ids=["judgement", "vision_client"])
def test_two_gemini_attempts_still_sum_as_gemini(which):
    add = _sums()[which]
    gemini = {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12}
    summed = add([gemini, gemini])
    assert "provider" not in summed
    usage = costing.from_usage_metadata(summed)
    assert (usage.vision_input_tokens, usage.vision_output_tokens) == (20, 4)
    assert usage.claude_input_tokens == 0


# --- the constructors for real calls ------------------------------------------


def test_the_intake_gate_prices_a_claude_failure_off_its_provider_mark():
    from app.core.intake_gate import _usage_of

    claude = _usage_of({"promptTokenCount": 900, "candidatesTokenCount": 40, "provider": "anthropic"})
    assert (claude.claude_input_tokens, claude.claude_output_tokens) == (900, 40)
    assert claude.vision_input_tokens == 0
    gemini = _usage_of({"promptTokenCount": 900, "candidatesTokenCount": 40})
    assert (gemini.vision_input_tokens, gemini.claude_input_tokens) == (900, 0)


def test_a_building_check_is_billed_at_the_model_it_ran_on():
    from app.core.same_building import SameBuilding

    claude = SameBuilding(model=HAIKU, prompt_tokens=1_000_000, output_tokens=1_000_000)
    gemini = SameBuilding(model=FLASH, prompt_tokens=1_000_000, output_tokens=1_000_000)
    assert claude.cost_usd(_priced()) == pytest.approx(0.60)
    assert gemini.cost_usd(_priced()) == pytest.approx(2.80)
    # Not asked: no model, no tokens, no cost.
    assert SameBuilding().cost_usd(_priced()) == 0.0


async def test_a_stage_prompt_draft_is_billed_at_the_model_it_ran_on(monkeypatch):
    from app.core import stage_prompt_writer as writer

    async def post(self, method, payload):
        return {
            "candidates": [{"content": {"parts": [{"text": "x"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1_000_000, "candidatesTokenCount": 1_000_000,
                              "thoughtsTokenCount": 0},
        }

    monkeypatch.setattr(writer.GeminiStagePromptClient, "post", post)
    settings = _step_settings(stage_prompt_model=HAIKU)
    draft = await writer.GeminiStagePromptClient(settings).draft("rules", "current", ["plinth"])
    assert (draft.input_tokens, draft.output_tokens) == (1_000_000, 1_000_000)
    assert draft.cost_usd == pytest.approx(0.60)

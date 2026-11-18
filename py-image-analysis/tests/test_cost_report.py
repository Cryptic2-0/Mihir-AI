"""Tests for costs.md.

The file exists to be quoted later, so what is tested here is not that it
renders but that it cannot mislead: the four stages have to add up to the
total, a failed image's spend has to stay in the total, and the two counted
lines have to be labelled as counted rather than presented as billed.
"""
import pytest

from app.config import get_settings
from app.core.cost_report import CostReport, ImageCost, _stage_rows, render_report, write_report
from app.core.costing import Usage


def priced_settings(**overrides):
    base = {
        "price_vision_input_per_m": 0.30,
        "price_vision_output_per_m": 2.50,
        "price_embed_per_m": 0.45,
    }
    base.update(overrides)
    return get_settings().model_copy(update=base)


def usage(**kwargs) -> Usage:
    defaults = dict(
        vision_input_tokens=2223,
        vision_output_tokens=632,
        vision_thought_tokens=0,
        image_embed_tokens=258,
        estimated=True,
    )
    defaults.update(kwargs)
    return Usage(**defaults)


def report_of(rows, **overrides) -> CostReport:
    base = dict(
        rows=rows,
        started_at="2026-08-06 12:00:00 UTC",
        finished_at="2026-08-06 12:00:42 UTC",
        seconds=42.0,
        source="visits.dealerhistory.selfieimage_s3 (newest 2 by entry_timestamp)",
        requested=len(rows),
        settings=priced_settings(),
    )
    base.update(overrides)
    return CostReport(**base)


def ok_row(index: int = 1, **kwargs) -> ImageCost:
    return ImageCost(
        index=index,
        url=f"https://example.invalid/SELFI_{index}.png",
        status="success",
        image_id=f"img-{index}",
        usage=usage(**kwargs.pop("usage_overrides", {})),
        seconds=2.5,
        **kwargs,
    )


# --- the arithmetic -----------------------------------------------------------


def test_the_three_stage_lines_add_up_to_the_reported_total():
    report = report_of([ok_row(1), ok_row(2)])
    settings = report.settings
    total = report.total_usage

    stage_sum = (
        total.vision_input_tokens * settings.price_vision_input_per_m
        + (total.vision_output_tokens + total.vision_thought_tokens) * settings.price_vision_output_per_m
        + total.image_embed_tokens * settings.price_embed_per_m
    ) / 1_000_000.0
    assert stage_sum == pytest.approx(total.cost_usd(settings))


def test_stage_rows_price_claude_apart():
    """A Claude token is billed at Claude's rate, on a line of its own.

    The same million tokens costs three times as much as input on the vision
    model as on Haiku; one line for both would price one of them wrongly.
    """
    settings = priced_settings(price_claude_input_per_m=0.10, price_claude_output_per_m=0.50)
    usage = Usage(
        claude_input_tokens=1_000_000, claude_output_tokens=2_000_000,
        vision_input_tokens=1_000_000, estimated=False,
    )
    rows = {row["stage"].split(" (")[0]: row for row in _stage_rows(usage, settings)}

    assert rows["Claude input"]["tokens"] == 1_000_000
    assert rows["Claude input"]["rate"] == 0.10
    assert rows["Claude input"]["usd"] == pytest.approx(0.10)
    assert rows["Claude output"]["tokens"] == 2_000_000
    assert rows["Claude output"]["usd"] == pytest.approx(1.00)
    assert rows["Vision input"]["rate"] == 0.30
    assert rows["Vision input"]["usd"] == pytest.approx(0.30)
    # The lines are the whole bill: nothing priced twice, nothing left off.
    assert sum(row["usd"] for row in rows.values()) == pytest.approx(usage.cost_usd(settings))


def test_a_run_with_no_claude_tokens_shows_no_claude_lines():
    """The report of a Gemini-only run is the report it always was."""
    text = render_report(report_of([ok_row(1)]))
    assert "Claude" not in text.split("## Rates used")[0]


def test_the_report_of_a_claude_run_prices_its_tokens_and_adds_up():
    row = ok_row(1, usage_overrides={
        "vision_input_tokens": 0, "vision_output_tokens": 0,
        "claude_input_tokens": 2000, "claude_output_tokens": 600,
    })
    report = report_of([row])
    text = render_report(report)

    claude_in = next(line for line in text.splitlines() if line.startswith("| Claude input"))
    claude_out = next(line for line in text.splitlines() if line.startswith("| Claude output"))
    assert "| 2,000 | $0.10 |" in claude_in
    assert "| 600 | $0.50 |" in claude_out
    # The stage lines still reproduce the run's total, Claude included.
    total_usd = report.total_usage.cost_usd(report.settings)
    stage_usd = sum(stage["usd"] for stage in _stage_rows(report.total_usage, report.settings))
    assert stage_usd == pytest.approx(total_usd)
    # And the per-image table does not show a Claude call as zero tokens.
    assert "| 2,000 | 600 |" in text


def test_the_claude_rates_are_written_down():
    text = render_report(report_of([ok_row(1)]))
    assert "`PRICE_CLAUDE_INPUT_PER_M` | $0.10" in text
    assert "`PRICE_CLAUDE_OUTPUT_PER_M` | $0.50" in text


def test_thought_tokens_are_folded_into_the_output_line_but_keep_their_column():
    row = ok_row(1, usage_overrides={"vision_thought_tokens": 500})
    text = render_report(report_of([row]))
    # 632 output + 500 thought priced together on the output line.
    assert "| 1,132 |" in text
    # And still visible on their own in the per-image table.
    assert "| 500 |" in text


def test_a_failed_image_keeps_its_spend_in_the_total():
    """A vision call that answered before the upsert failed is billed either way."""
    failed = ImageCost(
        index=2,
        url="https://example.invalid/dead.png",
        status="error",
        message="The vector store rejected the upsert",
        usage=usage(),
    )
    report = report_of([ok_row(1), failed])
    assert report.total_usage.total_tokens == 2 * usage().total_tokens

    text = render_report(report)
    assert "1 image(s) failed and still cost" in text


def test_a_dead_link_that_never_reached_a_model_costs_nothing():
    dead = ImageCost(
        index=1, url="https://example.invalid/404.png", status="error",
        message="HTTP 404 fetching the image", usage=Usage(estimated=False),
    )
    report = report_of([dead])
    assert report.total_usage.total_tokens == 0
    text = render_report(report)
    assert "HTTP 404 fetching the image" in text


def test_an_empty_run_does_not_claim_to_be_an_estimate_of_nothing():
    report = report_of([])
    assert report.total_usage.estimated is False
    assert report.total_usage.total_tokens == 0
    render_report(report)  # must not divide by zero


# --- what it says about itself -------------------------------------------------


def test_the_embedding_line_is_labelled_counted_not_measured():
    text = render_report(report_of([ok_row(1)]))
    image_line = next(line for line in text.splitlines() if "Image embed" in line)
    vision_line = next(line for line in text.splitlines() if "Vision input" in line)
    assert image_line.rstrip().endswith("counted |")
    assert vision_line.rstrip().endswith("measured |")
    # And it is the only embedding line: nothing but the image is embedded.
    assert "Scene embed" not in text


def test_the_rates_actually_used_are_written_down():
    text = render_report(report_of([ok_row(1)], settings=priced_settings(price_embed_per_m=0.45)))
    assert "`PRICE_EMBED_PER_M` | $0.45" in text


def test_a_cost_under_a_cent_is_not_rounded_to_zero():
    """Every stage of one image is worth well under a cent, and none may show as $0."""
    text = render_report(report_of([ok_row(1)]))
    assert "| $0.0000 |" not in text
    assert "$0.000116" in text  # the image embed line, 258 tokens at $0.45/M


# --- the projection ------------------------------------------------------------


def test_the_projection_averages_successes_only():
    """A failure rate is not constant across a corpus, so it is not projected."""
    cheap = ok_row(1, usage_overrides={"vision_output_tokens": 100})
    burned = ImageCost(
        index=2, url="https://example.invalid/b.png", status="error",
        usage=usage(vision_output_tokens=2000),
    )
    report = report_of([cheap, burned])
    per_image = cheap.usage.cost_usd(report.settings)

    text = render_report(report)
    assert f"${per_image * 1000:,.4f}" in text


def test_no_projection_section_when_nothing_succeeded():
    failed = ImageCost(index=1, url="https://example.invalid/a.png", status="error")
    text = render_report(report_of([failed]))
    assert "At corpus scale" not in text


# --- the run header -------------------------------------------------------------


def test_a_reset_is_recorded_with_what_it_removed():
    report = report_of(
        [ok_row(1)], reset_performed=True, reset_counts={"images": 103, "scenes": 52}
    )
    text = render_report(report)
    assert "images 103" in text and "scenes 52" in text


def test_stopping_on_the_ceiling_is_stated_not_implied():
    text = render_report(report_of([ok_row(1)], budget_usd=0.5, budget_stopped=True))
    assert "reached, run stopped early" in text


def test_the_source_names_the_one_column_that_was_read():
    text = render_report(report_of([ok_row(1)]))
    assert "selfieimage_s3" in text


# --- writing it out ---------------------------------------------------------------


def test_write_report_rewrites_rather_than_appends(tmp_path):
    target = tmp_path / "costs.md"
    write_report(report_of([ok_row(1)]), str(target))
    first = target.read_text(encoding="utf-8")
    write_report(report_of([ok_row(1), ok_row(2)]), str(target))
    second = target.read_text(encoding="utf-8")

    assert second.count("# Cost of the last ingest run") == 1
    assert "| Images processed | 2 |" in second
    assert first != second


def test_write_report_creates_the_directory(tmp_path):
    target = tmp_path / "nested" / "deeper" / "costs.md"
    assert write_report(report_of([ok_row(1)]), str(target)) == target
    assert target.exists()

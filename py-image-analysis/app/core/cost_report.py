"""What a run cost, written down.

Two billable calls happen per image -- `embedContent` on the picture and
`generateContent` on the picture -- and until now the only place their sum
appeared was a field on an HTTP response that nobody keeps. This writes it to
`costs.md` instead: the three stages with their token counts and their share of
the bill, then every image on its own line, then what the same per-image figure
implies at corpus scale.

Two honesty rules the file is built around:

* **The split matters more than the total.** The vision output line is ~85% of
  the bill on this pipeline, so a total on its own tells you nothing about
  where to push. Every table breaks the three stages out.
* **Measured and estimated are never silently mixed.** `generateContent`
  reports its own token usage and `embedContent` reports none, so the embedding
  line is counted rather than billed. Each stage says which it is, and the run
  header repeats it.

Rewritten in full on every run. The file describes the last run, not a history
-- a log that accumulates would need reconciling against the CSVs, and the CSVs
already are the history.
"""
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.costing import Usage

logger = logging.getLogger(__name__)

__all__ = ["ImageCost", "CostReport", "render_report", "write_report"]

# Corpus sizes the per-image figure is projected onto. The July slice is what
# `test data/Visit images 1.csv` exported; the full figure is every row of
# dealerhistory that holds a link. Both were counted against the live database.
PROJECTIONS = [
    (1_000, "1,000 images"),
    (54_622, "the July 2026 slice"),
    (2_552_790, "every row with a link"),
]


@dataclass
class ImageCost:
    """One image's line in the report."""

    index: int
    url: str
    status: str
    image_id: Optional[str] = None
    usage: Usage = field(default_factory=Usage)
    message: Optional[str] = None
    scene_status: Optional[str] = None
    seconds: float = 0.0


@dataclass
class CostReport:
    """Everything the file needs that is not derivable from the rows."""

    rows: List[ImageCost]
    started_at: str
    finished_at: str
    seconds: float
    source: str
    requested: int
    settings: Any
    reset_performed: bool = False
    reset_counts: Optional[Dict[str, int]] = None
    budget_usd: Optional[float] = None
    budget_stopped: bool = False

    @property
    def succeeded(self) -> List[ImageCost]:
        return [row for row in self.rows if row.status == "success"]

    @property
    def failed(self) -> List[ImageCost]:
        return [row for row in self.rows if row.status != "success"]

    @property
    def total_usage(self) -> Usage:
        # Seeded estimated=False so an empty run does not claim to be an
        # estimate of nothing; any real row ORs it back to True.
        running = Usage(estimated=False)
        for row in self.rows:
            running = running + row.usage
        return running


def _usd(value: float) -> str:
    """Dollars at a precision that does not round a real cost to zero."""
    if value and abs(value) < 0.01:
        return f"${value:.6f}"
    return f"${value:,.4f}"


def _pct(part: float, whole: float) -> str:
    if not whole:
        return "-"
    return f"{100.0 * part / whole:.1f}%"


def _has_claude(usage: Usage) -> bool:
    return bool(usage.claude_input_tokens or usage.claude_output_tokens)


def _stage_rows(usage: Usage, settings) -> List[Dict[str, Any]]:
    """The billable lines, each with the rate that priced it.

    Thought tokens are folded into the vision output line because they bill at
    the output rate, but they keep their own column so an unbounded thinking
    budget -- the one setting that can silently triple this bill -- is visible
    rather than buried in the output figure.

    Claude's tokens are billed at Claude's rates, so they are two lines of their
    own after the vision ones -- present only when the run made a Claude call, so
    the report of a run on Gemini alone is the one it always was.
    """
    output_tokens = usage.vision_output_tokens + usage.vision_thought_tokens
    rows = [
        {
            "stage": "Vision input (`generateContent`)",
            "tokens": usage.vision_input_tokens,
            "rate": settings.price_vision_input_per_m,
            "usd": usage.vision_input_tokens * settings.price_vision_input_per_m / 1_000_000.0,
            "basis": "measured",
        },
        {
            "stage": "Vision output (`generateContent`)",
            "tokens": output_tokens,
            "rate": settings.price_vision_output_per_m,
            "usd": output_tokens * settings.price_vision_output_per_m / 1_000_000.0,
            "basis": "measured",
        },
        {
            "stage": "Image embed (`embedContent`)",
            "tokens": usage.image_embed_tokens,
            "rate": settings.price_embed_per_m,
            "usd": usage.image_embed_tokens * settings.price_embed_per_m / 1_000_000.0,
            "basis": "counted",
        },
    ]
    if _has_claude(usage):
        rows[2:2] = [
            {
                "stage": "Claude input",
                "tokens": usage.claude_input_tokens,
                "rate": settings.price_claude_input_per_m,
                "usd": usage.claude_input_tokens * settings.price_claude_input_per_m / 1_000_000.0,
                "basis": "measured",
            },
            {
                "stage": "Claude output",
                "tokens": usage.claude_output_tokens,
                "rate": settings.price_claude_output_per_m,
                "usd": usage.claude_output_tokens * settings.price_claude_output_per_m / 1_000_000.0,
                "basis": "measured",
            },
        ]
    return rows


def render_report(report: CostReport) -> str:
    """The whole file, as text."""
    settings = report.settings
    total = report.total_usage
    total_usd = total.cost_usd(settings)
    stages = _stage_rows(total, settings)
    ok = report.succeeded
    lines: List[str] = []

    lines.append("# Cost of the last ingest run")
    lines.append("")
    lines.append(
        "Written by `scripts/ingest_from_db.py`, in full, at the end of every run. "
        "It describes **the last run only** -- the running history is the "
        f"`image_scenes` and `image_urls` tables in `{settings.record_db_name}`."
    )
    lines.append("")

    # --- what ran ------------------------------------------------------------
    lines.append("## The run")
    lines.append("")
    lines.append("| | |")
    lines.append("|---|---|")
    lines.append(f"| Started | {report.started_at} |")
    lines.append(f"| Finished | {report.finished_at} |")
    lines.append(f"| Wall clock | {report.seconds:.1f} s |")
    lines.append(f"| Source | {report.source} |")
    lines.append(f"| Images requested | {report.requested} |")
    lines.append(f"| Images processed | {len(report.rows)} |")
    lines.append(f"| Succeeded | {len(ok)} |")
    lines.append(f"| Failed | {len(report.failed)} |")
    lines.append(f"| Vision model | `{settings.gemini_vision_model}` |")
    lines.append(f"| Embedding model | `{settings.gemini_embedding_model}` |")
    if report.reset_performed:
        counts = report.reset_counts or {}
        emptied = ", ".join(f"{name} {value}" for name, value in counts.items()) or "none reported"
        lines.append(f"| Index reset first | yes -- vectors removed: {emptied} |")
    else:
        lines.append("| Index reset first | no |")
    if report.budget_usd is not None:
        state = "reached, run stopped early" if report.budget_stopped else "not reached"
        lines.append(f"| Spend ceiling | {_usd(report.budget_usd)} ({state}) |")
    lines.append("")

    # --- the bill ------------------------------------------------------------
    lines.append("## What it cost")
    lines.append("")
    lines.append(f"**{_usd(total_usd)}** for {len(report.rows)} image(s), {total.total_tokens:,} tokens.")
    lines.append("")
    lines.append("| Stage | Tokens | USD / 1M | Cost | Share | Basis |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for stage in stages:
        lines.append(
            f"| {stage['stage']} | {stage['tokens']:,} | ${stage['rate']:.2f} | "
            f"{_usd(stage['usd'])} | {_pct(stage['usd'], total_usd)} | {stage['basis']} |"
        )
    lines.append(
        f"| **Total** | **{total.total_tokens:,}** | | **{_usd(total_usd)}** | | "
        f"{'mixed' if total.estimated else 'measured'} |"
    )
    lines.append("")
    lines.append(
        "*Measured* means the model's provider reported the number (`usageMetadata` from "
        "Google, `usage` from Anthropic). *Counted* means "
        "this service worked it out: `embedContent` returns a vector and no usage at all, so "
        "an image is charged at a flat 258 tokens -- measured once with `countTokens`, and flat "
        "because the image is resized onto a fixed grid. That line is therefore the only "
        "estimate in the file, and it is a small share of the total."
    )
    lines.append("")

    if report.failed:
        wasted = Usage(estimated=False)
        for row in report.failed:
            wasted = wasted + row.usage
        wasted_usd = wasted.cost_usd(settings)
        lines.append(
            f"{len(report.failed)} image(s) failed and still cost {_usd(wasted_usd)} "
            f"({_pct(wasted_usd, total_usd)} of the run). A vision call that answered before the "
            "upsert failed is billed either way, and a questionnaire that ran to the output cap "
            "is billed in full for an answer that could not be used -- so failures are counted "
            "in the total rather than left out of it."
        )
        lines.append("")

    # --- per image -----------------------------------------------------------
    lines.append("## Per image")
    lines.append("")
    # Two more columns only when some call in the run was Claude's: a Claude call
    # fills neither vision column, so without them it would read as zero tokens
    # beside a cost.
    claude_run = any(_has_claude(row.usage) for row in report.rows)
    lines.append(
        "| # | Image | Status | Vision in | Vision out | Thought | Img embed |"
        + (" Claude in | Claude out |" if claude_run else "")
        + " Tokens | Cost | Sec |"
    )
    lines.append("|---:|---|---|---:|---:|---:|---:|" + ("---:|---:|" if claude_run else "") + "---:|---:|---:|")
    for row in report.rows:
        usage = row.usage
        name = row.image_id or os.path.basename(row.url.split("?", 1)[0]) or f"row-{row.index}"
        # A failure does not always come with a message, and `"".splitlines()`
        # is empty rather than [""], so the first line has to be taken safely.
        detail = next(iter((row.message or "").splitlines()), "")[:60]
        note = f" -- {detail}" if row.status != "success" and detail else ""
        claude_cells = (
            f"{usage.claude_input_tokens:,} | {usage.claude_output_tokens:,} | " if claude_run else ""
        )
        lines.append(
            f"| {row.index} | `{name}` | {row.status}{note} | "
            f"{usage.vision_input_tokens:,} | {usage.vision_output_tokens:,} | "
            f"{usage.vision_thought_tokens:,} | {usage.image_embed_tokens:,} | "
            f"{claude_cells}"
            f"{usage.total_tokens:,} | "
            f"{_usd(usage.cost_usd(settings))} | {row.seconds:.1f} |"
        )
    lines.append("")

    # --- what it means at scale ---------------------------------------------
    if ok:
        per_image_usd = sum(row.usage.cost_usd(settings) for row in ok) / len(ok)
        per_image_tokens = sum(row.usage.total_tokens for row in ok) / len(ok)
        lines.append("## At corpus scale")
        lines.append("")
        lines.append(
            f"Averaged over the {len(ok)} image(s) that succeeded: "
            f"**{_usd(per_image_usd)} and {per_image_tokens:,.0f} tokens each**. "
            "Failures are excluded from the average and included in the total above, because a "
            "failure rate is not constant across a corpus and projecting one is guesswork."
        )
        lines.append("")
        lines.append("| Corpus | Images | Projected cost |")
        lines.append("|---|---:|---:|")
        for size, label in PROJECTIONS:
            lines.append(f"| {label} | {size:,} | {_usd(per_image_usd * size)} |")
        lines.append("")
        lines.append(
            "A straight multiplication, and it assumes a corpus that photographs like this "
            "sample. Two things move it in opposite directions. Upward: an image whose answer "
            "truncates is asked again, and both calls are billed -- that image lands in this "
            "average at roughly five times the going rate, so a sample that happened to contain "
            "none of them projects low. Downward: nothing here is retried at the *batch* rate, "
            "which is half. What is excluded either way is the spend of images that failed "
            "outright, which is in the run total above but not in this average."
        )
        lines.append("")

    lines.append("## Rates used")
    lines.append("")
    lines.append("| Setting | USD per 1M tokens |")
    lines.append("|---|---:|")
    lines.append(f"| `PRICE_VISION_INPUT_PER_M` | ${settings.price_vision_input_per_m:.2f} |")
    lines.append(f"| `PRICE_VISION_OUTPUT_PER_M` | ${settings.price_vision_output_per_m:.2f} |")
    lines.append(f"| `PRICE_CLAUDE_INPUT_PER_M` | ${settings.price_claude_input_per_m:.2f} |")
    lines.append(f"| `PRICE_CLAUDE_OUTPUT_PER_M` | ${settings.price_claude_output_per_m:.2f} |")
    lines.append(f"| `PRICE_EMBED_PER_M` | ${settings.price_embed_per_m:.2f} |")
    lines.append("")
    lines.append(
        "List rates, not an invoice. Nothing here reads Google's billing API, so this file is "
        "what the run *should* have cost at the configured rates -- check it against the console "
        "before quoting it."
    )
    lines.append("")

    return "\n".join(lines)


def write_report(report: CostReport, path: Optional[str] = None) -> Path:
    """Render and write, returning where it landed."""
    target = Path(path or report.settings.cost_report_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_report(report), encoding="utf-8")
    logger.info("Wrote cost report to %s", target)
    return target

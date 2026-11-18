"""What one image costs to put through the pipeline.

Two billable calls happen per ingested image:

  1. `embedContent` on the image     -- the vector that image search runs on
  2. `generateContent` on the image  -- the construction questionnaire

Only the second reports its own usage. `embedContent` returns the vector and
nothing else -- no `usageMetadata` -- so the embedding side is *counted*, not
measured: an image is 258 tokens, measured once with `countTokens` and flat
regardless of file size because the image is resized onto a fixed grid.
`Usage.estimated` says so on every result, because a number that mixes a billed
figure with an estimate should never be presented as though the whole of it came
off an invoice.

The image is the only thing embedded. There was a third call here -- the scene
description, embedded as its own vector -- and it is gone: it doubled the
`embedContent` spend against a free-tier ceiling of 1,000 a day to produce a
cosine between two pieces of the same model's prose, which is a signal narrow
enough that `agreement` over the structured fields answers the same question for
nothing.
"""
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

# Measured against gemini-embedding-2 with countTokens on this dataset's
# selfies. Same value scripts/cost_model.py prices the corpus with.
IMAGE_EMBED_TOKENS = 258

# What `claude_adapter.to_gemini_body` writes into `usageMetadata["provider"]`.
ANTHROPIC_PROVIDER = "anthropic"


@dataclass(frozen=True)
class Usage:
    """Tokens spent on one image, split by which call spent them.

    Thought tokens are tracked apart from output tokens even though they bill
    at the same rate: they are the line that silently triples a bill when a
    model is left to think freely, so they are worth being able to see.
    """

    vision_input_tokens: int = 0
    vision_output_tokens: int = 0
    vision_thought_tokens: int = 0
    image_embed_tokens: int = 0
    # The tamper check, kept on lines of its own because it is priced on its
    # own: it need not run on the vision model. Output here already includes
    # any thought tokens, which bill at the same rate.
    tamper_input_tokens: int = 0
    tamper_output_tokens: int = 0
    # What the Claude calls spent. Kept apart from the vision lines because the
    # two price differently and one job sums calls from both: a `Usage` does not
    # know its model, so each call lands in the family it was made on (see
    # `usage_for`). Output here already includes any thought tokens, which are
    # always 0 for Claude.
    claude_input_tokens: int = 0
    claude_output_tokens: int = 0
    # False only if every component came from a reported usageMetadata, which
    # cannot happen while embedContent reports none.
    estimated: bool = True

    @classmethod
    def from_report(cls, report) -> "Usage":
        """A reported usage (`UsageReport`) back as a `Usage`, so it can be summed.

        The one place that copies a report field by field. Every line a `Usage`
        carries is copied, so a line added later cannot be dropped by a caller
        that kept its own copy and priced as zero what it never read.
        """
        if report is None:
            return cls(estimated=False)
        return cls(
            vision_input_tokens=report.vision_input_tokens,
            vision_output_tokens=report.vision_output_tokens,
            vision_thought_tokens=report.vision_thought_tokens,
            image_embed_tokens=report.image_embed_tokens,
            tamper_input_tokens=report.tamper_input_tokens,
            tamper_output_tokens=report.tamper_output_tokens,
            claude_input_tokens=report.claude_input_tokens,
            claude_output_tokens=report.claude_output_tokens,
            estimated=report.estimated,
        )

    @property
    def total_tokens(self) -> int:
        return (
            self.vision_input_tokens
            + self.vision_output_tokens
            + self.vision_thought_tokens
            + self.image_embed_tokens
            + self.tamper_input_tokens
            + self.tamper_output_tokens
            + self.claude_input_tokens
            + self.claude_output_tokens
        )

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            vision_input_tokens=self.vision_input_tokens + other.vision_input_tokens,
            vision_output_tokens=self.vision_output_tokens + other.vision_output_tokens,
            vision_thought_tokens=self.vision_thought_tokens + other.vision_thought_tokens,
            image_embed_tokens=self.image_embed_tokens + other.image_embed_tokens,
            tamper_input_tokens=self.tamper_input_tokens + other.tamper_input_tokens,
            tamper_output_tokens=self.tamper_output_tokens + other.tamper_output_tokens,
            claude_input_tokens=self.claude_input_tokens + other.claude_input_tokens,
            claude_output_tokens=self.claude_output_tokens + other.claude_output_tokens,
            estimated=self.estimated or other.estimated,
        )

    def recorded_tokens(self) -> Dict[str, int]:
        """The three token columns a stored row carries, as the calls' raw counts.

        `image_scenes`, `image_intake` and the vector's metadata keep these under
        the `vision_*` names whichever model made the call; the model on the row
        (`vision_model`, `intake_model`) is what says which rates price them. So a
        Claude call's counts are written here too, not left as zeros -- the
        screens that re-price the stored columns split them back apart by that
        model. Claude output already includes any thought tokens (there are none),
        so the thought column stays the Gemini thought count. The row's own
        `cost_usd` is `cost_usd()` below and does not depend on this.
        """
        return {
            "vision_input_tokens": self.vision_input_tokens + self.claude_input_tokens,
            "vision_output_tokens": self.vision_output_tokens + self.claude_output_tokens,
            "vision_thought_tokens": self.vision_thought_tokens,
        }

    def cost_usd(self, settings=None) -> float:
        """Dollars, at the rates in settings.

        Thought tokens bill at the output rate, which is why an unbounded
        thinking budget is the single most expensive thing that can be
        switched on here.
        """
        settings = settings or _settings()
        vision_in = self.vision_input_tokens * settings.price_vision_input_per_m
        vision_out = (
            self.vision_output_tokens + self.vision_thought_tokens
        ) * settings.price_vision_output_per_m
        embed = self.image_embed_tokens * settings.price_embed_per_m
        tamper = (self.tamper_input_tokens * settings.price_tamper_input_per_m
                  + self.tamper_output_tokens * settings.price_tamper_output_per_m)
        claude = (self.claude_input_tokens * settings.price_claude_input_per_m
                  + self.claude_output_tokens * settings.price_claude_output_per_m)
        return (vision_in + vision_out + embed + tamper + claude) / 1_000_000.0

    def to_dict(self, settings=None) -> Dict[str, Any]:
        return {
            "vision_input_tokens": self.vision_input_tokens,
            "vision_output_tokens": self.vision_output_tokens,
            "vision_thought_tokens": self.vision_thought_tokens,
            "image_embed_tokens": self.image_embed_tokens,
            "tamper_input_tokens": self.tamper_input_tokens,
            "tamper_output_tokens": self.tamper_output_tokens,
            "claude_input_tokens": self.claude_input_tokens,
            "claude_output_tokens": self.claude_output_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd(settings), 8),
            "estimated": self.estimated,
        }


EMPTY = Usage()


def total(usages: Iterable[Usage]) -> Usage:
    """Sum a batch. Returns an all-zero Usage for an empty batch."""
    running = Usage(estimated=False)
    for usage in usages:
        running = running + usage
    return running


def usage_for(model: str, prompt_tokens: int, output_tokens: int,
              thought_tokens: int = 0, estimated: bool = False) -> Usage:
    """What one call on `model` spent, in the lines that price it at that model's rates.

    A `claude-*` model fills the Claude lines, with thought tokens folded into
    the output (there are none to report for Claude); any other model fills the
    vision lines, as every call did before Claude. `estimated` is for a figure
    that is a ceiling or a guess, not one a model reported.
    """
    if _is_claude(model):
        return Usage(
            claude_input_tokens=int(prompt_tokens or 0),
            claude_output_tokens=int(output_tokens or 0) + int(thought_tokens or 0),
            estimated=estimated,
        )
    return Usage(
        vision_input_tokens=int(prompt_tokens or 0),
        vision_output_tokens=int(output_tokens or 0),
        vision_thought_tokens=int(thought_tokens or 0),
        estimated=estimated,
    )


def reserved_output_tokens(model: str, cap: int) -> int:
    """The most one call on `model` can be billed for, given the cap its caller set.

    For the ceilings, which hold back the worst case before a call is sent. A
    Gemini call stops at the cap. A Claude call is sent with the cap widened
    (`claude_adapter.max_tokens_for`), so reserving the bare cap would hold back
    about a third too little.
    """
    if _is_claude(model):
        from app.core.claude_adapter import max_tokens_for

        return max_tokens_for(int(cap))
    return int(cap)


def from_scene(scene) -> Usage:
    """The vision half of the bill, read off the probe's reported usage.

    `promptTokenCount` already includes the image, so the image is not counted
    again here -- only the separate embedContent call on it is.
    """
    if scene is None:
        return Usage(estimated=False)
    return usage_for(
        getattr(scene, "model", ""),
        int(scene.prompt_tokens or 0),
        int(scene.output_tokens or 0),
        int(scene.thought_tokens or 0),
    )


def from_usage_metadata(usage: Optional[Dict[str, Any]]) -> Usage:
    """The vision half of the bill, read off a raw `usageMetadata` block.

    Used for a call whose answer we threw away. A questionnaire that ran to the
    output cap and came back as truncated JSON is unusable to us and billed in
    full by Google; leaving it out of the total would make the failures look
    free, when they are in fact the most expensive calls the pipeline makes.
    """
    if not usage:
        return Usage(estimated=False)
    prompt = int(usage.get("promptTokenCount") or 0)
    produced = int(usage.get("candidatesTokenCount") or 0)
    thoughts = int(usage.get("thoughtsTokenCount") or 0)
    # A body that came through the Claude adapter says so; nothing else can tell
    # a Claude figure from a Gemini one once the model's name is out of reach.
    if usage.get("provider") == ANTHROPIC_PROVIDER:
        return Usage(claude_input_tokens=prompt, claude_output_tokens=produced + thoughts,
                     estimated=False)
    return Usage(
        vision_input_tokens=prompt,
        vision_output_tokens=produced,
        vision_thought_tokens=thoughts,
        estimated=False,
    )


def from_tamper(finding) -> Usage:
    """What one tamper check was billed, read off its own reported usage.

    Zero for no finding at all -- the check was off, or the photograph was not
    one it is asked of -- and the real figure for one that failed to answer,
    because a call that came back unreadable was still charged for.
    """
    if finding is None:
        return Usage(estimated=False)
    return Usage(
        tamper_input_tokens=int(finding.prompt_tokens or 0),
        tamper_output_tokens=int(finding.output_tokens or 0) + int(finding.thought_tokens or 0),
        estimated=False,
    )


def _is_claude(model) -> bool:
    # Imported here, not at the top: the adapter pulls in gemini_client, which
    # imports spend_meter, which imports this module.
    from app.core.claude_adapter import is_claude

    return is_claude(model or "")


def _settings():
    from app.config import get_settings

    return get_settings()

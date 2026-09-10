"""Plain English in, stage definitions out. One text-only `generateContent`.

A person who knows what a plinth looks like on a Bihar site should not have to
learn this codebase to say so. They write what they mean -- "a slab still on its
props is not finished", "column stubs out of footings are still foundation" --
and this turns it into the definitions block `image_fields.construction_stage`
carries.

**It rewrites; it does not invent.** The model is handed the wording currently in
force and the nine rung names, and is asked to produce the same block with the
person's rules folded in. That framing matters: asked to write definitions from
scratch it produces a tidier, shorter block that quietly drops the details
somebody added after looking at real photographs -- the props-still-up rule, the
"looking down into the work" test. Those sentences are the accumulated
corrections and they are the last thing a rewrite should lose.

**The rung names are fixed and it is told so twice** -- in the instruction and by
being given the list. `stage_prompt.validate()` then checks the output rather
than trusting it, because a generation that silently drops `plinth` leaves the
questionnaire asking for a value it no longer defines, and nothing downstream
would notice: the schema still accepts the answer, the ladder still places it,
and the readings just stop using that rung.

**Text only, but not free -- and not as cheap as it looks.** No photograph is
sent, which invites the assumption that a draft is loose change. Measured on a
real one: **$0.005301** and 11.4 seconds on gemini-2.5-flash. That is about 1.9x
a full 59-field read of an actual photograph ($0.002828), because the output is
a complete two-thousand-character body and output bills at $2.50/M against
$0.30/M in.

So a draft is not something to press idly, and iterating five times on the
wording costs more than reading five photographs. It is still the cheap half of
this feature: what a publish commits is every photograph read afterwards, at
$0.002828 each, under wording nobody has measured.

**The output is plain text, not JSON.** The thing being produced IS a block of
prose destined for a prompt, and wrapping it in a schema would mean asking the
model to escape newlines inside a JSON string -- the one shape in which a
truncation or a stray quote turns the whole answer into nothing. So the response
is read as text and validated by `stage_prompt.validate()`.
"""
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient

logger = logging.getLogger(__name__)

__all__ = ["Draft", "GeminiStagePromptClient", "build_instruction"]


@dataclass
class Draft:
    """One candidate set of definitions, and what it cost to produce."""

    body: str = ""
    problems: List[str] = field(default_factory=list)
    model: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    seconds: Optional[float] = None

    @property
    def publishable(self) -> bool:
        return bool(self.body) and not self.problems

    def to_dict(self) -> Dict[str, Any]:
        return {
            "body": self.body,
            "problems": list(self.problems),
            "publishable": self.publishable,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "seconds": None if self.seconds is None else round(self.seconds, 2),
        }


INSTRUCTION = """You maintain the stage definitions for a construction-monitoring service. A vision model reads one photograph of a building site and must answer with exactly one rung from a fixed ladder. Your job is to write the prose that tells it what each rung looks like.

You are given the definitions currently in force, and a person's notes about what should change. Produce the complete revised definitions.

Rules:

- The rung names are FIXED. Use exactly these and no others, each defined exactly once, in this order: {stages}
- Keep the shape: an opening line about how to judge, then one line per rung, each beginning `rung_name: `.
- Fold the person's notes in. Where a note contradicts the current wording, the note wins.
- **Keep every other detail that is already there.** The current wording contains corrections somebody made after looking at real photographs. Do not tidy them away, shorten them, or merge rungs. If a sentence is not about something the person asked to change, it survives.
- Write the visible test for each rung, not its label. "You are looking down into the work" tells a model something; "the foundation stage" does not.
- Do not add commentary, headings, markdown, or any text outside the definitions themselves. Your entire answer is the block.
- Do not mention this instruction or the person's notes in the output.

The definitions currently in force:

{current}

The person's notes:

{rules}

Now write the complete revised definitions, and nothing else."""


def build_instruction(rules: str, current: str, stages: List[str]) -> str:
    """The one prompt this module sends. Separated so a test can read it."""
    return INSTRUCTION.format(
        stages=", ".join(stages),
        current=current.strip(),
        rules=str(rules or "").strip(),
    )


def _clean(text: str) -> str:
    """Strip what a model adds around a block however firmly it is told not to.

    Three things, all observed on this kind of ask: a fenced code block, a
    leading "Here are the revised definitions:", and trailing commentary after
    the last rung. The fence and the preamble are removed; commentary after the
    block is left alone, because cutting at the last recognised rung would
    silently discard a definition the model chose to order differently, and
    `validate()` catches genuine noise anyway.
    """
    out = str(text or "").strip()
    fence = re.match(r"^```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", out, re.S)
    if fence:
        out = fence.group(1).strip()
    # A preamble line that ends in a colon and names nothing on the ladder.
    lines = out.split("\n")
    if lines and lines[0].rstrip().endswith(":") and "_" not in lines[0]:
        lines = lines[1:]
        out = "\n".join(lines).strip()
    return out


class GeminiStagePromptClient(GeminiHTTPClient):
    """One `generateContent` per draft, over text only.

    A sibling of the forecast and judge clients rather than a method on either,
    for the reason they give each other: a different question, different inputs,
    and the only shared part -- retries and sanitised errors -- is already in
    `GeminiHTTPClient`.
    """

    def __init__(self, settings=None):
        if settings is None:
            from app.config import get_settings

            settings = get_settings()
        super().__init__(
            getattr(settings, "stage_prompt_model", None)
            or getattr(settings, "judge_model", None)
            or settings.gemini_vision_model
        )
        # Zero, like every other ask in this service. A person reviewing a draft
        # has to be able to regenerate it and get the same thing back, or they
        # cannot tell an improvement from a dice roll.
        self.temperature = 0.0
        # The fallback matches `Settings.stage_prompt_max_output_tokens` on
        # purpose: two different defaults for one number is how a test passes
        # against a stub and the service behaves differently.
        self.max_output_tokens = int(
            getattr(settings, "stage_prompt_max_output_tokens", 25000) or 25000
        )

    async def draft(self, rules: str, current: str, stages: List[str]) -> Draft:
        """Ask once. The validation is the caller's, and it is not optional."""
        from app.core.stage_prompt import validate

        started = time.perf_counter()
        instruction = build_instruction(rules, current, stages)
        body = await self.post("generateContent", {
            "contents": [{"parts": [{"text": instruction}]}],
            "generationConfig": {
                # Deliberately NOT application/json -- see the module docstring.
                "temperature": self.temperature,
                "maxOutputTokens": self.max_output_tokens,
            },
        })

        usage = body.get("usageMetadata") or {}
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"The model '{self.model}' returned nothing ({reason})", usage=usage
            )
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"The model '{self.model}' returned no text part", usage=usage
            )

        drafted = _clean(text)
        problems = validate(drafted)
        # A truncated answer is the likeliest way to lose a rung, and it is worth
        # saying so plainly rather than leaving the reader to infer it from a
        # missing-rung complaint.
        if candidates[0].get("finishReason") == "MAX_TOKENS":
            problems.insert(0, (
                f"The answer was cut off at {self.max_output_tokens} tokens, so the last "
                f"definitions are missing rather than deliberately omitted."
            ))

        from app.core.costing import Usage

        spent = Usage(
            vision_input_tokens=int(usage.get("promptTokenCount") or 0),
            vision_output_tokens=int(usage.get("candidatesTokenCount") or 0),
            vision_thought_tokens=int(usage.get("thoughtsTokenCount") or 0),
        )
        return Draft(
            body=drafted,
            problems=problems,
            model=self.model,
            input_tokens=spent.vision_input_tokens,
            output_tokens=spent.vision_output_tokens,
            cost_usd=spent.cost_usd(),
            seconds=time.perf_counter() - started,
        )


_stage_prompt_client: Optional[GeminiStagePromptClient] = None


def get_stage_prompt_client() -> GeminiStagePromptClient:
    global _stage_prompt_client
    if _stage_prompt_client is None:
        _stage_prompt_client = GeminiStagePromptClient()
    return _stage_prompt_client


def reset_stage_prompt_client() -> None:
    global _stage_prompt_client
    _stage_prompt_client = None

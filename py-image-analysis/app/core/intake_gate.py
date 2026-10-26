"""Two layers in front of the new pipeline, and the verdict they reach together.

    layer 0   app/core/image_quality.py -- decode, blur, exposure. Free, local,
              about 4 ms. Refuses a frame with no detail in it and nothing else.
    layer 1   app/core/intake_model.py asked through intake_client -- one
              generateContent, about $0.0003. Answers the four questions that
              decide whether the photograph should be accepted at all.

The order is the economy. Layer 0 costs nothing and takes roughly 2% of a real
corpus off the table before a call is made; everything it refuses would have been
refused by layer 1 as `unreadable`, at a price. What layer 0 must never do is
*accept* -- it has no opinion about whether a photograph is a selfie, a shopfront
or half a building, and a pass from it means only "nothing here says don't spend
the money".

**A failed check is not a refusal.** When the model call errors -- a block, a
transport failure, a truncation nothing could be salvaged from -- the result
carries `status="error"` and no verdict. Whether an upload is allowed through on
a failed check is the caller's policy and not this module's: refusing on error
would let an outage look like a corpus of bad photography, and accepting on
error would let one look like a clean intake. Saying "the check did not run" is
the only honest third answer, and it is the reason `IntakeResult.status` exists
alongside `verdict`.

**Nothing is stored here.** This module reads bytes and returns a judgement. It
does not embed, index, write a record or touch the vector store -- the intake
check runs *before* an image is worth any of that, and the point of putting it
first is that a refused photograph costs one small call and leaves nothing
behind to clean up.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.costing import Usage
from app.core.gemini_client import GeminiAPIError
from app.core.image_quality import QualityCheck, inspect_image
from app.core.intake_client import IntakeAnswer, get_intake_client
from app.core.intake_model import ACCEPT, REUPLOAD, reasons_for, verdict_for

logger = logging.getLogger(__name__)

__all__ = ["IntakeResult", "check_intake"]

# What `stage` says about where the verdict was decided. A verdict from `local`
# never spent anything; one from `model` spent exactly one call.
STAGE_LOCAL = "local"
STAGE_MODEL = "model"
STAGE_DISABLED = "disabled"

# The message layer 0 sends back. Deliberately the same wording as the model's
# `unreadable` rule: the person retaking the photograph should not be able to
# tell which layer refused it, because it makes no difference to what they have
# to do differently.
LOCAL_RULE = "unreadable"
LOCAL_MESSAGE = "There is nothing in this photograph to read. Take it again."


@dataclass(frozen=True)
class IntakeResult:
    """The whole answer about one photograph.

    `status` is one of:

      ok         the check ran and reached a verdict
      error      the check could not run; `verdict` is None and `message` says why
      disabled   INTAKE_ENABLED is false

    `verdict` is `accept` or `reupload`, and only ever set when status is `ok`.
    """

    status: str
    verdict: Optional[str] = None
    reasons: List[Dict[str, str]] = field(default_factory=list)
    stage: str = STAGE_MODEL
    fields: Dict[str, Any] = field(default_factory=dict)
    quality: Dict[str, Any] = field(default_factory=dict)
    model: str = ""
    message: Optional[str] = None
    answer_temperature: float = 0.0
    truncated: bool = False
    rate_limited: bool = False
    schema_problems: List[str] = field(default_factory=list)
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))

    @property
    def reupload_required(self) -> bool:
        """True only for a verdict of `reupload`.

        A check that errored does not require a reupload. It requires somebody
        to decide, and that decision is not made here -- see the module
        docstring.
        """
        return self.verdict == REUPLOAD

    @property
    def primary_reason(self) -> Optional[str]:
        return self.reasons[0]["rule"] if self.reasons else None

    @property
    def note(self) -> Optional[str]:
        return self.fields.get("intake_note")

    @property
    def confidence(self) -> Optional[float]:
        return self.fields.get("confidence")

    def to_metadata(self) -> Dict[str, Any]:
        """The verdict and its answers, for the image vector's metadata.

        **Only ever written for a photograph that was accepted.** A refusal
        never reaches an embedding, so there is no vector to carry it -- the
        refusals live in `image_intake` and nowhere else.

        Every key is prefixed `intake_`, and that is load-bearing rather than
        tidy: the same metadata dict already carries the layer-two
        questionnaire's own `is_selfie` and `image_quality`, which answer
        similar-sounding questions from a different call at a different moment.
        Two unprefixed answers to "is this a selfie" in one dict is a metadata
        filter that silently means the wrong thing.
        """
        if self.verdict != ACCEPT:
            return {}
        data: Dict[str, Any] = {"intake_verdict": self.verdict, "intake_stage": self.stage}
        for name in ("legibility", "shows_construction", "selfie_framing",
                     "building_framing", "work_framing", "confidence"):
            value = self.fields.get(name)
            if value is not None:
                data[f"intake_{name}"] = value
        if self.model:
            data["intake_model"] = self.model
        return data


async def check_intake(image_bytes: bytes, mime_type: str = "image/jpeg",
                       settings=None) -> IntakeResult:
    """Run both layers over one photograph and return what they decided."""
    settings = settings or get_settings()
    if not settings.intake_enabled:
        return IntakeResult(status="disabled", stage=STAGE_DISABLED)

    quality = _local_check(image_bytes, settings)
    if quality is not None and quality.status == "reject":
        # Layer 0 fired. No call is made, so there is no usage and no model.
        return IntakeResult(
            status="ok",
            verdict=REUPLOAD,
            reasons=[{"rule": LOCAL_RULE, "message": LOCAL_MESSAGE}],
            stage=STAGE_LOCAL,
            quality=quality.to_metadata(),
            message=quality.reason,
        )

    quality_metadata = quality.to_metadata() if quality is not None else {}

    try:
        answer = await get_intake_client().check_image(image_bytes, mime_type)
    except GeminiAPIError as exc:
        logger.warning("Intake check failed: %s", exc)
        return IntakeResult(
            status="error",
            rate_limited=exc.status_code == 429,
            stage=STAGE_MODEL,
            quality=quality_metadata,
            message=str(exc),
            # Billed even though the answer was unusable. A failed call that
            # reports no cost is the most expensive kind of accounting error.
            usage=_usage_of(exc.usage),
        )

    reasons = reasons_for(answer.fields, settings)
    return IntakeResult(
        status="ok",
        verdict=REUPLOAD if reasons else ACCEPT,
        reasons=reasons,
        stage=STAGE_MODEL,
        fields=answer.fields,
        quality=quality_metadata,
        model=answer.model,
        answer_temperature=answer.answer_temperature,
        truncated=answer.truncated,
        schema_problems=list(answer.schema_problems),
        usage=Usage(
            vision_input_tokens=int(answer.prompt_tokens or 0),
            vision_output_tokens=int(answer.output_tokens or 0),
            vision_thought_tokens=int(answer.thought_tokens or 0),
            estimated=False,
        ),
    )


def _local_check(image_bytes: bytes, settings) -> Optional[QualityCheck]:
    """Layer 0: the free junk filter, in front of the paid call.

    `INTAKE_LOCAL_GATE` is the switch, and it is deliberately **not**
    `QUALITY_GATE_ENABLED`. The two guard different spends -- the old one stands
    in front of a $0.0025 questionnaire on the ingest path, this one in front of
    a $0.0006 check on the intake path -- and neither should be able to turn the
    other off by accident. So the thresholds are shared (there is one right
    answer to "is there any detail in this frame" and it should not be tuned
    twice) while the on/off is not: `quality_gate_enabled` is forced on for this
    call, and whatever ingestion does with its own copy is ingestion's business.

    Without that override the intake filter would silently do nothing wherever
    `QUALITY_GATE_ENABLED=false` is set -- which is the case in this repo's own
    `.env` -- and every junk frame would be paid for.
    """
    if not settings.intake_local_gate:
        return None
    return inspect_image(image_bytes, settings.model_copy(update={"quality_gate_enabled": True}))


def _usage_of(raw: Optional[Dict[str, Any]]) -> Usage:
    if not raw:
        return Usage(estimated=False)
    return Usage(
        vision_input_tokens=int(raw.get("promptTokenCount") or 0),
        vision_output_tokens=int(raw.get("candidatesTokenCount") or 0),
        vision_thought_tokens=int(raw.get("thoughtsTokenCount") or 0),
        estimated=False,
    )

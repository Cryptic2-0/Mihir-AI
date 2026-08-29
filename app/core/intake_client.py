"""The one call the intake check makes, and what it costs.

Structurally the same client `app/core/vision_client.py` is -- one
`generateContent`, a response schema, temperature 0 with a hotter rung kept for
the one failure a retry is known to fix -- against a much smaller questionnaire.
What differs is the size, and the size is the reason this exists:

    the layer-two questionnaire   58 fields, ~2,145 prompt tokens, ~694 out
    this                           7 fields,   ~700 prompt tokens,   ~80 out

Output bills at 8.3x input, so the difference is not proportional to the field
count -- it is most of the bill. At the configured rates one intake check is
about $0.0003 against $0.0025 for the questionnaire, which is what makes it
worth putting in front of it rather than reading the same facts out of it
afterwards.

**The thinking budget is not optional here.** Thought tokens bill at the output
rate, and on a call whose honest output is eighty tokens an unconstrained
thinking budget is not a surcharge, it is a multiplier. `INTAKE_THINKING`
defaults to 0 for the same reason `SCENE_THINKING` does.

**`maxOutputTokens` is small on purpose.** The questionnaire's cap is 5,000
because an answer dense with transcription genuinely runs long. Nothing here
transcribes anything: the only free text is one bounded sentence. A call that
runs past a few hundred tokens is a repetition loop, and the cap is what decides
what that loop costs -- not whether the answer is right.
"""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient
from app.core.image_fields import salvage_json
from app.core.intake_model import (
    PROMPT,
    RESPONSE_SCHEMA,
    build_prompt,
    build_schema,
    coerce,
    validate,
)
from app.core.vision_client import _sum_usage, _temperature_ladder, _thinking_config

logger = logging.getLogger(__name__)

__all__ = [
    "PROMPT",
    "RESPONSE_SCHEMA",
    "GeminiIntakeClient",
    "IntakeAnswer",
    "get_intake_client",
    "reset_intake_client",
]


@dataclass(frozen=True)
class IntakeAnswer:
    """One reading of one photograph by the intake questionnaire.

    The verdict is deliberately NOT on this object. This is what the model said;
    what the service does about it is `app/core/intake_model.REUPLOAD_RULES`
    applied by `app/core/intake_gate.py`, and keeping them apart is what lets a
    rule be switched off without re-reading a single image.
    """

    fields: Dict[str, Any] = field(default_factory=dict)
    model: str = ""
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    thought_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    schema_problems: List[str] = field(default_factory=list)
    answer_temperature: float = 0.0
    truncated: bool = False

    @classmethod
    def from_answer(cls, answer: Dict[str, Any], model: str = "",
                    usage: Optional[Dict[str, Any]] = None,
                    temperature: float = 0.0, truncated: bool = False) -> "IntakeAnswer":
        problems = validate(answer)
        usage = usage or {}
        return cls(
            fields=coerce(answer),
            model=model,
            prompt_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            thought_tokens=usage.get("thoughtsTokenCount"),
            total_tokens=usage.get("totalTokenCount"),
            schema_problems=problems,
            answer_temperature=temperature,
            truncated=truncated,
        )


class GeminiIntakeClient(GeminiHTTPClient):
    """Asks the intake questionnaire against generateContent."""

    def __init__(self):
        settings = get_settings()
        super().__init__(settings.gemini_intake_model or settings.gemini_vision_model)
        self.prompt = build_prompt()
        self.schema = build_schema()
        self.thinking = _thinking_config(settings.intake_thinking)
        self.temperature = settings.intake_temperature
        self.max_output_tokens = settings.intake_max_output_tokens
        self.retry_temperatures = _temperature_ladder(settings.intake_retry_temperatures)

    async def check_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> IntakeAnswer:
        """Ask the questionnaire, retrying hotter only if the answer truncated.

        The same policy the vision probe follows and for the same measured
        reason: greedy decoding at temperature 0 occasionally falls into a
        repetition loop inside a free-text field, and that is the one failure a
        different temperature is known to fix. A 400, a block or a transport
        failure is final -- asking the same question again at 0.5 will not
        change it.

        Tokens burned by a discarded attempt are carried on the result, and on
        the raised error when every rung fails: Google bills for a runaway
        answer whether or not we could parse it.
        """
        spent: List[Dict[str, Any]] = []
        cut_off: Optional[Dict[str, Any]] = None
        ladder = [self.temperature, *self.retry_temperatures]

        for attempt, temperature in enumerate(ladder):
            body = None
            try:
                body = await self._call(image_bytes, mime_type, temperature)
                return self._parse(body, temperature=temperature, wasted=spent)
            except GeminiAPIError as exc:
                if exc.usage:
                    spent.append(exc.usage)
                if "MAX_TOKENS" not in str(exc):
                    exc.usage = _sum_usage(spent)
                    raise
                cut_off = body
                if attempt < len(ladder) - 1:
                    logger.warning(
                        "Intake answer truncated at temperature %s; retrying hotter", temperature
                    )

        salvaged = self._salvage(cut_off, ladder[-1], spent)
        if salvaged is not None:
            return salvaged
        raise GeminiAPIError(
            f"Intake model '{self.model}' truncated at every temperature and "
            f"nothing could be salvaged",
            usage=_sum_usage(spent),
        )

    def _salvage(self, body: Optional[Dict[str, Any]], temperature: float,
                 spent: List[Dict[str, Any]]) -> Optional[IntakeAnswer]:
        """Recover the complete fields from the last truncated answer.

        Worth doing even on a questionnaire this short, and for a reason
        particular to it: the fields come back in a fixed order and the only
        unbounded-ish one, `intake_note`, is last. An answer that died inside
        that sentence still carries all four decisions above it, which is the
        whole verdict.
        """
        if not body:
            return None
        candidate = (body.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        answer = salvage_json(text or "")
        if answer is None:
            return None
        logger.warning("Intake answer truncated at every temperature; salvaged %d fields", len(answer))
        return IntakeAnswer.from_answer(
            answer, model=self.model, usage=_sum_usage(spent),
            temperature=temperature, truncated=True,
        )

    async def _call(self, image_bytes: bytes, mime_type: str, temperature: float) -> Dict[str, Any]:
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        generation_config: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseSchema": self.schema,
            "temperature": temperature,
            "maxOutputTokens": self.max_output_tokens,
        }
        if self.thinking is not None:
            generation_config["thinkingConfig"] = self.thinking
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type, "data": encoded}},
                {"text": self.prompt},
            ]}],
            "generationConfig": generation_config,
        }
        return await self.post("generateContent", payload)

    def _parse(self, body: Dict[str, Any], temperature: float = 0.0,
               wasted: Optional[List[Dict[str, Any]]] = None) -> IntakeAnswer:
        usage = body.get("usageMetadata") or {}
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"Intake model '{self.model}' returned nothing ({reason})", usage=usage
            )

        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"Intake model '{self.model}' returned no text part "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            )

        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            raise GeminiAPIError(
                f"Intake model '{self.model}' returned malformed JSON "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            ) from None
        if not isinstance(parsed, dict):
            raise GeminiAPIError(
                f"Intake model '{self.model}' did not return an object", usage=usage
            )

        answer = IntakeAnswer.from_answer(
            parsed,
            model=self.model,
            usage=_sum_usage([*(wasted or []), usage]),
            temperature=temperature,
        )
        if answer.schema_problems:
            logger.info("Intake answer had %d schema problem(s): %s",
                        len(answer.schema_problems), "; ".join(answer.schema_problems[:5]))
        return answer


_intake_client: Optional[GeminiIntakeClient] = None


def get_intake_client() -> GeminiIntakeClient:
    global _intake_client
    if _intake_client is None:
        _intake_client = GeminiIntakeClient()
    return _intake_client


def reset_intake_client() -> None:
    """Drop the cached client. Used by tests and on config change."""
    global _intake_client
    _intake_client = None

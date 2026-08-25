"""The one call that reads a drawing, and the cost ceiling in front of it.

Structurally the same client `app/core/vision_client.py` is -- one
`generateContent`, a response schema, a temperature ladder for the one failure a
retry is known to fix -- against a different questionnaire and a different
trigger. What differs is worth stating:

**It is never in the ingest path.** The vision probe runs on every image the
service takes in. This runs when somebody posts a drawing to `/takeoff`, which
the corpus census says is nobody's accident: of 2,083 ingested images, zero are
drawings. Nothing here is on the per-image bill.

**The answer is larger, so the cap is higher.** A room schedule of 24 entries at
seven fields each is an order of magnitude more output than the image
questionnaire's fifty-odd scalars, and `TAKEOFF_MAX_OUTPUT_TOKENS` is set for
that. The same reasoning as `SCENE_MAX_OUTPUT_TOKENS` applies to the number:
it is a ceiling, not a reservation, and what it really decides is the price of a
repetition loop rather than the correctness of an answer.

**A drawing is a detail image, and detail is what it is for.** A plan
downscaled until its dimension strings blur is a plan with no dimensions on it,
and every downstream null traces back to that. The endpoint therefore does not
resize, and `MAX_UPLOAD_BYTES` is the only bound.
"""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.costing import Usage, from_usage_metadata
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient
from app.core.image_fields import salvage_json
from app.core.takeoff_model import (
    PROMPT,
    RESPONSE_SCHEMA,
    TAKEOFF_FIELDS,
    build_prompt,
    coerce,
    validate,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DrawingReading",
    "GeminiTakeOffClient",
    "get_takeoff_client",
    "read_drawing",
    "reset_takeoff_client",
    "takeoff_enabled",
]


@dataclass(frozen=True)
class DrawingReading:
    """What the model read off one drawing, plus what it cost to ask."""

    fields: Dict[str, Any]
    model: str = ""
    usage: Usage = field(default_factory=Usage)
    schema_problems: List[str] = field(default_factory=list)
    answer_temperature: float = 0.0
    truncated: bool = False

    @classmethod
    def from_answer(cls, answer, model="", usage=None, temperature=0.0, truncated=False):
        return cls(
            fields=coerce(answer),
            model=model,
            usage=from_usage_metadata(usage or {}),
            schema_problems=validate(answer),
            answer_temperature=temperature,
            truncated=truncated,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model": self.model,
            "answer_temperature": self.answer_temperature,
            "truncated": self.truncated,
            "schema_problems": list(self.schema_problems),
            "usage": self.usage.to_dict(),
        }


def takeoff_enabled(settings=None) -> bool:
    """Whether the take-off route can call anything at all."""
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    return bool(getattr(settings, "takeoff_enabled", False)) and bool(settings.gemini_api_key)


def _temperature_ladder(setting: str) -> List[float]:
    rungs = []
    for part in (setting or "").split(","):
        try:
            rungs.append(float(part.strip()))
        except ValueError:
            continue
    return rungs


class GeminiTakeOffClient(GeminiHTTPClient):
    """Asks the take-off questionnaire of one drawing image."""

    def __init__(self):
        from app.config import get_settings

        settings = get_settings()
        super().__init__(settings.takeoff_model or settings.gemini_vision_model)
        self.prompt = PROMPT
        self.schema = json.loads(json.dumps(RESPONSE_SCHEMA))
        self.temperature = settings.takeoff_temperature
        self.max_output_tokens = settings.takeoff_max_output_tokens
        self.retry_temperatures = _temperature_ladder(settings.takeoff_retry_temperatures)

    async def read(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> DrawingReading:
        """One reading, retried hotter only if the answer was cut off.

        The same ladder-then-salvage the vision probe uses, and for the same
        reason: a truncated answer that died inside the room schedule still has
        every field before it, and the fields come back in `propertyOrdering`.
        A partial room schedule is a real partial estimate; discarding it and
        billing for nothing is not better.
        """
        spent: List[Dict[str, Any]] = []
        cut_off: Optional[Dict[str, Any]] = None
        ladder = [self.temperature, *self.retry_temperatures]

        for attempt, temperature in enumerate(ladder):
            body = None
            try:
                body = await self._call(image_bytes, mime_type, temperature)
                return self._parse(body, temperature, spent)
            except GeminiAPIError as exc:
                if exc.usage:
                    spent.append(exc.usage)
                if "MAX_TOKENS" not in str(exc):
                    raise
                cut_off = body
                if attempt < len(ladder) - 1:
                    logger.warning(
                        "Take-off answer truncated at temperature %s; retrying hotter", temperature
                    )

        salvaged = self._salvage(cut_off, ladder[-1], spent)
        if salvaged is not None:
            return salvaged
        raise GeminiAPIError(
            f"Take-off model '{self.model}' truncated at every temperature and "
            f"nothing could be salvaged"
        )

    async def _call(self, image_bytes: bytes, mime_type: str, temperature: float):
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        return await self.post("generateContent", {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type, "data": encoded}},
                {"text": self.prompt},
            ]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": self.schema,
                # Zero for the same reason the vision probe is zero: two runs
                # over one drawing have to produce one estimate, or the numbers
                # cannot be quoted.
                "temperature": temperature,
                "maxOutputTokens": self.max_output_tokens,
            },
        })

    def _text(self, body: Dict[str, Any]) -> Optional[str]:
        candidate = (body.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        return next((part["text"] for part in parts if "text" in part), None)

    def _parse(self, body, temperature, spent) -> DrawingReading:
        usage = body.get("usageMetadata") or {}
        if not body.get("candidates"):
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"Take-off model '{self.model}' returned nothing ({reason})", usage=usage
            )
        text = self._text(body)
        if text is None:
            raise GeminiAPIError(
                f"Take-off model '{self.model}' returned no text part", usage=usage
            )
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            raise GeminiAPIError(
                f"Take-off model '{self.model}' returned malformed JSON", usage=usage
            ) from None
        if not isinstance(parsed, dict):
            raise GeminiAPIError(
                f"Take-off model '{self.model}' did not return an object", usage=usage
            )

        reading = DrawingReading.from_answer(
            parsed, model=self.model, usage=usage, temperature=temperature
        )
        if reading.schema_problems:
            logger.info(
                "Take-off answer had %d off-schema field(s): %s",
                len(reading.schema_problems), "; ".join(reading.schema_problems[:5]),
            )
        return reading

    def _salvage(self, body, temperature, spent) -> Optional[DrawingReading]:
        if not body:
            return None
        answer = salvage_json(self._text(body) or "")
        if answer is None:
            return None
        logger.warning(
            "Take-off answer truncated at every temperature; salvaged %d of %d fields",
            len(answer), len(TAKEOFF_FIELDS),
        )
        return DrawingReading.from_answer(
            answer, model=self.model, usage=body.get("usageMetadata") or {},
            temperature=temperature, truncated=True,
        )


_client: Optional[GeminiTakeOffClient] = None


def get_takeoff_client() -> GeminiTakeOffClient:
    global _client
    if _client is None:
        _client = GeminiTakeOffClient()
    return _client


def reset_takeoff_client() -> None:
    """Drop the cached client. Used by tests and on config change."""
    global _client
    _client = None


async def read_drawing(image_bytes: bytes, mime_type: str = "image/jpeg") -> DrawingReading:
    """Read one drawing with the shared client."""
    return await get_takeoff_client().read(image_bytes, mime_type)

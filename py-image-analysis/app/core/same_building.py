"""Is the building in a new visit photo the one in the account's earlier photos? Ask Gemini.

"Different building" was decided from two numbers -- the photo's similarity to
the account's own photos and how far the 59 answers agreed -- and on the
2026-10-14 bench it never fired: different buildings scored 0.72-0.82 and
0.74-0.87, inside the range of honest visits, because the faces in visit
photographs dominate the similarity and any two construction sites answer the
questionnaire alike. So the question is now put to Gemini with the pictures,
and nothing else decides it.

**One call per upload, only when there is something to compare.** The new
photograph first, then up to `SAME_BUILDING_PHOTOS` of the account's most recent
earlier photographs, each shrunk to `SAME_BUILDING_MAX_PX` (one image tile,
about 258 tokens). About $0.0021 (Rs 0.18) a check on gemini-2.5-flash, most
of it thinking.

Measured 2026-10-14 on the fraud bench, each case's photo beside its account's
three stored photos:

    gemini-2.5-flash             different buildings (10)    honest visits (25)
    no thinking                  5 different, 4 same         4 different
    thinking budget 1024         8 different, 2 unsure       3 different

Two of the three honest visits called different look, by eye, like another
building (a finished painted house; a tin shed); the third is a close-up of a
gate. Two prompt rules carried most of the gain before thinking did: a photo
without the building is `unsure` (selfies, shop interiors, dark frames were
half the false alarms), and matching ANY one earlier photo is `same` -- an
account's history often shows more than one building.

**Never raises.** A photograph that cannot be fetched or an answer that cannot
be read comes back as `unsure` with the reason, and no rule fires on it.
"""
from __future__ import annotations

import base64
import io
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from app.core.gemini_client import GeminiHTTPClient
from app.core.tamper_check import _thinking

logger = logging.getLogger(__name__)

__all__ = ["SameBuilding", "SameBuildingClient", "ask", "get_same_building_client",
           "reset_same_building_client", "ANSWERS"]

ANSWERS = ("same", "different", "unsure")

PROMPT = """You are checking a field visit to a house or building under construction.

The FIRST image is a new visit photo. The other images are earlier visit photos filed for the same customer.

Question: is the building or site in the first image the same one as in the earlier photos?

First, say whether the first image shows the building or site at all. It does not when it is mostly people (a selfie), the inside of a room or shop, a close-up of a wall, door, gate or material, or too dark or blurred to see. Then answer "unsure". Answer "unsure" too when none of the earlier photos shows the building.

Then compare only what does not change between visits: the building's shape and footprint, the plot and its boundary wall, the neighbouring buildings, the road, trees, poles and wires, and what lies behind.
- The earlier photos need not all show the same thing. It is the same building when it matches any one of them.
- Building work moves on between visits: pillars become walls, walls get plaster and paint, floors are added, scaffolding and bamboo props come and go, sand and bricks are moved. None of that makes it a different building.
- Photos are taken from other sides, angles and distances, and some are rotated sideways.
- Ignore the people. Faces and who is standing there do not matter.

Answer "different" only when you can name something permanent in the first image that clearly matches none of the earlier photos. Answer "same" when it matches one of them, and "unsure" otherwise.

Give one short sentence naming what you compared."""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "shows_building": {"type": "BOOLEAN"},
        "same_building": {"type": "STRING", "enum": list(ANSWERS)},
        "reason": {"type": "STRING", "maxLength": 240},
    },
    "required": ["shows_building", "same_building", "reason"],
    "propertyOrdering": ["shows_building", "same_building", "reason"],
}


@dataclass
class SameBuilding:
    """What Gemini said, or why it was not asked."""

    answer: str = "not_asked"
    reason: str = ""
    photos: int = 0
    # The candidate indexes of the earlier photographs it was shown, newest first.
    compared: List[int] = field(default_factory=list)
    model: str = ""
    prompt_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    error: str = ""

    def usage(self):
        """What the call spent, as the judgement's own usage counts it: vision tokens."""
        from app.core.costing import Usage

        return Usage(vision_input_tokens=self.prompt_tokens, vision_output_tokens=self.output_tokens,
                     vision_thought_tokens=self.thought_tokens, estimated=False)

    def cost_usd(self, settings=None) -> float:
        return self.usage().cost_usd(settings or _settings())


def _shrink(image_bytes: bytes, max_px: int) -> bytes:
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as opened:
        picture = ImageOps.exif_transpose(opened).convert("RGB")
    picture.thumbnail((max_px, max_px))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=85)
    return out.getvalue()


class SameBuildingClient(GeminiHTTPClient):
    """One `generateContent`: the new photo and the earlier ones in, one word out."""

    def __init__(self, settings=None):
        settings = settings or _settings()
        super().__init__(settings.same_building_model or settings.judge_model
                         or settings.gemini_vision_model)
        self.thinking = _thinking(settings.same_building_thinking)
        self.max_px = int(settings.same_building_max_px)
        self.max_output_tokens = int(settings.same_building_max_output_tokens)

    def payload(self, upload: bytes, earlier: Sequence[bytes]) -> Dict[str, Any]:
        parts: List[Dict[str, Any]] = []
        for picture in (upload, *earlier):
            parts.append({"inlineData": {"mimeType": "image/jpeg",
                                         "data": base64.b64encode(_shrink(picture, self.max_px)).decode("ascii")}})
        parts.append({"text": PROMPT})
        # Thought tokens count against the cap, so a thinking budget is room on
        # top of the answer's own, or the answer is cut off unread.
        budget = (self.thinking or {}).get("thinkingBudget")
        room = self.max_output_tokens + (budget if isinstance(budget, int) and budget > 0 else 0)
        config: Dict[str, Any] = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
            "maxOutputTokens": room,
        }
        if self.thinking is not None:
            config["thinkingConfig"] = self.thinking
        return {"contents": [{"parts": parts}], "generationConfig": config}

    async def check(self, upload: bytes, earlier: Sequence[bytes]) -> SameBuilding:
        """Ask once. Never raises."""
        try:
            body = await self.post("generateContent", self.payload(upload, earlier))
        except Exception as exc:  # noqa: BLE001 -- never fatal to a verdict
            return SameBuilding(answer="unsure", model=self.model, photos=len(earlier),
                                error=str(exc)[:300])
        return self.read(body, len(earlier))

    def read(self, body: Dict[str, Any], photos: int) -> SameBuilding:
        usage = body.get("usageMetadata") or {}
        spent = dict(model=self.model, photos=photos,
                     prompt_tokens=int(usage.get("promptTokenCount") or 0),
                     output_tokens=int(usage.get("candidatesTokenCount") or 0),
                     thought_tokens=int(usage.get("thoughtsTokenCount") or 0))
        candidate: Any = {}
        try:
            candidate = (body.get("candidates") or [{}])[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            answer = json.loads(next(part["text"] for part in parts if "text" in part))
            word = str(answer.get("same_building") or "").strip().lower()
        except (StopIteration, KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            why = candidate.get("finishReason") if isinstance(candidate, dict) else None
            return SameBuilding(answer="unsure", error=f"the answer could not be read "
                                f"({why or type(exc).__name__})", **spent)
        if word not in ANSWERS:
            return SameBuilding(answer="unsure", error=f"an answer outside the three: {word!r}", **spent)
        reason = str(answer.get("reason") or "").strip()[:240]
        if answer.get("shows_building") is False:
            # A photo without the building cannot be of a different one.
            return SameBuilding(answer="unsure", reason=reason, **spent)
        return SameBuilding(answer=word, reason=reason, **spent)


def _day(value: Any) -> str:
    return str(value or "").strip()[:10]


async def ask(brief, settings=None, client=None) -> SameBuilding:
    """Put the upload beside the account's most recent earlier photographs. Never raises.

    **Earlier means on or before the upload's own visit.** The prompt calls them
    earlier, and when a backfill checks an old visit the account's newest photos
    are months LATER: a foundation set beside the storeys later built on it read
    as another building -- 56 of 56 "unlike the dealer's photos" flags on the
    2026-10-27 top-50 run. An upload with no date keeps the newest, as before.
    Only this question is narrowed; the reuse searches still see every photo.
    """
    settings = settings or _settings()
    own = [one for one in brief.candidates
           if one.same_dealer is True and not one.same_image and one.source_url]
    upload_day = _day(brief.upload.visit_date)
    if upload_day:
        own = [one for one in own if _day(one.visit_date) and _day(one.visit_date) <= upload_day]
    own.sort(key=lambda one: str(one.visit_date or ""), reverse=True)
    own = own[: max(0, int(settings.same_building_photos))]
    if not own or not brief.upload.source_url:
        return SameBuilding()
    from app.core.image_fetch import fetch_image

    try:
        upload, _ = await fetch_image(brief.upload.source_url)
    except Exception as exc:  # noqa: BLE001
        return SameBuilding(answer="unsure", error=f"the photo could not be fetched: {exc}"[:300])
    earlier, compared = [], []
    for one in own:
        try:
            data, _ = await fetch_image(one.source_url)
        except Exception as exc:  # noqa: BLE001 -- one missing photo is not the check
            logger.info("Could not fetch %s for the building check: %s", one.source_url, exc)
            continue
        earlier.append(data)
        compared.append(one.index)
    if not earlier:
        return SameBuilding(answer="unsure", error="none of the earlier photos could be fetched")
    try:
        found = await (client or get_same_building_client()).check(upload, earlier)
    except Exception as exc:  # noqa: BLE001 -- a picture PIL cannot open, say
        return SameBuilding(answer="unsure", photos=len(earlier), compared=compared,
                            error=f"{type(exc).__name__}: {exc}"[:300])
    found.compared = compared
    return found


_client: Optional[SameBuildingClient] = None


def get_same_building_client() -> SameBuildingClient:
    global _client
    if _client is None:
        _client = SameBuildingClient()
    return _client


def reset_same_building_client() -> None:
    global _client
    _client = None


def _settings():
    from app.config import get_settings

    return get_settings()

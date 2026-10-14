"""Is this a photograph of the scene, taken just now -- or of something else.

Everything else in this pipeline asks what a photograph SHOWS. This asks what it
IS: a camera pointed at a building, or a camera pointed at a screen showing one;
a photograph, or a screenshot of one; a picture as taken, or one a tool has been
at. Four questions, one call, one photograph.

**Its own call, and that is the design.** The front door's questionnaire and the
judge's prompt are both fitted, and both have been shown to move when a rule is
added to them -- "this is not fraud" rules took the judge's duplicate detection
from 18 of 19 to between 1 and 5. So nothing here is a field on either. It is a
fixed, versioned question of its own (`PROMPT_VERSION`), asked once of a new
photograph the front door has accepted, and stored beside the answer it gave
(`app/core/tamper_record.py`) so a change of wording is a new version and never
a silent re-reading of old rows.

**What the model said and what the service does about it are kept apart**, the
way `intake_model` keeps them. The answer is four levels and a sentence. Whether
a level puts the photograph in front of head office is `TamperFinding.flags`,
read off settings: a bar (`TAMPER_FLAG_LEVEL`) and a switch per check. A check
can be switched off without re-reading a single image, and the level it gave is
still on the row.

**A yes is worth more than a no.** A vision model asked whether a picture is
genuine leans towards whatever looks plausible; it misses subtle edits and it
cannot see an invisible watermark. So this is one-directional by construction:
`clear` raises a review, and `no` clears nothing -- no code anywhere reads the
absence of a finding here as evidence that a photograph is sound.

**Measured, 2026-10-13, this wording on gemini-3.1-flash-lite** -- 200 real visit
photographs and 56 made cases, `docs/tamper_check.md`:

    real photographs               2 of 200 raised, both photographed screens by eye
    screenshot (simulated)        12 of 12
    photographed screen (simulated)
        device in frame            8 of 8
        a sliver of it showing     5 of 6
        cropped inside the screen  4 of 8
    hand-edited date stamp         0 of 8      genuine stamps raised: 0 of 8
    AI-edited or AI-made           0 of 6

    $0.000475 a photograph, about 1,590 tokens in and 50 out, 2 s

So it is a check for a photograph OF something, and it is blind to a photograph
that was changed. The six AI cases were made with Google's own image model and
nothing asked here -- gemini-3.8-flash included -- saw one of them. An edited
copy of an earlier photograph is the near-copy check's to find, not this one's.

**The half that works on an AI edit is the free one.** Asking the model found
none of the six, so by default it is not asked (TAMPER_ASK_MODEL) and what runs
is `tool_shape`: an image tool writes sizes a phone camera does not, and the
shape survives the app. See TOOL_SHAPES for what was measured and what defeats
it. The other reliable finder of an AI edit is not here at all -- it is the
near-copy check in the compare stage, which lined 4 of the 5 edits up with the
photographs they were made from.

**Only the AI findings raise a review out of the box.** The screen, screenshot
and stamp answers are still recorded when the model is asked, but their switches
are off: a photograph of a screen is the questionnaire's `rephotograph_suspected`
and the compare stage's to act on.

**Never fatal.** A failed or unreadable answer comes back as an unanswered
finding with the bill it ran up, and the ingest carries on exactly as it did
before this step existed.
"""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.core.gemini_client import GeminiHTTPClient

logger = logging.getLogger(__name__)

__all__ = [
    "CHECKS",
    "CHECK_KEYS",
    "EVIDENCE_LIMIT",
    "LEVELS",
    "PROMPT",
    "PROMPT_VERSION",
    "RESPONSE_SCHEMA",
    "SHAPE_FLAG",
    "SHAPE_LABEL",
    "TOOL_SHAPES",
    "TamperClient",
    "TamperFinding",
    "coerce",
    "get_tamper_client",
    "reset_tamper_client",
    "shape_of",
    "shape_sentence",
    "tool_shape",
]

# Bumped whenever PROMPT or the schema changes. Written on every row, so the
# measurements taken against one wording are never read as being about another.
PROMPT_VERSION = "1"

# Weakest first, so a level's position is its rank.
LEVELS = ("no", "possible", "clear")

# The four questions. `setting` is the switch that lets the check raise a flag;
# the answer is recorded whether or not it is on.
CHECKS = (
    {"key": "recaptured", "label": "Photo of a screen or print",
     "setting": "tamper_flag_recaptured"},
    {"key": "screenshot", "label": "Screenshot",
     "setting": "tamper_flag_screenshot"},
    {"key": "stamp_edited", "label": "Edited stamp",
     "setting": "tamper_flag_stamp_edited"},
    {"key": "ai_made", "label": "AI-made or pasted in",
     "setting": "tamper_flag_ai_made"},
)
CHECK_KEYS = tuple(check["key"] for check in CHECKS)
_LABELS = {check["key"]: check["label"] for check in CHECKS}

# --- the free half: the shape of the picture ---------------------------------
#
# An image model does not write the size it was given. It writes one of a short
# list of its own, and they are not a camera's: Gemini's "3:4" is 864x1184, which
# is 0.730 where a phone's 3:4 is 0.750. The app shrinks a photograph and keeps
# its shape, so the ratio is still there when the file arrives -- 95.3% of 469
# real visit photographs were 4:3, 16:9 or a tall full-screen mode to within half
# a per cent.
#
# Measured 2026-10-13: NONE of those 469 has one of these shapes, and 4 of the 5
# photographs edited by `gemini-2.5-flash-image` do. The fifth came back 21:9 and
# the one generated from text came back square, which are the two shapes left out
# below because a phone writes them too: square is a camera mode (2.6% of the
# 469) and 21:9 sits 0.35% from a 20.5:9 phone, inside the rounding at this size.
#
# Gemini's sizes were seen here; OpenAI's and the SDXL family's are the sizes
# those tools document, and were not generated for this test. What defeats it is
# plain: crop the edited picture, or screenshot it, and the shape is gone. It is
# evidence that costs nothing, and no more than that.
#
# Portrait, width then height; the landscape twin of each is the same shape.
TOOL_SHAPES = (
    (832, 1248, "Gemini, OpenAI"),
    (864, 1184, "Gemini"),
    (896, 1152, "Gemini, SDXL"),
    (768, 1344, "Gemini, SDXL, DALL-E 3"),
    (832, 1216, "SDXL, Flux"),
)
# The key this finding carries in `flags`, and the switch that lets it raise.
SHAPE_FLAG = "ai_shape"
_SHAPE_SETTING = "tamper_flag_ai_shape"
SHAPE_LABEL = "AI tool picture shape"
_LABELS[SHAPE_FLAG] = SHAPE_LABEL
# Half a per cent. One pixel of rounding at 500 px is 0.2, and the nearest a
# camera shape comes to any of these is 1.6.
_SHAPE_TOLERANCE = 0.005
# Below this the rounding is as large as the difference being measured.
_SHAPE_MIN_LONG_SIDE = 300


def tool_shape(width: Any, height: Any) -> str:
    """The image tool whose size this picture has the shape of, or '' for none.

    Reads as "864x1184 (Gemini)". Either way round, at any scale.
    """
    try:
        short, long = sorted((int(width), int(height)))
    except (TypeError, ValueError):
        return ""
    if short <= 0 or long < _SHAPE_MIN_LONG_SIDE:
        return ""
    ratio = short / float(long)
    for tool_width, tool_height, who in TOOL_SHAPES:
        if abs(ratio / (tool_width / float(tool_height)) - 1.0) <= _SHAPE_TOLERANCE:
            return f"{tool_width}x{tool_height} ({who})"
    return ""


def shape_sentence(shape: str) -> str:
    """The shape finding as a sentence a reviewer can read, or '' for none."""
    if not shape:
        return ""
    return (f"The picture has the shape of {shape}, a size an AI image tool writes "
            f"and a phone camera does not.")


def shape_of(image_bytes: bytes) -> str:
    """`tool_shape` for a file. Never raises; an unreadable file has no shape."""
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            return tool_shape(*image.size)
    except Exception:  # noqa: BLE001 -- never fatal to an ingest
        return ""


# The one sentence, bounded on the way in as well as by the schema.
EVIDENCE_LIMIT = 240

# The wording that was measured. Changing it means bumping PROMPT_VERSION.
PROMPT = (
    "You are checking one photograph filed by a field employee as proof of a visit to a "
    "house under construction in India. It should be a photograph taken just now, by the "
    "phone's own camera, of the real scene. Decide whether anything visible says otherwise. "
    "Judge only what you can see in the image. Most photographs are genuine, so answer "
    "\"no\" unless you can point at something specific.\n\n"
    "Answer each of the four checks with one of:\n"
    "  \"clear\"    you can point to unmistakable visible evidence\n"
    "  \"possible\" something suggests it but has an innocent explanation too\n"
    "  \"no\"       nothing visible suggests it\n\n"
    "recaptured: the camera was pointed at a screen (phone, laptop, monitor, TV) or at a "
    "printed photograph, not at the real scene. Evidence: a device edge or bezel around the "
    "picture, screen glare or reflections lying over the scene, a visible pixel grid or "
    "rainbow moire bands, a picture inside the picture with skewed edges, paper edges, "
    "folds or print dots. A person holding a phone in a selfie is not this.\n\n"
    "screenshot: the image is a screen capture, or was saved out of another app, not taken "
    "by the camera. Evidence: a status bar (clock, battery, signal), navigation buttons, app "
    "toolbars or icons, chat bubbles, a strip of gallery thumbnails, a caption bar, wide "
    "black bars above and below the picture.\n\n"
    "stamp_edited: a date, time, place or other text overlaid on the photograph has been "
    "altered. Evidence: part of the stamp in a different font, size, colour or sharpness "
    "from the rest, a painted-over box behind some characters, misaligned or doubled "
    "characters. A camera watermark, a phone-model mark, or a date or GPS stamp that looks "
    "uniform is normal and is \"no\".\n\n"
    "ai_made: the picture, or part of it, was generated or altered by an AI image tool, or "
    "a person or object was pasted in. Evidence: garbled or melted lettering on signs, "
    "bricks, bars or scaffolding that merge or bend impossibly, a cut-out edge or halo "
    "around a person, light or shadow on a person that does not match the scene, waxy "
    "over-smooth surfaces. Ordinary blur, JPEG blockiness, lens flare, a beauty filter on a "
    "face and harsh sunlight are not this.\n\n"
    "evidence: one short sentence naming exactly what you saw and where, for any check that "
    "is not \"no\". An empty string when all four are \"no\"."
)

RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        **{key: {"type": "STRING", "enum": list(LEVELS)} for key in CHECK_KEYS},
        "evidence": {"type": "STRING", "maxLength": EVIDENCE_LIMIT},
    },
    "required": [*CHECK_KEYS, "evidence"],
    # The decisions first and the sentence last: an answer cut off inside the
    # sentence still carries all four.
    "propertyOrdering": [*CHECK_KEYS, "evidence"],
}


def coerce(answer: Optional[Dict[str, Any]]) -> Tuple[Dict[str, str], str]:
    """The four levels and the sentence, whatever shape the answer came in.

    Anything that is not one of LEVELS reads as `no`. That is the safe way round
    for a check whose only effect is to raise a review: a level this code does
    not recognise must not be able to put a photograph in front of head office.
    """
    answer = answer if isinstance(answer, dict) else {}
    levels: Dict[str, str] = {}
    for key in CHECK_KEYS:
        value = str(answer.get(key) or "").strip().lower()
        levels[key] = value if value in LEVELS else "no"
    evidence = " ".join(str(answer.get("evidence") or "").split())[:EVIDENCE_LIMIT]
    return levels, evidence


def _no_levels() -> Dict[str, str]:
    return {key: "no" for key in CHECK_KEYS}


@dataclass(frozen=True)
class TamperFinding:
    """One reading of one photograph.

    `error` non-empty means the question was not answered, which is NOT the same
    as four `no`s -- `answered` says which, and the record keeps both apart.
    `asked` false means the model was never asked at all (TAMPER_ASK_MODEL off),
    which is a third thing again. `shape` is the free half and owes nothing to
    either: it is set whenever the picture has an image tool's shape.
    """

    levels: Dict[str, str] = field(default_factory=_no_levels)
    evidence: str = ""
    model: str = ""
    prompt_version: str = PROMPT_VERSION
    prompt_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    error: str = ""
    asked: bool = True
    shape: str = ""

    @property
    def answered(self) -> bool:
        return not self.error

    @property
    def shape_note(self) -> str:
        """The shape finding as a sentence a reviewer can read, or ''."""
        return shape_sentence(self.shape)

    def flags(self, settings=None) -> List[str]:
        """What puts this photograph in front of a reviewer: the model's checks in
        CHECKS order, then the shape."""
        settings = settings or _settings()
        raised: List[str] = []
        if self.asked and self.answered:
            bar = str(getattr(settings, "tamper_flag_level", "clear") or "clear").strip().lower()
            # An unrecognised bar is read as the strictest one rather than the laxest.
            floor = LEVELS.index(bar) if bar in LEVELS[1:] else LEVELS.index("clear")
            raised = [
                check["key"] for check in CHECKS
                if bool(getattr(settings, check["setting"], True))
                and LEVELS.index(self.levels.get(check["key"], "no")) >= floor
            ]
        # Read off the file, so a model that was not asked, or could not answer,
        # does not take it away.
        if self.shape and bool(getattr(settings, _SHAPE_SETTING, True)):
            raised.append(SHAPE_FLAG)
        return raised

    def flagged(self, settings=None) -> bool:
        return bool(self.flags(settings))

    def summary(self, settings=None) -> str:
        """What a reviewer reads: which checks, and the model's own sentence."""
        raised = self.flags(settings)
        if not raised:
            return ""
        named = ", ".join(
            _LABELS[key] if key == SHAPE_FLAG else f"{_LABELS[key]} ({self.levels[key]})"
            for key in raised
        )
        said = " ".join(part for part in (
            self.evidence, self.shape_note if SHAPE_FLAG in raised else ""
        ) if part)
        return f"{named}: {said}" if said else named

    def cost_usd(self, settings=None) -> float:
        """Dollars, at the tamper model's own rates. Thought tokens bill as output."""
        settings = settings or _settings()
        paid_in = self.prompt_tokens * float(settings.price_tamper_input_per_m)
        paid_out = (self.output_tokens + self.thought_tokens) * float(
            settings.price_tamper_output_per_m
        )
        return (paid_in + paid_out) / 1_000_000.0


def _thinking(setting: str) -> Optional[Dict[str, Any]]:
    """A number is Gemini 2.5's `thinkingBudget`, a word is 3.x's `thinkingLevel`."""
    value = str(setting or "").strip()
    if not value:
        return None
    try:
        return {"thinkingBudget": int(value)}
    except ValueError:
        return {"thinkingLevel": value.upper()}


class TamperClient(GeminiHTTPClient):
    """One `generateContent` per photograph: the picture in, four levels out."""

    def __init__(self):
        settings = _settings()
        super().__init__(settings.gemini_tamper_model or settings.gemini_vision_model)
        self.thinking = _thinking(settings.tamper_thinking)
        self.media_resolution = str(settings.tamper_media_resolution or "").strip()
        self.max_output_tokens = int(settings.tamper_max_output_tokens)

    def payload(self, image_bytes: bytes, mime_type: str) -> Dict[str, Any]:
        config: Dict[str, Any] = {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
            "maxOutputTokens": self.max_output_tokens,
        }
        if self.media_resolution:
            # The clues are fine detail -- a pixel grid, a halo round a pasted
            # date -- so the picture goes in at the highest detail on offer.
            config["mediaResolution"] = self.media_resolution
        if self.thinking is not None:
            config["thinkingConfig"] = self.thinking
        return {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type or "image/jpeg",
                                "data": base64.b64encode(image_bytes).decode("ascii")}},
                {"text": PROMPT},
            ]}],
            "generationConfig": config,
        }

    async def check(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> TamperFinding:
        """Ask the four questions of one photograph. Never raises."""
        try:
            body = await self.post("generateContent", self.payload(image_bytes, mime_type))
        except Exception as exc:  # noqa: BLE001 -- never fatal to an ingest
            return TamperFinding(model=self.model, error=str(exc)[:300])
        return self.read(body)

    def read(self, body: Dict[str, Any]) -> TamperFinding:
        """The finding in one response body, with what the call was billed."""
        usage = body.get("usageMetadata") or {}
        spent = {
            "model": self.model,
            "prompt_tokens": int(usage.get("promptTokenCount") or 0),
            "output_tokens": int(usage.get("candidatesTokenCount") or 0),
            "thought_tokens": int(usage.get("thoughtsTokenCount") or 0),
        }
        try:
            candidate = (body.get("candidates") or [{}])[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            text = next(part["text"] for part in parts if "text" in part)
            answer = json.loads(text)
            if not isinstance(answer, dict):
                raise ValueError("the answer was not an object")
        except (StopIteration, KeyError, IndexError, TypeError, ValueError) as exc:
            reason = (body.get("promptFeedback") or {}).get("blockReason") or type(exc).__name__
            return TamperFinding(error=f"the answer could not be read ({reason})", **spent)
        levels, evidence = coerce(answer)
        return TamperFinding(levels=levels, evidence=evidence, **spent)


_client: Optional[TamperClient] = None


def get_tamper_client() -> TamperClient:
    global _client
    if _client is None:
        _client = TamperClient()
    return _client


def reset_tamper_client() -> None:
    """Drop the cached client. Used by tests and on config change."""
    global _client
    _client = None


def _settings():
    from app.config import get_settings

    return get_settings()

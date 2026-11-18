"""Which way is up: stand a photograph upright before anything embeds or reads it.

**Why.** About a fifth of the CRM's visit photographs are saved on their side,
as JPEGs with no EXIF orientation tag, so nothing downstream can know they are
turned. The image embedding is not rotation-invariant -- one photograph against
itself turned 90 degrees measured 0.935 cosine, turned 180 measured 0.914 --
both under the 0.95 "same" bar. A photograph filed once upright and once on its
side was therefore never found to be the same photograph, which is the reuse this
service exists to catch.

**Asked as a choice, not as a direction.** Measured on 24 photographs verified
upright by eye, each turned four known ways (96 cases):

    "which of these four is upright" (this module)   94/96
    `image_orientation` enum, asked on its own         56/86
    "which edge of the image is up"                    56/86

The model recognises upright when it sees it and cannot name a turn: asked for a
direction it answered "rotated_90ccw" for 16 of 21 photographs turned clockwise,
which is why the corpus holds 829 `rotated_90ccw` rows against 13 `rotated_90cw`.
So the photograph goes in once, four ways round in a 2x2 grid, and the answer is a
letter. One image tile -- 352 tokens in, 7 out, $0.000123.

**What is turned is the copy the models see, never the photograph as filed.**
`image_id` is a hash of the filed bytes and the door, the challenge and the kept
original are all keyed on it; turning those bytes would give one photograph two
identities. The turn applied is recorded (`image_scenes.upright_turn`, and on the
vector's metadata), so the screen can draw the filed photograph the right way up.

**Never fatal.** A failed or unparseable answer returns no turn and the
photograph is read as filed, exactly as before this module existed.
"""
from __future__ import annotations

import base64
import io
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageDraw, ImageOps

from app.core import costing
from app.core.costing import Usage
from app.core.gemini_client import GeminiHTTPClient

logger = logging.getLogger(__name__)

CELL = 384
LETTERS = "ABCD"
# Cell i shows the photograph turned a further TURNS[i] degrees COUNTER-clockwise
# (PIL's direction). A 768x768 grid of 384 cells is exactly one image tile.
TURNS = (0, 90, 180, 270)
_TRANSPOSE = {
    90: Image.Transpose.ROTATE_90,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_270,
}

# The wording that was measured. Changing it changes the 94/96.
PROMPT = (
    "This image is a 2x2 grid of the SAME photograph shown four ways, labelled A (top left), "
    "B (top right), C (bottom left), D (bottom right). Exactly one is the right way up as the "
    "camera saw the world: sky or ceiling at the top, ground at the bottom, people standing "
    "upright, printed text readable. Which letter? Return JSON {\"upright\": \"A\"|\"B\"|\"C\"|\"D\"}."
)


@dataclass
class Upright:
    """The answer for one photograph.

    `turn` is degrees CLOCKWISE that stand the photograph as filed upright --
    0, 90, 180 or 270 -- which is also what a screen hands to CSS `rotate()`.
    None when the question could not be answered, which is not the same as 0.
    """

    turn: Optional[int] = None
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))
    error: str = ""


def _open(image_bytes: bytes) -> Image.Image:
    """The photograph as a browser shows it: EXIF orientation applied, RGB."""
    image = Image.open(io.BytesIO(image_bytes))
    return ImageOps.exif_transpose(image).convert("RGB")


def grid(image: Image.Image) -> bytes:
    """The photograph four ways round, lettered, as one JPEG."""
    sheet = Image.new("RGB", (CELL * 2, CELL * 2), "white")
    draw = ImageDraw.Draw(sheet)
    small = image.copy()
    small.thumbnail((768, 768))
    for index, turn in enumerate(TURNS):
        cell = small.transpose(_TRANSPOSE[turn]) if turn else small.copy()
        cell.thumbnail((CELL - 8, CELL - 8))
        x, y = (index % 2) * CELL, (index // 2) * CELL
        sheet.paste(cell, (x + (CELL - cell.width) // 2, y + (CELL - cell.height) // 2))
        draw.rectangle([x + 4, y + 4, x + 30, y + 30], fill="black")
        draw.text((x + 12, y + 10), LETTERS[index], fill="white")
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=88)
    return out.getvalue()


def turned(image_bytes: bytes, turn: int) -> Tuple[bytes, str]:
    """The photograph turned `turn` degrees clockwise, as JPEG bytes and its type."""
    image = _open(image_bytes)
    # Clockwise `turn` is counter-clockwise 360 - turn, which is PIL's direction.
    counter = (360 - int(turn)) % 360
    if counter:
        image = image.transpose(_TRANSPOSE[counter])
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue(), "image/jpeg"


def _letter(body: Dict[str, Any]) -> Optional[str]:
    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        value = str(json.loads(text).get("upright") or "").strip().upper()
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    return value if len(value) == 1 and value in LETTERS else None


class UprightClient(GeminiHTTPClient):
    """One `generateContent` per photograph: the grid in, a letter out."""

    def __init__(self):
        from app.config import get_settings

        super().__init__(get_settings().gemini_upright_model)

    async def find(self, image_bytes: bytes) -> Upright:
        """How far to turn this photograph clockwise to stand it upright. Never raises."""
        try:
            sheet = grid(_open(image_bytes))
        except Exception as exc:  # noqa: BLE001 -- an unreadable file is read as filed
            return Upright(error=f"could not draw the grid: {exc}")
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": "image/jpeg",
                                "data": base64.b64encode(sheet).decode("ascii")}},
                {"text": PROMPT},
            ]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                # Without a schema Claude answers in prose; with one it answers the
                # letter. Gemini takes it harmlessly.
                "responseSchema": {
                    "type": "OBJECT",
                    "properties": {
                        "upright": {"type": "STRING", "enum": ["A", "B", "C", "D"]},
                    },
                    "required": ["upright"],
                },
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        try:
            body = await self.post("generateContent", payload)
        except Exception as exc:  # noqa: BLE001 -- never fatal to an ingest
            return Upright(error=str(exc))
        usage = costing.from_usage_metadata(body.get("usageMetadata"))
        letter = _letter(body)
        if letter is None:
            return Upright(usage=usage, error="the answer was not one of A, B, C, D")
        # Cell `letter` is the filed photograph turned TURNS[i] counter-clockwise,
        # which is 360 - TURNS[i] clockwise.
        return Upright(turn=(360 - TURNS[LETTERS.index(letter)]) % 360, usage=usage)


_client: Optional[UprightClient] = None


def get_upright_client() -> UprightClient:
    global _client
    if _client is None:
        _client = UprightClient()
    return _client

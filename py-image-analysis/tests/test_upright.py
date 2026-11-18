"""The upright check: the grid, the letter, the turn, and that it never breaks an ingest."""
import asyncio
import io
import json

from PIL import Image

from app.core import upright
from app.core.upright import LETTERS, TURNS, UprightClient, grid, turned


def _arrow() -> Image.Image:
    """A photograph with an unmistakable top: red band above, blue band below."""
    image = Image.new("RGB", (60, 120), "white")
    for y in range(40):
        for x in range(60):
            image.putpixel((x, y), (255, 0, 0))
            image.putpixel((x, 119 - y), (0, 0, 255))
    return image


def _jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def _top_is_red(image: Image.Image) -> bool:
    red, _, blue = image.convert("RGB").getpixel((image.width // 2, 5))
    return red > 200 and blue < 80


def test_turned_stands_each_quarter_turn_upright():
    upright_bytes = _jpeg(_arrow())
    for turn in (90, 180, 270):
        # The filed photograph is the upright one turned `turn` counter-clockwise,
        # so standing it up takes `turn` degrees back clockwise... expressed as the
        # clockwise turn the module is asked for.
        filed = _jpeg(Image.open(io.BytesIO(upright_bytes)).rotate(turn, expand=True))
        clockwise = turn
        fixed, mime = turned(filed, clockwise)
        assert mime == "image/jpeg"
        assert _top_is_red(Image.open(io.BytesIO(fixed))), turn


def test_grid_is_one_image_tile():
    sheet = Image.open(io.BytesIO(grid(_arrow())))
    assert sheet.size == (768, 768)


class _Fake(UprightClient):
    """The real client with the transport replaced."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    async def post(self, method, payload):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps(self.answer)}]}}],
            "usageMetadata": {"promptTokenCount": 352, "candidatesTokenCount": 7},
        }


def test_each_letter_maps_to_the_clockwise_turn_that_stands_it_upright():
    filed = _jpeg(_arrow().rotate(90, expand=True))  # turned 90 counter-clockwise
    for index, letter in enumerate(LETTERS):
        found = asyncio.run(_Fake({"upright": letter}).find(filed))
        assert found.turn == (360 - TURNS[index]) % 360
        assert found.usage.vision_input_tokens == 352
    # Cell B shows the filed photograph turned a further 90 counter-clockwise --
    # upright only if it was filed turned clockwise. Cell D (270 ccw = 90 cw) is
    # the one that stands a counter-clockwise photograph up, and it maps to 90.
    assert asyncio.run(_Fake({"upright": "D"}).find(filed)).turn == 90


def test_a_bad_answer_is_no_turn_and_still_billed():
    found = asyncio.run(_Fake({"upright": "E"}).find(_jpeg(_arrow())))
    assert found.turn is None
    assert found.usage.vision_input_tokens == 352


def test_a_failed_call_is_no_turn_and_does_not_raise():
    found = asyncio.run(_Fake(RuntimeError("down")).find(_jpeg(_arrow())))
    assert found.turn is None
    assert "down" in found.error


def test_payload_has_upright_schema():
    """Claude answers the letter only when a schema asks for it; Gemini ignores it harmlessly."""
    sent = []

    class _Capture(_Fake):
        async def post(self, method, payload):
            sent.append(payload)
            return await super().post(method, payload)

    asyncio.run(_Capture({"upright": "A"}).find(_jpeg(_arrow())))
    assert len(sent) == 1
    config = sent[0]["generationConfig"]
    assert config["responseSchema"] == {
        "type": "OBJECT",
        "properties": {"upright": {"type": "STRING", "enum": ["A", "B", "C", "D"]}},
        "required": ["upright"],
    }
    # The Gemini settings stay; the Claude adapter drops them.
    assert config["temperature"] == 0
    assert config["responseMimeType"] == "application/json"
    assert config["thinkingConfig"] == {"thinkingBudget": 0}


def test_an_unreadable_file_is_no_turn_and_no_call():
    fake = _Fake({"upright": "A"})
    found = asyncio.run(fake.find(b"not an image"))
    assert found.turn is None
    assert fake.calls == 0


def test_the_prompt_is_the_measured_one():
    # 94/96 was measured with this wording. A change here is a change to that
    # number, and should come with a new measurement rather than slip in.
    assert upright.PROMPT.startswith("This image is a 2x2 grid of the SAME photograph")


# --- in the ingest --------------------------------------------------------------


import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.upright import Upright  # noqa: E402
from app.services.embedding_service import content_id  # noqa: E402


class _Answer:
    def __init__(self, turn):
        self.turn = turn

    async def find(self, image_bytes):
        from app.core.costing import Usage

        return Upright(turn=self.turn, usage=Usage(vision_input_tokens=352, estimated=False))


@pytest.mark.asyncio
async def test_ingest_embeds_the_upright_copy_under_the_filed_identity(
    service, fake_gemini, fake_vision, monkeypatch
):
    monkeypatch.setattr(get_settings(), "upright_enabled", True)
    monkeypatch.setattr(upright, "get_upright_client", lambda: _Answer(90))
    filed = _jpeg(_arrow().rotate(90, expand=True))

    result = await service.ingest_image(image_bytes=filed, mime_type="image/jpeg")

    assert result.status == "success"
    # Identity is the photograph as filed, never the turned copy.
    assert result.image_id == content_id(filed)
    # What the embedding and the questionnaire saw was stood upright.
    embedded, mime, _ = fake_gemini.image_calls[-1]
    assert mime == "image/jpeg"
    assert embedded != filed
    assert _top_is_red(Image.open(io.BytesIO(embedded)))
    assert fake_vision.calls[-1][0] == embedded
    # The turn is on the vector, and the check's spend is on the bill.
    assert service.store.get(result.image_id)["upright_turn"] == 90
    assert result.usage.vision_input_tokens >= 352


@pytest.mark.asyncio
async def test_an_upright_photograph_is_sent_as_filed(service, fake_gemini, monkeypatch):
    monkeypatch.setattr(get_settings(), "upright_enabled", True)
    monkeypatch.setattr(upright, "get_upright_client", lambda: _Answer(0))
    filed = _jpeg(_arrow())

    await service.ingest_image(image_bytes=filed, mime_type="image/jpeg")

    assert fake_gemini.image_calls[-1][0] == filed

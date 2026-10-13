"""The tamper check: what is asked, how an answer is read, what raises a flag,
and that it never breaks an ingest."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.core import tamper_check
from app.core.tamper_check import (
    CHECK_KEYS,
    CHECKS,
    LEVELS,
    PROMPT,
    RESPONSE_SCHEMA,
    SHAPE_FLAG,
    TamperClient,
    TamperFinding,
    coerce,
    shape_of,
    tool_shape,
)


def _settings(**changes):
    values = {
        "tamper_flag_level": "clear",
        "tamper_flag_recaptured": True,
        "tamper_flag_screenshot": True,
        "tamper_flag_stamp_edited": True,
        "tamper_flag_ai_made": True,
        "tamper_flag_ai_shape": True,
        "price_tamper_input_per_m": 0.30,
        "price_tamper_output_per_m": 2.50,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def _finding(**levels):
    return TamperFinding(levels={**{key: "no" for key in CHECK_KEYS}, **levels},
                         evidence="a phone bezel runs down the left edge")


# --- what is asked -----------------------------------------------------------


def test_the_prompt_and_the_schema_name_the_same_checks():
    for key in CHECK_KEYS:
        assert key in PROMPT, key
        assert RESPONSE_SCHEMA["properties"][key]["enum"] == list(LEVELS), key
    assert "evidence" in RESPONSE_SCHEMA["properties"]
    assert RESPONSE_SCHEMA["required"] == [*CHECK_KEYS, "evidence"]
    # The checks are answered before the sentence, so an answer cut off inside
    # the sentence still carries every decision.
    assert RESPONSE_SCHEMA["propertyOrdering"] == [*CHECK_KEYS, "evidence"]


def test_every_check_has_a_switch_and_a_label():
    for check in CHECKS:
        assert check["setting"] == f"tamper_flag_{check['key']}"
        assert check["label"]


# --- reading an answer -------------------------------------------------------


def test_coerce_keeps_known_levels_and_reads_anything_else_as_no():
    levels, evidence = coerce({
        "recaptured": "CLEAR", "screenshot": "maybe", "stamp_edited": None,
        "evidence": "  moire bands   across the wall  ",
    })
    assert levels == {"recaptured": "clear", "screenshot": "no",
                      "stamp_edited": "no", "ai_made": "no"}
    assert evidence == "moire bands across the wall"


def test_coerce_bounds_the_sentence():
    _, evidence = coerce({"evidence": "x" * 2000})
    assert len(evidence) == tamper_check.EVIDENCE_LIMIT


# --- what raises a flag ------------------------------------------------------


def test_only_a_clear_answer_flags_by_default():
    settings = _settings()
    assert _finding().flags(settings) == []
    assert _finding(recaptured="possible").flags(settings) == []
    assert _finding(recaptured="clear").flags(settings) == ["recaptured"]
    assert _finding(recaptured="clear").flagged(settings)


def test_the_bar_can_be_lowered_to_possible():
    settings = _settings(tamper_flag_level="possible")
    assert _finding(ai_made="possible", screenshot="clear").flags(settings) == [
        "screenshot", "ai_made",
    ]


def test_a_switched_off_check_is_recorded_but_never_flags():
    settings = _settings(tamper_flag_stamp_edited=False)
    found = _finding(stamp_edited="clear")
    assert found.levels["stamp_edited"] == "clear"
    assert found.flags(settings) == []
    assert not found.flagged(settings)


def test_a_check_that_could_not_be_made_flags_nothing():
    found = TamperFinding(error="Gemini API returned 503")
    assert not found.answered
    assert found.flags(_settings()) == []


def test_the_summary_names_the_check_and_carries_the_evidence():
    text = _finding(recaptured="clear").summary(_settings())
    assert text.startswith("Photo of a screen or print")
    assert "a phone bezel runs down the left edge" in text
    assert _finding().summary(_settings()) == ""


def test_cost_is_priced_at_the_tamper_rates():
    found = TamperFinding(prompt_tokens=1000, output_tokens=100, thought_tokens=100)
    # 1000 in at 0.30 a million, 200 out (thoughts bill as output) at 2.50.
    assert abs(found.cost_usd(_settings()) - (0.0003 + 0.0005)) < 1e-12


# --- the free half: the shape of the picture ---------------------------------


def test_a_size_an_image_tool_writes_is_named_whichever_way_round_and_however_shrunk():
    assert "864x1184" in tool_shape(864, 1184)
    assert "864x1184" in tool_shape(1184, 864)
    # As the app sends it: shrunk to about 700 px, the shape unchanged.
    assert "864x1184" in tool_shape(514, 704)
    assert "832x1248" in tool_shape(1024, 1536)
    assert tool_shape(768, 1344) and tool_shape(896, 1152) and tool_shape(832, 1216)


@pytest.mark.parametrize("size", [
    (510, 383), (432, 576), (816, 612), (500, 375),   # 4:3, the ordinary photograph
    (512, 288), (510, 287),                           # 16:9
    (432, 960), (984, 432),                           # the tall full-screen modes
])
def test_a_shape_a_phone_camera_writes_is_never_named(size):
    assert tool_shape(*size) == ""


def test_the_two_shapes_both_kinds_write_are_left_out():
    # Square is a camera mode and was 2.6% of 469 real photographs; 21:9 sits
    # 0.35% from a 20.5:9 phone, which is inside the rounding at this size.
    assert tool_shape(1024, 1024) == ""
    assert tool_shape(1536, 672) == ""


def test_a_picture_too_small_for_its_shape_to_be_read_is_not_named():
    assert tool_shape(86, 118) == ""
    assert tool_shape(0, 0) == ""


def test_shape_of_reads_the_size_off_the_bytes_and_never_raises():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (514, 704), "grey").save(out, "JPEG")
    assert "864x1184" in shape_of(out.getvalue())
    assert shape_of(b"not an image") == ""


def test_the_shape_raises_its_own_flag_whatever_the_model_said():
    settings = _settings()
    unasked = TamperFinding(asked=False, shape="864x1184 (Gemini)")
    assert unasked.flags(settings) == [SHAPE_FLAG]
    assert "864x1184" in unasked.summary(settings)
    # A model call that failed does not take the free finding down with it.
    failed = TamperFinding(error="Gemini API returned 503", shape="864x1184 (Gemini)")
    assert failed.flags(settings) == [SHAPE_FLAG]
    assert _finding(ai_made="clear").flags(settings) == ["ai_made"]
    both = TamperFinding(levels={**{key: "no" for key in CHECK_KEYS}, "ai_made": "clear"},
                         shape="864x1184 (Gemini)")
    assert both.flags(settings) == ["ai_made", SHAPE_FLAG]
    assert TamperFinding(asked=False, shape="864x1184 (Gemini)").flags(
        _settings(tamper_flag_ai_shape=False)) == []


def test_out_of_the_box_only_the_two_ai_findings_raise_a_review():
    """The screen and screenshot answers are the compare stage's to act on."""
    from app.config import Settings

    shipped = Settings(gemini_api_key="k")
    assert _finding(recaptured="clear", screenshot="clear", stamp_edited="clear").flags(shipped) == []
    assert _finding(ai_made="clear").flags(shipped) == ["ai_made"]
    assert TamperFinding(asked=False, shape="864x1184 (Gemini)").flags(shipped) == [SHAPE_FLAG]
    assert shipped.tamper_ask_model is False


# --- the call ----------------------------------------------------------------


class _Fake(TamperClient):
    """The real client with the transport replaced."""

    def __init__(self, answer, model="gemini-2.5-flash", thinking="0"):
        self.answer = answer
        self.model = model
        self.thinking = tamper_check._thinking(thinking)
        self.media_resolution = "MEDIA_RESOLUTION_HIGH"
        self.max_output_tokens = 300
        self.payloads = []

    async def post(self, method, payload):
        self.payloads.append((method, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        if isinstance(self.answer, dict) and "candidates" in self.answer:
            return self.answer
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps(self.answer)}]}}],
            "usageMetadata": {"promptTokenCount": 1400, "candidatesTokenCount": 40,
                              "thoughtsTokenCount": 0},
        }


def test_the_answer_and_the_bill_come_back_together():
    client = _Fake({"recaptured": "clear", "screenshot": "no", "stamp_edited": "no",
                    "ai_made": "possible", "evidence": "glare lies over the building"})
    found = asyncio.run(client.check(b"\xff\xd8bytes", "image/jpeg"))
    assert found.answered
    assert found.levels["recaptured"] == "clear" and found.levels["ai_made"] == "possible"
    assert found.evidence == "glare lies over the building"
    assert found.model == "gemini-2.5-flash"
    assert found.prompt_version == tamper_check.PROMPT_VERSION
    assert (found.prompt_tokens, found.output_tokens) == (1400, 40)


def test_the_call_asks_once_with_the_schema_at_high_detail_and_no_thinking():
    client = _Fake({key: "no" for key in CHECK_KEYS} | {"evidence": ""})
    asyncio.run(client.check(b"\xff\xd8bytes", "image/png"))
    assert len(client.payloads) == 1
    method, payload = client.payloads[0]
    assert method == "generateContent"
    parts = payload["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert parts[1]["text"] == PROMPT
    config = payload["generationConfig"]
    assert config["responseSchema"] == RESPONSE_SCHEMA
    assert config["temperature"] == 0
    assert config["mediaResolution"] == "MEDIA_RESOLUTION_HIGH"
    assert config["thinkingConfig"] == {"thinkingBudget": 0}


def test_a_failed_call_is_an_unanswered_finding_and_not_an_exception():
    found = asyncio.run(_Fake(RuntimeError("503 from upstream")).check(b"x", "image/jpeg"))
    assert not found.answered
    assert "503" in found.error
    assert found.levels == {key: "no" for key in CHECK_KEYS}


def test_an_unreadable_answer_is_unanswered_but_still_billed():
    body = {
        "candidates": [{"content": {"parts": [{"text": "not json"}]}}],
        "usageMetadata": {"promptTokenCount": 1400, "candidatesTokenCount": 3},
    }
    found = asyncio.run(_Fake(body).check(b"x", "image/jpeg"))
    assert not found.answered
    assert found.prompt_tokens == 1400

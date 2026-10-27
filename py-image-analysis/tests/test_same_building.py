"""The building check: the new photo beside the account's earlier ones, Gemini's word back.

Nothing here reaches Gemini or fetches a photo: the client's transport and
`fetch_image` are replaced. `ask` is imported at collection, before conftest
swaps the module's own name for a stand-in that never asks.
"""
import io
import json

from app.config import get_settings
from app.core import same_building, tamper_check
from app.core.candidates import Candidate, CandidateSet
from app.core.judgement import build_brief
from app.core.same_building import ANSWERS, RESPONSE_SCHEMA, SameBuilding, SameBuildingClient
from app.core.same_building import ask as real_ask


def _jpeg(colour=(120, 90, 60), size=(1600, 1200)) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


class _Fake(SameBuildingClient):
    """The real client with the transport replaced."""

    def __init__(self, answer, thinking="0"):
        self.answer = answer
        self.model = "gemini-2.5-flash"
        self.thinking = tamper_check._thinking(thinking)
        self.max_px = 768
        self.max_output_tokens = 200
        self.payloads = []

    async def post(self, method, payload):
        self.payloads.append((method, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        if isinstance(self.answer, dict) and "candidates" in self.answer:
            return self.answer
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps(self.answer)}]}}],
            "usageMetadata": {"promptTokenCount": 1100, "candidatesTokenCount": 30,
                              "thoughtsTokenCount": 0},
        }


# --- the call ----------------------------------------------------------------


async def test_the_new_photo_goes_first_then_the_earlier_ones_then_the_question():
    client = _Fake({"same_building": "same", "reason": "Same house."})
    await client.check(_jpeg(), [_jpeg((10, 10, 10)), _jpeg((200, 200, 200))])

    method, payload = client.payloads[0]
    parts = payload["contents"][0]["parts"]
    assert method == "generateContent"
    assert [("inlineData" in part) for part in parts] == [True, True, True, False]
    assert "FIRST image is a new visit photo" in parts[-1]["text"]
    config = payload["generationConfig"]
    assert config["temperature"] == 0
    assert config["responseSchema"] == RESPONSE_SCHEMA
    assert config["thinkingConfig"] == {"thinkingBudget": 0}


async def test_each_picture_is_shrunk_before_it_is_sent():
    from PIL import Image

    client = _Fake({"same_building": "same", "reason": "x"})
    await client.check(_jpeg(size=(4000, 3000)), [_jpeg(size=(3000, 4000))])

    for part in client.payloads[0][1]["contents"][0]["parts"][:2]:
        import base64

        picture = Image.open(io.BytesIO(base64.b64decode(part["inlineData"]["data"])))
        assert max(picture.size) == 768


async def test_people_are_said_not_to_matter():
    """Faces are why the similarity failed; the question must not lean on them."""
    assert "Faces and who is standing there do not matter" in same_building.PROMPT
    assert "matches any one of them" in same_building.PROMPT


async def test_a_thinking_budget_is_room_on_top_of_the_answer():
    """Thought tokens count against the cap: without the room every answer was cut off."""
    client = _Fake({"shows_building": True, "same_building": "same", "reason": "x"}, thinking="1024")
    await client.check(_jpeg(), [_jpeg()])
    assert client.payloads[0][1]["generationConfig"]["maxOutputTokens"] == 200 + 1024

    client = _Fake({"shows_building": True, "same_building": "same", "reason": "x"}, thinking="0")
    await client.check(_jpeg(), [_jpeg()])
    assert client.payloads[0][1]["generationConfig"]["maxOutputTokens"] == 200


def test_thinking_ships_on():
    assert get_settings().same_building_thinking == "1024"


async def test_a_photo_without_the_building_is_never_different():
    found = await _Fake({"shows_building": False, "same_building": "different",
                         "reason": "A selfie of two men."}).check(_jpeg(), [_jpeg()])
    assert found.answer == "unsure" and found.reason == "A selfie of two men."


async def test_a_cut_off_answer_says_so():
    cut = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{\"sh"}]}}]}
    found = await _Fake(cut).check(_jpeg(), [_jpeg()])
    assert found.answer == "unsure" and "MAX_TOKENS" in found.error


async def test_the_answer_and_its_bill_are_read():
    found = await _Fake({"same_building": "different", "reason": "A shop, not the house."}).check(
        _jpeg(), [_jpeg()])

    assert found.answer == "different"
    assert found.reason == "A shop, not the house."
    assert found.photos == 1
    assert (found.prompt_tokens, found.output_tokens) == (1100, 30)
    settings = get_settings()
    assert found.cost_usd(settings) == (1100 * settings.price_vision_input_per_m
                                        + 30 * settings.price_vision_output_per_m) / 1e6


async def test_an_unreadable_answer_is_unsure_and_says_why():
    found = await _Fake({"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}).check(
        _jpeg(), [_jpeg()])
    assert found.answer == "unsure" and "could not be read" in found.error

    found = await _Fake({"same_building": "maybe", "reason": ""}).check(_jpeg(), [_jpeg()])
    assert found.answer == "unsure" and "outside the three" in found.error


async def test_a_failed_call_never_raises():
    found = await _Fake(RuntimeError("503")).check(_jpeg(), [_jpeg()])
    assert found.answer == "unsure" and "503" in found.error


def test_the_three_answers_are_the_facts_choices_bar_not_asked():
    from app.core.verdict_rules import FACTS

    assert list(ANSWERS) + ["not_asked"] == FACTS["gemini_same_building"]["choices"]


# --- which photos it is shown -----------------------------------------------


def _side(index, image_id, **fields):
    return Candidate(index=index, source_url=f"https://example.invalid/{image_id}.jpg",
                     image_id=image_id, **fields)


def _brief(*candidates):
    upload = _side(0, "upload", dealer_id="40219", visit_date="2026-10-10")
    return build_brief(CandidateSet(upload=upload, candidates=list(candidates)), get_settings())


async def test_it_is_shown_the_accounts_most_recent_photos_only(monkeypatch):
    fetched = []

    async def fetch(url):
        fetched.append(url)
        return _jpeg(), "image/jpeg"

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    monkeypatch.setattr(get_settings(), "same_building_photos", 2, raising=False)
    brief = _brief(
        _side(1, "old", same_dealer=True, visit_date="2026-01-02"),
        _side(2, "newest", same_dealer=True, visit_date="2026-09-30"),
        _side(3, "other_account", same_dealer=False, visit_date="2026-10-01"),
        _side(4, "same_file", same_dealer=True, same_image=True, visit_date="2026-10-09"),
        _side(5, "middle", same_dealer=True, visit_date="2026-05-05"),
    )
    client = _Fake({"same_building": "same", "reason": "x"})
    found = await real_ask(brief, get_settings(), client)

    assert [url.rsplit("/", 1)[-1] for url in fetched] == ["upload.jpg", "newest.jpg", "middle.jpg"]
    assert found.compared == [2, 5]
    assert found.answer == "same"


async def test_an_old_visit_is_shown_only_photos_from_on_or_before_it(monkeypatch):
    """A backfill checks an April visit: the account's October photos are later,
    not earlier, and must not be put in front of a question that calls them earlier."""
    fetched = []

    async def fetch(url):
        fetched.append(url)
        return _jpeg(), "image/jpeg"

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    upload = _side(0, "upload", dealer_id="40219", visit_date="2026-04-06")
    brief = build_brief(CandidateSet(upload=upload, candidates=[
        _side(1, "october", same_dealer=True, visit_date="2026-10-03"),
        _side(2, "september", same_dealer=True, visit_date="2026-09-29"),
        _side(3, "same_day", same_dealer=True, visit_date="2026-04-06"),
        _side(4, "march", same_dealer=True, visit_date="2026-03-20"),
        _side(5, "undated", same_dealer=True),
    ]), get_settings())
    found = await real_ask(brief, get_settings(), _Fake({"same_building": "same", "reason": "x"}))

    assert [url.rsplit("/", 1)[-1] for url in fetched] == ["upload.jpg", "same_day.jpg", "march.jpg"]
    assert found.compared == [3, 4]


async def test_an_old_visit_with_only_later_photos_is_not_asked(monkeypatch):
    async def fetch(url):
        raise AssertionError("nothing should be fetched")

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    upload = _side(0, "upload", dealer_id="40219", visit_date="2026-04-06")
    brief = build_brief(CandidateSet(upload=upload, candidates=[
        _side(1, "october", same_dealer=True, visit_date="2026-10-03"),
    ]), get_settings())
    assert await real_ask(brief, get_settings(), _Fake({"same_building": "different"})) == SameBuilding()


async def test_with_no_earlier_photo_of_its_own_it_is_not_asked(monkeypatch):
    async def fetch(url):
        raise AssertionError("nothing should be fetched")

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    client = _Fake({"same_building": "different", "reason": "x"})
    found = await real_ask(_brief(_side(1, "other", same_dealer=False)), get_settings(), client)

    assert found == SameBuilding()
    assert client.payloads == []


async def test_a_photo_that_cannot_be_fetched_is_unsure_not_different(monkeypatch):
    async def fetch(url):
        raise OSError("404")

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    client = _Fake({"same_building": "different", "reason": "x"})
    found = await real_ask(_brief(_side(1, "own", same_dealer=True, visit_date="2026-09-01")),
                           get_settings(), client)

    assert found.answer == "unsure" and "could not be fetched" in found.error
    assert client.payloads == []


async def test_an_earlier_photo_that_cannot_be_fetched_is_left_out(monkeypatch):
    async def fetch(url):
        if "gone" in url:
            raise OSError("404")
        return _jpeg(), "image/jpeg"

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    client = _Fake({"same_building": "same", "reason": "x"})
    found = await real_ask(
        _brief(_side(1, "gone", same_dealer=True, visit_date="2026-10-01"),
               _side(2, "kept", same_dealer=True, visit_date="2026-09-01")),
        get_settings(), client)

    assert found.compared == [2] and found.photos == 1

"""The intake check: what it refuses, what it lets through, and what it spends.

The rules are the contract. Every one of them is a photograph somebody has to
take again, so each is pinned here separately rather than through one composite
answer -- a test that only checks "a bad picture is refused" cannot tell you
*which* rule broke when the wording of another one changes.
"""
import pytest

from app.config import get_settings
from app.core.gemini_client import GeminiAPIError
from app.core.intake_client import IntakeAnswer
from app.core.intake_gate import check_intake
from app.core.intake_model import (
    ACCEPT,
    REUPLOAD,
    coerce,
    reasons_for,
    rule_catalogue,
    validate,
    verdict_for,
)

from tests.conftest import make_image


def detailed_image(width: int = 400, height: int = 400) -> bytes:
    """Bytes the free junk filter will pass through to the model.

    `make_image` paints a flat colour, which has a Laplacian variance of zero and
    is exactly what layer 0 exists to refuse -- so it cannot be used to test
    anything that happens *after* layer 0. This puts noise in the frame instead:
    the filter has no opinion about what the detail is, only that there is some.
    """
    import io

    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(7)
    pixels = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(pixels, "RGB").save(buf, format="PNG")
    return buf.getvalue()


# A photograph that passes every rule: legible, construction, no selfie, whole
# building, the work readable in the frame. Each test below changes exactly one
# field of it, so the field under test is the only thing that can have caused
# the verdict.
#
# `work_framing` has to be set here rather than left out. `coerce` fills a
# missing enum with the LAST member, which for this one is `one_detail_only` --
# the refusing end, deliberately, because that is the safe reading of an answer
# nobody could parse. Omitted, every test below would be measuring that fallback.
GOOD = {
    "legibility": "clear",
    "frame_has_content": True,
    "shows_construction": True,
    "selfie_framing": "not_a_selfie",
    "building_framing": "whole_building",
    "work_framing": "site_view",
    "confidence": 0.9,
    "intake_note": None,
}


def answer(**overrides):
    return {**GOOD, **overrides}


class FakeIntakeClient:
    """Returns a prepared answer, and counts how often it was asked."""

    def __init__(self, fields=None, error=None):
        self.fields = fields if fields is not None else dict(GOOD)
        self.error = error
        self.calls = 0

    async def check_image(self, image_bytes, mime_type="image/jpeg"):
        self.calls += 1
        if self.error:
            raise self.error
        return IntakeAnswer.from_answer(
            self.fields,
            model="fake-intake",
            usage={"promptTokenCount": 1360, "candidatesTokenCount": 80,
                   "thoughtsTokenCount": 0, "totalTokenCount": 1440},
        )


@pytest.fixture
def fake_intake(monkeypatch):
    """Install a fake intake client and hand it back for assertions."""
    holder = {}

    def install(fields=None, error=None):
        client = FakeIntakeClient(fields=fields, error=error)
        monkeypatch.setattr("app.core.intake_gate.get_intake_client", lambda: client)
        holder["client"] = client
        return client

    install()
    yield install


# --- the rules ----------------------------------------------------------------


def test_a_clear_whole_building_is_accepted():
    assert verdict_for(GOOD) == ACCEPT
    assert reasons_for(GOOD) == []


def test_workers_in_the_frame_are_not_a_selfie():
    """The distinction the enum exists for.

    A site photograph with people working in it is the ordinary case, and a
    boolean `is_selfie` had no way to say so without leaning on whether a face
    was visible.
    """
    assert verdict_for(answer(selfie_framing="people_in_frame")) == ACCEPT


def test_a_selfie_is_sent_back():
    reasons = reasons_for(answer(selfie_framing="selfie"))
    assert [r["rule"] for r in reasons] == ["selfie"]


def test_a_photograph_that_is_not_construction_is_sent_back():
    reasons = reasons_for(answer(shows_construction=False))
    assert [r["rule"] for r in reasons] == ["not_construction"]


@pytest.mark.parametrize("framing", ["top_cut_off", "base_cut_off",
                                     "top_and_base_cut_off"])
def test_a_building_cut_by_the_frame_is_sent_back_only_when_that_is_asked_for(framing):
    """The rule names the three values it refuses, and it is OFF by default.

    It used to test `!= "whole_building"`, which refused five of the six answers
    -- so a photograph of a site with nothing standing on it yet had no answer
    that let it through, and an ordinary close-in field shot had none either.
    """
    on = get_settings().model_copy(update={"intake_require_whole_building": True})
    fired = reasons_for(answer(building_framing=framing), on)
    assert [r["rule"] for r in fired] == ["building_incomplete"]
    assert verdict_for(answer(building_framing=framing)) == ACCEPT


# --- the two defects the framing rule had -------------------------------------
#
# Measured on 908 logged checks: 551 refusals carried `building_incomplete`, and
# every one of them was a legible photograph of construction, not a selfie,
# tripping no other rule. These tests are those photographs.


def test_a_foundation_stage_site_with_no_building_yet_is_accepted():
    """The reported case, and the one the old rule could not express.

    At excavation and plinth level there is no structure standing, so "complete
    from where it meets the ground to its highest point" has no answer -- and a
    site at that stage is exactly the evidence this pipeline exists to read.
    The photograph that prompted this: footing pits dug in a row, rebar cages
    standing in them, spoil heaps, a mixer on site, the whole footprint in frame.
    """
    assert verdict_for(answer(building_framing="groundworks_no_building_yet",
                              work_framing="site_view")) == ACCEPT


@pytest.mark.parametrize("framing", ["top_cut_off", "base_cut_off",
                                     "top_and_base_cut_off"])
def test_an_ordinary_close_in_field_photograph_is_accepted(framing):
    """493 of the 551 were this: the building running past the edge of the frame.

    A field officer photographing a site usually has nowhere to stand back to.
    The frame cutting the building is not evidence of a bad photograph, and the
    work is still readable in it.
    """
    assert verdict_for(answer(building_framing=framing,
                              work_framing="part_of_the_work")) == ACCEPT


def test_a_close_up_of_one_detail_is_still_sent_back():
    """The gate did not simply open. One wall face with nothing around it to say
    what is being built is still not evidence of a site's progress."""
    reasons = reasons_for(answer(building_framing="close_up_detail",
                                 work_framing="one_detail_only"))
    assert [r["rule"] for r in reasons] == ["close_up_only"]


def test_a_close_up_is_told_to_step_back_before_it_is_told_about_the_framing():
    """When both fire, `primary_reason` is the first rule in the table -- and the
    useful instruction is the one that fixes both."""
    on = get_settings().model_copy(update={"intake_require_whole_building": True})
    reasons = reasons_for(answer(building_framing="top_and_base_cut_off",
                                 work_framing="one_detail_only"), on)
    assert [r["rule"] for r in reasons] == ["close_up_only", "building_incomplete"]


def test_the_close_up_rule_can_be_switched_off():
    off = get_settings().model_copy(update={"intake_require_work_in_frame": False})
    assert verdict_for(answer(work_framing="one_detail_only"), off) == ACCEPT


def test_a_photograph_with_no_building_at_all_is_still_caught():
    """`no_building` lost its own rule when the framing test stopped being
    `!= whole_building`. This names what catches it instead, so that it is a
    decision on the record rather than a gap nobody noticed."""
    detail = reasons_for(answer(building_framing="no_building",
                                work_framing="one_detail_only"))
    assert [r["rule"] for r in detail] == ["close_up_only"]

    not_a_site = reasons_for(answer(building_framing="no_building",
                                    shows_construction=False,
                                    work_framing="site_view"))
    assert [r["rule"] for r in not_a_site] == ["not_construction"]


def test_an_unparseable_framing_still_falls_back_to_a_refusing_value():
    """`image_fields._as_enum` returns `allowed[-1]` for a value it cannot parse.

    So the LAST member of each framing enum decides what a garbled answer means,
    and both of them must be values that refuse. Put a passing value last and
    every unreadable answer from the model becomes an accept, silently.
    """
    from app.core.intake_model import BUILDING_FRAMINGS, WORK_FRAMINGS

    assert BUILDING_FRAMINGS[-1] == "no_building"
    assert WORK_FRAMINGS[-1] == "one_detail_only"
    garbled = coerce(answer(building_framing="sort_of_whole"))
    assert garbled["building_framing"] == "no_building"
    assert coerce(answer(work_framing="mostly"))["work_framing"] == "one_detail_only"


def test_the_prompt_and_the_schema_both_carry_the_new_question():
    from app.core.intake_model import RESPONSE_SCHEMA, build_prompt

    prompt = build_prompt()
    assert "work_framing" in prompt
    assert "groundworks_no_building_yet" in prompt
    assert "work_framing" in RESPONSE_SCHEMA["required"]
    framings = RESPONSE_SCHEMA["properties"]["building_framing"]["enum"]
    assert "groundworks_no_building_yet" in framings
    assert RESPONSE_SCHEMA["properties"]["work_framing"]["enum"] == [
        "site_view", "part_of_the_work", "one_detail_only",
    ]


def test_a_blurred_photograph_is_sent_back():
    reasons = reasons_for(answer(legibility="blurred"))
    assert [r["rule"] for r in reasons] == ["blurred"]


def test_a_soft_photograph_is_still_usable():
    """`soft` is slightly out of focus and still worth reading. Only `blurred` refuses."""
    assert verdict_for(answer(legibility="soft")) == ACCEPT


def test_an_empty_frame_is_sent_back():
    assert [r["rule"] for r in reasons_for(answer(frame_has_content=False))] == ["unreadable"]


def test_a_terminal_rule_is_reported_alone():
    """An unreadable photograph is not also 'not construction' and 'cut off'.

    Those would be restatements of the fact that nobody could see it, and the
    person retaking the picture should be told the one thing that is wrong.
    """
    reasons = reasons_for(answer(
        legibility="unreadable", shows_construction=False,
        selfie_framing="selfie", building_framing="no_building",
        work_framing="one_detail_only",
    ))
    assert [r["rule"] for r in reasons] == ["unreadable"]


def test_several_non_terminal_rules_are_all_reported():
    """A legible photograph can be wrong in more than one way, and reshooting it
    once should fix all of them, so all of them are named."""
    reasons = reasons_for(answer(shows_construction=False, selfie_framing="selfie"))
    assert [r["rule"] for r in reasons] == ["not_construction", "selfie"]


def test_every_reason_carries_a_message_for_the_person_reshooting():
    for reason in reasons_for(answer(selfie_framing="selfie", shows_construction=False)):
        assert reason["message"].strip()


# --- the rules that are policy ------------------------------------------------


def test_the_whole_building_rule_can_be_switched_off():
    """`top_and_base_cut_off` and not `close_up_detail`: the latter no longer
    trips this rule at all, so it would pass here for the wrong reason."""
    on = get_settings().model_copy(update={"intake_require_whole_building": True})
    assert verdict_for(answer(building_framing="top_and_base_cut_off"), on) == REUPLOAD
    off = get_settings().model_copy(update={"intake_require_whole_building": False})
    assert verdict_for(answer(building_framing="top_and_base_cut_off"), off) == ACCEPT


def test_the_selfie_rule_can_be_switched_off():
    settings = get_settings().model_copy(update={"intake_reject_selfies": False})
    assert verdict_for(answer(selfie_framing="selfie"), settings) == ACCEPT


def test_the_construction_rule_can_be_switched_off():
    settings = get_settings().model_copy(update={"intake_require_construction": False})
    assert verdict_for(answer(shows_construction=False), settings) == ACCEPT


def test_the_unreadable_rule_cannot_be_switched_off():
    """Two of the five are facts about the bytes, not policy about the subject."""
    catalogue = {row["rule"]: row for row in rule_catalogue()}
    assert catalogue["unreadable"]["setting"] is None
    assert catalogue["blurred"]["setting"] is None


def test_the_catalogue_reports_what_is_actually_enforced():
    settings = get_settings().model_copy(update={"intake_reject_selfies": False})
    catalogue = {row["rule"]: row for row in rule_catalogue(settings)}
    assert catalogue["selfie"]["enabled"] is False
    assert catalogue["not_construction"]["enabled"] is True


# --- coercion -----------------------------------------------------------------


def test_an_empty_frame_cannot_also_hold_a_whole_building():
    """A contradiction, and the safe reading of one is the one that refuses."""
    values = coerce(answer(frame_has_content=False, building_framing="whole_building"))
    assert values["building_framing"] == "no_building"


def test_an_off_enum_answer_is_recorded_not_thrown_away():
    problems = validate(answer(legibility="quite_good"))
    assert any("legibility" in problem for problem in problems)


# --- the two layers -----------------------------------------------------------


@pytest.mark.anyio
async def test_the_local_junk_filter_decides_before_anything_is_spent(fake_intake):
    """Layer 0 is free and runs first. A frame with no detail costs nothing."""
    client = fake_intake()
    black = make_image(colour=(0, 0, 0))
    result = await check_intake(black, "image/png")

    assert result.verdict == REUPLOAD
    assert result.stage == "local"
    assert result.primary_reason == "unreadable"
    assert client.calls == 0
    assert result.usage.total_tokens == 0


@pytest.mark.anyio
async def test_the_junk_filter_runs_even_where_ingestion_has_its_gate_off(fake_intake):
    """QUALITY_GATE_ENABLED belongs to the ingest path, not to this one.

    It is false in this repo's own `.env`, and if that reached here the filter
    would silently do nothing and every junk frame would be paid for.
    """
    client = fake_intake()
    settings = get_settings().model_copy(update={"quality_gate_enabled": False})
    result = await check_intake(make_image(colour=(0, 0, 0)), "image/png", settings)

    assert result.stage == "local"
    assert client.calls == 0


@pytest.mark.anyio
async def test_a_picture_the_local_filter_passes_reaches_the_model(fake_intake):
    client = fake_intake()
    result = await check_intake(detailed_image(), "image/png")

    assert client.calls == 1
    assert result.stage == "model"
    assert result.verdict == ACCEPT
    assert result.usage.vision_input_tokens == 1360


@pytest.mark.anyio
async def test_the_local_filter_can_be_switched_off_without_touching_ingestion(fake_intake):
    """INTAKE_LOCAL_GATE is separate from QUALITY_GATE_ENABLED: the two guard
    different spends."""
    client = fake_intake()
    settings = get_settings().model_copy(update={"intake_local_gate": False})
    result = await check_intake(make_image(colour=(0, 0, 0)), "image/png", settings)

    assert client.calls == 1
    assert result.stage == "model"


@pytest.mark.anyio
async def test_a_failed_check_is_not_a_refusal(fake_intake):
    """An outage must not read as a corpus of bad photography."""
    fake_intake(error=GeminiAPIError("Gemini API returned 503", status_code=503,
                                     usage={"promptTokenCount": 1360}))
    result = await check_intake(detailed_image(), "image/png")

    assert result.status == "error"
    assert result.verdict is None
    assert result.reupload_required is False
    # Billed even though the answer was unusable.
    assert result.usage.vision_input_tokens == 1360


@pytest.mark.anyio
async def test_the_check_can_be_switched_off_entirely(fake_intake):
    client = fake_intake()
    settings = get_settings().model_copy(update={"intake_enabled": False})
    result = await check_intake(detailed_image(), "image/png", settings)

    assert result.status == "disabled"
    assert result.verdict is None
    assert client.calls == 0


@pytest.mark.anyio
async def test_the_model_answer_is_reported_alongside_the_verdict(fake_intake):
    """The observations and the decision are separate things, and both are kept."""
    fake_intake(fields=answer(selfie_framing="selfie", intake_note="You are in the way."))
    result = await check_intake(detailed_image(), "image/png")

    assert result.verdict == REUPLOAD
    assert result.fields["selfie_framing"] == "selfie"
    assert result.note == "You are in the way."
    assert result.confidence == pytest.approx(0.9)


# --- the API ------------------------------------------------------------------


def test_the_route_returns_200_for_a_photograph_it_sends_back(client, fake_intake):
    """A refusal is a successful check, not a bad request."""
    fake_intake(fields=answer(selfie_framing="selfie"))
    response = client.post(
        "/api/v1/intake",
        files={"file": ("selfie.png", detailed_image(), "image/png")},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "reupload"
    assert body["reupload_required"] is True
    assert body["primary_reason"] == "selfie"
    assert body["reasons"][0]["rule"] == "selfie"
    assert body["image_id"].startswith("img-")


def test_the_route_accepts_a_good_photograph(client, fake_intake):
    fake_intake()
    response = client.post(
        "/api/v1/intake",
        files={"file": ("site.png", detailed_image(), "image/png")},
    )

    body = response.json()
    assert body["verdict"] == "accept"
    assert body["reupload_required"] is False
    assert body["reasons"] == []
    assert body["answer"]["building_framing"] == "whole_building"
    assert body["answer"]["work_framing"] == "site_view"


def test_the_route_refuses_something_that_is_not_an_image(client, fake_intake):
    fake_intake()
    response = client.post(
        "/api/v1/intake", files={"file": ("notes.txt", b"hello", "text/plain")}
    )
    assert response.status_code == 400


def test_the_rules_route_lists_every_refusal(client):
    response = client.get("/api/v1/intake/rules")
    assert response.status_code == 200
    body = response.json()
    assert [rule["rule"] for rule in body["rules"]] == [
        "unreadable", "blurred", "not_construction", "selfie",
        "close_up_only", "building_incomplete",
    ]
    assert body["enabled"] is True


# --- the intake log -----------------------------------------------------------
#
# Against a real PostgreSQL table, not a fake: what is worth testing is the round
# trip -- a boolean surviving as SMALLINT, a null staying null rather than
# becoming false, two checks of one photograph staying two rows.


@pytest.mark.anyio
async def test_a_refusal_is_written_to_the_log(intake_records, fake_intake):
    from app.core.intake_record import to_row

    fake_intake(fields=answer(selfie_framing="selfie", intake_note="Photograph the building."))
    result = await check_intake(detailed_image(), "image/png")
    key = intake_records.put(to_row(result, image_id="img-aaa", source_url="https://x/a.png",
                                    identity={"dh_id": 41, "dealer_id": "D7",
                                              "post_user": "4428"}))

    row = intake_records.get(key)
    assert row["verdict"] == "reupload"
    assert row["reupload_required"] == 1
    assert row["primary_reason"] == "selfie"
    assert row["selfie_framing"] == "selfie"
    assert row["intake_note"] == "Photograph the building."
    assert row["dh_id"] == 41
    assert row["dealer_id"] == "D7"
    assert row["post_user"] == "4428"
    assert row["vision_input_tokens"] == 1360
    assert row["cost_usd"] > 0


@pytest.mark.anyio
async def test_an_accept_is_written_too(intake_records, fake_intake):
    """The passes are the half that makes a policy rule re-fittable later."""
    from app.core.intake_record import to_row

    fake_intake()
    result = await check_intake(detailed_image(), "image/png")
    key = intake_records.put(to_row(result, image_id="img-bbb"))

    row = intake_records.get(key)
    assert row["verdict"] == "accept"
    assert row["reupload_required"] == 0
    assert row["primary_reason"] == ""
    assert row["building_framing"] == "whole_building"
    assert row["shows_construction"] == 1


@pytest.mark.anyio
async def test_a_local_refusal_records_the_measurements_and_no_tokens(intake_records, fake_intake):
    """Layer 0 spent nothing, and the numbers it decided on are the ones a
    threshold is re-fitted against."""
    from app.core.intake_record import to_row

    fake_intake()
    result = await check_intake(make_image(colour=(0, 0, 0)), "image/png")
    key = intake_records.put(to_row(result, image_id="img-ccc"))

    row = intake_records.get(key)
    assert row["stage"] == "local"
    assert row["primary_reason"] == "unreadable"
    assert row["total_tokens"] == 0
    assert row["quality_status"] == "reject"
    assert row["quality_blur"] is not None


def test_a_claude_check_is_logged_with_its_raw_token_counts():
    """The columns hold what the call spent; `intake_model` says how to price it.

    A Claude call fills the Claude lines of its `Usage`, so a row built from the
    vision lines alone logged a priced check as zero tokens.
    """
    from app.core.costing import Usage
    from app.core.intake_gate import IntakeResult
    from app.core.intake_record import to_row

    settings = get_settings()
    result = IntakeResult(
        status="ok", verdict="accept", stage="model", fields=dict(GOOD),
        model="claude-haiku-5-5",
        usage=Usage(claude_input_tokens=1360, claude_output_tokens=80, estimated=False),
    )
    row = to_row(result, image_id="img-claude", settings=settings)

    assert row["intake_model"] == "claude-haiku-5-5"
    assert row["vision_input_tokens"] == 1360
    assert row["vision_output_tokens"] == 80
    assert row["vision_thought_tokens"] == 0
    assert row["total_tokens"] == 1440
    # The dollar column is the Claude price of those same counts.
    assert row["cost_usd"] == pytest.approx(
        (1360 * settings.price_claude_input_per_m + 80 * settings.price_claude_output_per_m)
        / 1_000_000
    )


def test_a_gemini_check_is_logged_as_it_always_was():
    from app.core.costing import Usage
    from app.core.intake_gate import IntakeResult
    from app.core.intake_record import to_row

    result = IntakeResult(
        status="ok", verdict="accept", stage="model", fields=dict(GOOD),
        model="gemini-2.5-flash",
        usage=Usage(vision_input_tokens=1360, vision_output_tokens=80,
                    vision_thought_tokens=25, estimated=False),
    )
    row = to_row(result, image_id="img-gemini")

    assert (row["vision_input_tokens"], row["vision_output_tokens"],
            row["vision_thought_tokens"]) == (1360, 80, 25)


def test_two_checks_of_one_photograph_are_two_rows(intake_records):
    """Append-only. A reupload is a sequence, and the sequence is the point."""
    from datetime import datetime

    from app.core.intake_gate import IntakeResult
    from app.core.intake_record import to_row

    refused = IntakeResult(status="ok", verdict="reupload", stage="model",
                           reasons=[{"rule": "selfie", "message": "no"}],
                           fields=answer(selfie_framing="selfie"))
    accepted = IntakeResult(status="ok", verdict="accept", stage="model", fields=dict(GOOD))
    intake_records.put(to_row(refused, image_id="img-ddd",
                              checked_at=datetime(2026, 8, 27, 10, 0, 0)))
    intake_records.put(to_row(accepted, image_id="img-ddd",
                              checked_at=datetime(2026, 8, 27, 10, 5, 0)))

    history = intake_records.history("img-ddd")
    assert [row["verdict"] for row in history] == ["reupload", "accept"]


def test_the_same_check_at_the_same_instant_is_not_written_twice(intake_records):
    """A double-click is one event, not two."""
    from datetime import datetime

    from app.core.intake_gate import IntakeResult
    from app.core.intake_record import to_row

    result = IntakeResult(status="ok", verdict="accept", stage="model", fields=dict(GOOD))
    row = to_row(result, image_id="img-eee", checked_at=datetime(2026, 8, 27, 11, 0, 0))
    intake_records.put(row)
    intake_records.put(row)

    assert len(intake_records.history("img-eee")) == 1


def test_the_log_counts_why_photographs_were_sent_back(intake_records):
    """The number that says whether a policy rule is set right."""
    from datetime import datetime

    from app.core.intake_gate import IntakeResult
    from app.core.intake_record import to_row

    for minute, rule in enumerate(["selfie", "selfie", "building_incomplete"]):
        result = IntakeResult(status="ok", verdict="reupload", stage="model",
                              reasons=[{"rule": rule, "message": "x"}], fields=dict(GOOD))
        intake_records.put(to_row(result, image_id=f"img-f{minute}",
                                  checked_at=datetime(2026, 8, 27, 12, minute, 0)))

    assert intake_records.reason_counts() == {"selfie": 2, "building_incomplete": 1}


@pytest.mark.anyio
async def test_a_failed_check_is_logged_as_an_error_not_as_a_refusal(intake_records, fake_intake):
    from app.core.intake_record import to_row

    fake_intake(error=GeminiAPIError("Gemini API returned 503", status_code=503))
    result = await check_intake(detailed_image(), "image/png")
    key = intake_records.put(to_row(result, image_id="img-ggg"))

    row = intake_records.get(key)
    assert row["status"] == "error"
    assert row["verdict"] == ""
    assert row["reupload_required"] == 0
    assert "503" in row["message"]


def test_the_route_never_writes_to_whatever_the_env_points_at(client, fake_intake):
    """The endpoint's store is blocked in conftest, and the write is swallowed --
    so a route test must still answer, and must not have written anywhere."""
    fake_intake()
    response = client.post(
        "/api/v1/intake", files={"file": ("site.png", detailed_image(), "image/png")}
    )
    assert response.status_code == 200
    assert response.json()["verdict"] == "accept"


# --- the gate in front of the corpus ------------------------------------------
#
# The point of the whole thing: a refused photograph must not reach the
# embedding or the fifty-eight-field questionnaire, and an accepted one must
# carry its answers on the vector. `ingest_image` is the single funnel every
# path in goes through -- the routes, the dealerhistory batch, the watcher, the
# area fill-in -- so gating it gates all of them.


@pytest.fixture
def gated(monkeypatch, service, fake_intake):
    """The service with INTAKE_GATE_INGEST on, against a fake intake client."""
    monkeypatch.setattr(service.settings, "intake_gate_ingest", True)
    monkeypatch.setattr(service.settings, "intake_log_enabled", False)
    return service


@pytest.fixture()
def gate_first(monkeypatch, gated):
    """The service in the OLD order: the door first, then the models.

    INGEST_PROBE_BEFORE_GATE is on by default, so this is no longer what a
    deployment does -- but it is the documented fallback if the reorder turns out
    to be wrong, and a fallback nothing exercises is not a fallback. Every
    assertion below about "nothing was called" belongs to THIS order and only to
    it.
    """
    monkeypatch.setattr(gated.settings, "ingest_probe_before_gate", False)
    return gated


@pytest.fixture()
def probe_first(monkeypatch, gated):
    """The service in the NEW order: describe the photograph, then rule on it."""
    monkeypatch.setattr(gated.settings, "ingest_probe_before_gate", True)
    return gated


@pytest.mark.anyio
async def test_in_the_old_order_a_refusal_never_reaches_either_model(
    gate_first, fake_intake, fake_gemini, fake_vision
):
    """The gate-first contract, kept because the switch that restores it is kept.

    This is what made a refusal cost $0.000776 and leave nothing behind, and it
    is the entire economic argument for putting the door in front of the corpus.
    """
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await gate_first.ingest_image(detailed_image(), "image/png")

    assert result.status == "refused"
    assert result.intake.primary_reason == "selfie"
    # Neither Gemini call was made, and nothing was stored.
    assert fake_gemini.image_calls == []
    assert fake_vision.calls == []
    assert gate_first.store.count() == 0


@pytest.mark.anyio
async def test_in_the_new_order_a_refusal_is_described_first_and_then_held(
    probe_first, fake_intake, fake_gemini, fake_vision
):
    """The reorder, stated as an assertion: the refusal happens AFTER the spend.

    This is the inversion of the test above and it is deliberate. A refused
    photograph now carries a vector and a questionnaire, which is what makes a
    challenge a flag flip rather than a re-ingest and what gives a rule re-fit
    something to read. The verdict is still `refused` -- no caller sees a new
    shape for an old outcome.
    """
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await probe_first.ingest_image(detailed_image(), "image/png")

    assert result.status == "refused", "the door still refuses it"
    assert result.intake.primary_reason == "selfie"
    # ...but both models ran BEFORE the door was asked, which is the change.
    assert fake_gemini.image_calls, "the reorder embeds before it rules"
    assert fake_vision.calls, "and reads the scene before it rules"
    assert probe_first.store.count() == 1, "the vector is kept, so a challenge is free"


# --- a photograph read as history ----------------------------------------------
#
# A candidate being read, or a neighbour the circle buys, is history and not an
# upload. On stage on 2026-10-26 the circle put 42 neighbours through the door (10
# of them then sat on Turned away), and the reads left 52 corpus photos
# `described`, waiting on a door nobody was going to ask.


class _Pipeline:
    """The pipeline store in memory, keeping every mark."""

    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.marks = []

    def get(self, image_id):
        return self.rows.get(image_id)

    def mark(self, image_id, state, **fields):
        self.marks.append((image_id, state))
        self.rows[image_id] = {"image_id": image_id, "state": state, **fields}
        return self.rows[image_id]

    def for_ids(self, ids):
        return {i: self.rows[i] for i in ids if i in self.rows}


@pytest.fixture()
def tracked(monkeypatch, probe_first):
    """The new-order service with the pipeline cursor on, over an in-memory store."""
    monkeypatch.setattr(probe_first.settings, "pipeline_state_enabled", True)
    monkeypatch.setattr("app.core.record_db.record_db_enabled", lambda *_a, **_k: True)

    def install(rows=None):
        pipeline = _Pipeline(rows)
        monkeypatch.setattr("app.services.embedding_service.get_pipeline_store", lambda: pipeline)
        return pipeline

    return probe_first, install


@pytest.mark.anyio
async def test_a_history_read_is_never_put_through_the_door(tracked, fake_intake):
    service, install = tracked
    install()
    door = fake_intake(fields=answer(selfie_framing="selfie"))

    result = await service.ingest_image(detailed_image(), "image/png", history=True,
                                        metadata={"source_url": "https://x.test/n.jpg"})

    assert result.status == "success", "history is described whatever the door would say"
    assert door.calls == 0


@pytest.mark.anyio
async def test_a_history_read_leaves_a_corpus_photo_at_corpus(tracked, fake_intake):
    from app.core.image_id import content_id
    from app.core.pipeline_record import STATE_CORPUS

    service, install = tracked
    key = content_id(detailed_image())
    pipeline = install({key: {"image_id": key, "state": STATE_CORPUS}})

    await service.ingest_image(detailed_image(), "image/png", history=True,
                               metadata={"source_url": "https://x.test/c.jpg"})

    assert pipeline.marks == []
    assert pipeline.rows[key]["state"] == STATE_CORPUS


@pytest.mark.anyio
async def test_a_new_photo_read_as_history_is_filed_with_the_corpus(tracked, fake_intake):
    """Never `described` on the way: that state means an upload waiting on the door."""
    from app.core.image_id import content_id
    from app.core.pipeline_record import STATE_CORPUS

    service, install = tracked
    pipeline = install()

    await service.ingest_image(detailed_image(), "image/png", history=True,
                               metadata={"source_url": "https://x.test/n.jpg"})

    assert pipeline.marks == [(content_id(detailed_image()), STATE_CORPUS)]


@pytest.mark.anyio
async def test_a_refusal_is_not_laundered_into_an_accept_by_submitting_twice(
    probe_first, fake_intake, fake_gemini, fake_vision, monkeypatch
):
    """**The bug the reorder introduces, asserted directly.**

    A refused photograph now HAS a vector, and `_already_held` used to treat a
    stored vector as "this image is past the door". Left alone, POSTing the same
    link a second time would find that vector, skip the gate, and answer success
    -- laundering the refusal into an accept and handing anybody who submits
    twice a way round the challenge mechanism entirely.

    So presence in the vector store is no longer the bypass; the pipeline state
    is. The second submission must come back refused, from the STORED verdict,
    without asking either model again.
    """
    from app.core.pipeline_record import STATE_HELD

    fake_intake(fields=answer(selfie_framing="selfie"))
    first = await probe_first.ingest_image(detailed_image(), "image/png")
    assert first.status == "refused"

    # What the pipeline would have recorded. `no_live_clients` blocks the real
    # store, so stand a minimal one in that answers `held` for this photograph
    # -- which is exactly the state the first call above put it in.
    held_id = first.image_id

    class _Held:
        def get(self, image_id):
            if image_id == held_id:
                return {"image_id": image_id, "state": STATE_HELD, "released": None}
            return None

        def mark(self, *_args, **_kwargs):
            return {}

        def for_ids(self, ids):
            return {i: self.get(i) for i in ids if self.get(i)}

    monkeypatch.setattr(
        "app.services.embedding_service.get_pipeline_store", lambda: _Held()
    )
    embeds_before = len(fake_gemini.image_calls)

    again = await probe_first.ingest_image(detailed_image(), "image/png")

    assert again.status == "refused", (
        "a held photograph re-submitted must stay refused -- if this is `success` "
        "the refusal has been laundered and the challenge gate is bypassable"
    )
    # **And it must not re-buy the expensive half.** The embed and the probe are
    # $0.002828; the vector is already held and is still trusted for THAT, which
    # is all a vector was ever evidence of.
    assert len(fake_gemini.image_calls) == embeds_before, (
        "the vector is already held -- re-embedding would pay twice for the same "
        "numbers"
    )

    # The door, though, is re-asked, and that is the fix rather than a leak.
    # `gated` runs with INTAKE_LOG_ENABLED off, so there is no stored verdict to
    # read back: the cursor says `held` and the evidence behind it cannot be
    # produced. The guard answers UNDETERMINED there and gate 2 rules again on
    # the bytes -- one check, $0.000776 -- because the alternatives are to
    # launder the refusal or to invent one from missing evidence, and both are
    # worse. With the intake log ON and the row readable the verdict comes
    # straight back and the re-submission is free; that is the ordinary case,
    # and this is the outage case.


@pytest.mark.anyio
async def test_a_held_photograph_with_its_verdict_on_record_is_refused_for_free(
    probe_first, fake_intake, fake_gemini, fake_vision, monkeypatch
):
    """The ordinary case behind the test above: the evidence IS readable.

    Then nothing is re-asked. The cursor says `held`, the stored verdict says
    why, and the answer is handed back having spent nothing -- which is what
    makes a retry on a refused photograph cost the caller a round trip and
    Google nothing at all.
    """
    from app.core.pipeline_record import STATE_HELD

    fake_intake(fields=answer(selfie_framing="selfie"))
    first = await probe_first.ingest_image(detailed_image(), "image/png")
    assert first.status == "refused"
    held_id = first.image_id

    class _Held:
        def get(self, image_id):
            if image_id == held_id:
                return {"image_id": image_id, "state": STATE_HELD, "released": None}
            return None

        def mark(self, *_args, **_kwargs):
            return {}

    monkeypatch.setattr(
        "app.services.embedding_service.get_pipeline_store", lambda: _Held()
    )
    # The verdict, readable this time. Patched where `_stored_verdict` reaches
    # for it rather than by turning the log on, because the log writes through a
    # store `no_live_clients` blocks on purpose.
    #
    # Built as a real IntakeResult and not lifted off `first.intake`, which is
    # the RESPONSE model (IntakeSummary) and carries no `reupload_required` --
    # that is a property of the gate's own frozen dataclass, computed from
    # `verdict`, and it is the field the guard branches on. `stage="reused"` is
    # what `intake_reuse.stored_result` stamps, and the zero Usage is the honest
    # bill for a verdict that was read rather than bought.
    from app.core.costing import Usage
    from app.core.intake_gate import IntakeResult
    from app.core.intake_model import REUPLOAD

    stored = IntakeResult(
        status="ok",
        verdict=REUPLOAD,
        reasons=[{"rule": "selfie", "message": "This is a selfie."}],
        stage="reused",
        fields=answer(selfie_framing="selfie"),
        usage=Usage(estimated=False),
    )
    monkeypatch.setattr(
        probe_first, "_stored_verdict",
        lambda image_id: _completed(stored),
    )
    before = (len(fake_gemini.image_calls), len(fake_vision.calls))

    again = await probe_first.ingest_image(detailed_image(), "image/png")

    assert again.status == "refused"
    assert (len(fake_gemini.image_calls), len(fake_vision.calls)) == before, (
        "a held photograph whose verdict is on record is answered from the row "
        "and must spend nothing at all"
    )


async def _completed(value):
    """`_stored_verdict` is awaited, so a stub for it has to be awaitable."""
    return value


@pytest.mark.anyio
async def test_a_refusal_is_not_an_error(gated, fake_intake):
    """Nothing went wrong -- the check ran and the answer was no. A batch that
    files this as a failure reports a working gate as a broken pipeline."""
    fake_intake(fields=answer(shows_construction=False))
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.status == "refused"
    assert result.status != "error"
    assert result.message  # the sentence for whoever reshoots


@pytest.mark.anyio
async def test_a_refusal_still_reports_what_the_check_cost(gate_first, fake_intake):
    """In the OLD order a refusal is billed for the door and nothing else.

    Pinned to gate-first on purpose: the exact token count below is the intake
    call alone, and under the reorder a refusal is also billed for the embed and
    the probe that ran before it. Both numbers are right for their own order,
    and the one thing that must never happen in either is a refusal reporting
    itself as free -- Google billed for the call whatever the ingest did next.
    """
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await gate_first.ingest_image(detailed_image(), "image/png")

    assert result.usage.vision_input_tokens == 1360
    assert result.usage.cost_usd > 0


@pytest.mark.anyio
async def test_in_the_new_order_a_refusal_is_billed_for_the_probe_too(
    probe_first, fake_intake
):
    """The other half of the trade, asserted so nobody has to take it on trust.

    A refusal under the reorder costs the full ingest and not a third of a cent,
    and a cost report that understated that would make the reorder look free
    when it is not.
    """
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await probe_first.ingest_image(detailed_image(), "image/png")

    assert result.usage.cost_usd > 0
    assert result.usage.vision_input_tokens > 1360, (
        "the door's own tokens plus the probe's -- a refusal is no longer cheap"
    )


@pytest.mark.anyio
async def test_an_accepted_photograph_goes_on_to_both_models(gated, fake_intake,
                                                             fake_gemini, fake_vision):
    fake_intake()
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.status == "success"
    assert len(fake_gemini.image_calls) == 1   # the embedding
    assert len(fake_vision.calls) == 1         # the questionnaire
    assert gated.store.count() == 1


@pytest.mark.anyio
async def test_only_an_accepted_photograph_carries_the_intake_answers(gated, fake_intake):
    """The metadata is written for accepts and for nothing else."""
    fake_intake()
    result = await gated.ingest_image(detailed_image(), "image/png")

    stored = gated.store.records[result.image_id][1]
    assert stored["intake_verdict"] == "accept"
    assert stored["intake_building_framing"] == "whole_building"
    assert stored["intake_selfie_framing"] == "not_a_selfie"


@pytest.mark.anyio
async def test_the_intake_keys_do_not_collide_with_the_questionnaire(gated, fake_intake,
                                                                     fake_vision, monkeypatch):
    """Layer two also answers `is_selfie` and `image_quality` on the same vector.

    Two unprefixed answers to one question is a metadata filter that silently
    means the wrong thing, so every intake key is prefixed.
    """
    fake_intake(fields=answer(selfie_framing="selfie", shows_construction=True,
                              building_framing="whole_building"))
    # Accepted, because the selfie rule is off for this one. Through monkeypatch
    # so it is undone: `get_settings()` is cached, so `service.settings` IS the
    # process-wide object and a raw setattr on it leaks into every later test.
    monkeypatch.setattr(gated.settings, "intake_reject_selfies", False)
    result = await gated.ingest_image(detailed_image(), "image/png")

    stored = gated.store.records[result.image_id][1]
    assert stored["intake_selfie_framing"] == "selfie"
    # Layer two's own answer is untouched and separate.
    assert "is_selfie" not in stored or stored["is_selfie"] != stored["intake_selfie_framing"]


@pytest.mark.anyio
async def test_a_failed_check_reports_an_error(gated, fake_intake, fake_gemini):
    """An outage requires a retry, without claiming an admission or refusal."""
    fake_intake(error=GeminiAPIError("Gemini API returned 503", status_code=503))
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.status == "error"
    assert result.rate_limited is False
    assert len(fake_gemini.image_calls) == 1


@pytest.mark.anyio
async def test_the_gate_can_be_switched_off_per_image(gated, fake_intake, fake_gemini):
    client = fake_intake(fields=answer(selfie_framing="selfie"))
    result = await gated.ingest_image(detailed_image(), "image/png", with_intake=False)

    assert result.status == "success"
    assert client.calls == 0


@pytest.mark.anyio
async def test_an_image_already_in_the_corpus_is_not_re_checked(gated, fake_intake):
    """Past the door already. Re-checking would spend $0.000582 to be told what
    the corpus already acted on."""
    fake_intake()
    image = detailed_image()
    first = await gated.ingest_image(image, "image/png")
    client = fake_intake()  # a fresh counter
    second = await gated.ingest_image(image, "image/png")

    assert first.status == "success"
    assert second.reused is True
    assert client.calls == 0


@pytest.mark.anyio
async def test_a_search_input_is_not_gated(gated, fake_intake, fake_gemini):
    """`/match` asks the corpus what a photograph looks like -- often a selfie,
    because that is what a fraud check is for. Refusing to index the thing being
    investigated would make the query fail on its own subject."""
    client = fake_intake(fields=answer(selfie_framing="selfie"))
    stored = await gated.persist_query_image(detailed_image(), "image/png", index_vector=True)

    assert stored.indexed is True
    assert client.calls == 0


# --- the log, read back ------------------------------------------------------------
#
# `image_intake` is the ONLY place a refused photograph exists. It leaves no
# vector, no questionnaire and no scene row, so a photograph that was sent back
# and one that was never submitted are the same absence everywhere else.


def _stored(store, **overrides):
    """One check written straight to the table, without running the gate."""
    from app.core.intake_record import (
        INTAKE_COLUMNS, _BOOL_COLUMNS, _FLOAT_COLUMNS, _INT_COLUMNS,
    )

    # Text columns default to '' and numeric ones to NULL: PostgreSQL refuses ''
    # for a DOUBLE PRECISION, and a row of empty strings is not what the writer
    # produces anyway.
    numeric = set(_BOOL_COLUMNS) | set(_FLOAT_COLUMNS) | set(_INT_COLUMNS) | {"checked_at"}
    row = {column: (None if column in numeric else "") for column in INTAKE_COLUMNS}
    row.update({
        "intake_id": overrides.get("intake_id", "a" * 64),
        "image_id": "img-1",
        "checked_at": "2026-08-28 10:00:00",
        "verdict": "reupload",
        "status": "ok",
        "stage": "model",
        "primary_reason": "not_construction",
        "reasons": "not_construction; is_selfie",
        "reupload_required": 1,
        "shows_construction": 0,
        "frame_has_content": None,
        "confidence": 0.82,
        "cost_usd": 0.000582,
        "dealer_id": "233107804",
        "dh_id": 14035172,
    })
    row.update(overrides)
    store.db.execute(
        f"INSERT INTO image_intake ({', '.join(INTAKE_COLUMNS)}) "
        f"VALUES ({', '.join(['%s'] * len(INTAKE_COLUMNS))})",
        [row[column] for column in INTAKE_COLUMNS],
    )
    return row


def test_a_stored_check_reads_back_in_the_shape_the_api_hands_out(intake_records):
    _stored(intake_records)

    row = intake_records.all(limit=10)[0]

    # The joined cell comes back as a list; a caller filtering on a rule should
    # not have to know how it is stored.
    assert row["reasons"] == ["not_construction", "is_selfie"]
    # SMALLINT NULL is three-state, and all three survive the round trip.
    assert row["reupload_required"] is True
    assert row["shows_construction"] is False
    assert row["frame_has_content"] is None, "never reached is not the same as false"
    assert row["confidence"] == 0.82
    assert row["dh_id"] == 14035172


def test_an_enum_never_answered_comes_back_null_not_blank(intake_records):
    """A screen drawing an em dash for a null and a blank cell for '' shows two
    different things for one state."""
    _stored(intake_records, verdict="accept", primary_reason="", reasons="")

    row = intake_records.all(limit=10)[0]
    assert row["primary_reason"] is None
    assert row["reasons"] == []


def test_the_refusals_can_be_filtered_from_the_accepts(intake_records):
    _stored(intake_records, intake_id="a" * 64, verdict="reupload")
    _stored(intake_records, intake_id="b" * 64, verdict="accept", primary_reason="")

    assert intake_records.matching(verdict="reupload") == 1
    assert intake_records.matching(verdict="accept") == 1
    assert intake_records.matching() == 2
    assert [r["verdict"] for r in intake_records.all(limit=10, verdict="reupload")] == ["reupload"]


def test_a_check_that_never_reached_a_verdict_groups_under_error(intake_records):
    """Neither accepted nor refused. Reading it as either would be wrong -- the
    photograph was not judged at all."""
    _stored(intake_records, intake_id="c" * 64, verdict="", status="error")

    mix = {one["verdict"]: one["checks"] for one in intake_records.verdict_mix()}
    assert mix == {"error": 1}


def test_the_reason_mix_counts_the_primary_reason_only(intake_records):
    """A check can trip several rules. Counting them all would file one refusal
    under four headings and make the mix add up to more than the total."""
    _stored(intake_records, intake_id="d" * 64,
            primary_reason="not_construction", reasons="not_construction; is_selfie")
    _stored(intake_records, intake_id="e" * 64,
            primary_reason="is_selfie", reasons="is_selfie")

    mix = {one["reason"]: one["checks"] for one in intake_records.reason_mix()}
    assert mix == {"not_construction": 1, "is_selfie": 1}
    assert sum(mix.values()) == intake_records.matching(verdict="reupload")


def test_the_list_route_opens_on_what_was_turned_away(
    client, intake_records, monkeypatch, quiet_intake_decorations
):
    # `no_live_clients` blocks the route's own store on purpose: RECORD_DB_NAME
    # points at the LIVE database on a developer's machine, and this endpoint
    # swallows a failed write. Pointing it at the test store is what that guard
    # asks for -- it is not being switched off.
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_intake_record_store", lambda: intake_records)
    _stored(intake_records, intake_id="f" * 64, verdict="reupload")
    _stored(intake_records, intake_id="0" * 64, verdict="accept", primary_reason="")

    body = client.get("/api/v1/intake?verdict=reupload").json()

    assert body["total"] == 1
    assert body["checks"][0]["verdict"] == "reupload"
    assert body["checks"][0]["reasons"] == ["not_construction", "is_selfie"]
    # The mixes count every row, not the filtered page, so the headers do not
    # move as somebody filters.
    assert {one["verdict"] for one in body["verdict_mix"]} == {"reupload", "accept"}
    assert body["saving"] is True


def test_the_list_says_why_it_is_empty_rather_than_looking_empty(client, monkeypatch):
    """An empty list because nothing is kept and an empty list because nothing was
    ever refused are different facts, and only one of them is fine."""
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "record_db_enabled", lambda settings=None: False)

    body = client.get("/api/v1/intake").json()
    assert body["saving"] is False
    assert body["checks"] == []
    assert "RECORD_DB_HOST" in body["message"]


def test_the_intake_list_takes_a_date_window_on_the_visit_or_the_check(
    client, intake_records, monkeypatch, quiet_intake_decorations
):
    """The Turned away screen's CSV export and filter: a window on the visit's own
    date by default, or on when the front door checked it, inclusive. The total
    moves with the rows."""
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_intake_record_store", lambda: intake_records)
    _stored(intake_records, intake_id="1" * 64, image_id="october",
            visit_date="2026-10-03", checked_at="2026-11-19 10:00:00")
    _stored(intake_records, intake_id="2" * 64, image_id="november",
            visit_date="2026-11-02", checked_at="2026-11-18 09:00:00")

    def ids(**params):
        body = client.get("/api/v1/intake", params=params).json()
        assert body["total"] == len(body["checks"])
        return [one["image_id"] for one in body["checks"]]

    assert ids(date_from="2026-10-01", date_to="2026-10-31") == ["october"]
    assert ids(date_from="2026-11-01") == ["november"]
    assert ids(date_on="checked", date_from="2026-11-19") == ["october"]
    assert ids(date_on="checked", date_to="2026-11-18") == ["november"]
    assert sorted(ids()) == ["november", "october"]
    assert client.get("/api/v1/intake", params={"date_to": "19-11-2026"}).status_code == 400
    assert client.get("/api/v1/intake", params={"date_on": "filed"}).status_code == 422


def test_employees_counts_how_many_times_each_employee_was_checked(
    client, intake_records, monkeypatch, quiet_intake_decorations
):
    """The Turned away screen's Employees view: one row per employee behind the
    checks the list's own filters select, most first, refused/accepted split."""
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_intake_record_store", lambda: intake_records)
    for n, (user, verdict, visit) in enumerate((("4447", "reupload", "2026-10-01"),
                                                 ("4447", "reupload", "2026-10-02"),
                                                 ("4447", "accept", "2026-10-03"),
                                                 ("2950", "reupload", "2026-10-06"))):
        _stored(intake_records, intake_id=str(n) * 64, image_id=f"img-{n}", post_user=user,
                verdict=verdict, visit_date=visit)

    body = client.get("/api/v1/intake/employees").json()
    assert body["total_employees"] == 2 and body["total_rows"] == 4
    top, rest = body["employees"]
    assert (top["emp_id"], top["rows"], top["refused"], top["accepted"], top["objected"]) == ("4447", 3, 2, 1, 0)
    assert (top["first_visit"], top["last_visit"]) == ("2026-10-01", "2026-10-03")
    assert (rest["emp_id"], rest["rows"], rest["refused"]) == ("2950", 1, 1)

    refused = client.get("/api/v1/intake/employees", params={"verdict": "reupload"}).json()
    assert [(one["emp_id"], one["rows"]) for one in refused["employees"]] == [("4447", 2), ("2950", 1)]
    early = client.get("/api/v1/intake/employees", params={"date_to": "2026-10-02"}).json()
    assert [(one["emp_id"], one["rows"]) for one in early["employees"]] == [("4447", 2)]


def test_pipeline_links_filter_the_existing_intake_list_and_its_count(
    client, intake_records, record_tables, monkeypatch, quiet_intake_decorations
):
    from app.core.pipeline_record import PipelineStore
    import app.api.v1.endpoints.intake as module

    monkeypatch.setattr(module, "get_intake_record_store", lambda: intake_records)
    pipeline = PipelineStore(record_tables)
    pipeline.clear()
    _stored(intake_records, intake_id="1" * 64, image_id="held-photo")
    _stored(intake_records, intake_id="2" * 64, image_id="released-photo")
    pipeline.mark("held-photo", "held")
    pipeline.mark("released-photo", "released")

    response = client.get("/api/v1/intake?pipeline_state=held&verdict=reupload")
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1
    assert [row["image_id"] for row in response.json()["checks"]] == ["held-photo"]
    assert client.get("/api/v1/intake?pipeline_state=held&offset=1").json()["checks"] == []
    assert client.get("/api/v1/intake?pipeline_state=held&offset=1").json()["total"] == 1

    # A pipeline transition also invalidates the native list's cached total.
    pipeline.mark("held-photo", "released")
    body = client.get("/api/v1/intake?pipeline_state=held&verdict=reupload").json()
    assert body["total"] == 0 and body["checks"] == []
    assert client.get("/api/v1/intake?pipeline_state=released").json()["total"] == 2
    assert client.get("/api/v1/intake?pipeline_state=unknown").status_code == 422

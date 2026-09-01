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


@pytest.mark.anyio
async def test_a_refused_photograph_never_reaches_the_embedding(gated, fake_intake,
                                                                fake_gemini, fake_vision):
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.status == "refused"
    assert result.intake.primary_reason == "selfie"
    assert result.intake.reasons[0]["rule"] == "selfie" if isinstance(
        result.intake.reasons[0], dict) else result.intake.reasons[0].rule == "selfie"
    # Neither Gemini call was made, and nothing was stored.
    assert fake_gemini.image_calls == []
    assert fake_vision.calls == []
    assert gated.store.count() == 0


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
async def test_a_refusal_still_reports_what_the_check_cost(gated, fake_intake):
    fake_intake(fields=answer(selfie_framing="selfie"))
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.usage.vision_input_tokens == 1360
    assert result.usage.cost_usd > 0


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
async def test_a_failed_check_lets_the_image_through(gated, fake_intake, fake_gemini):
    """An outage must not read as a corpus of bad photography."""
    fake_intake(error=GeminiAPIError("Gemini API returned 503", status_code=503))
    result = await gated.ingest_image(detailed_image(), "image/png")

    assert result.status == "success"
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


def test_the_list_route_opens_on_what_was_turned_away(client, intake_records, monkeypatch):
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

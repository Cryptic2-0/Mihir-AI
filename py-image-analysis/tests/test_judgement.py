"""Layer three: what goes into the one call, and the ways it declines.

Nothing here reaches Gemini. `FakeJudge` stands in for the HTTP call and returns
whatever body a test hands it, which is the right seam: what is worth testing is
not that `httpx` posts -- `tests/test_gemini_client.py` covers that -- but the
things that only exist here.

  * **What is sent, and what is not.** The whole rebuild is that the model gets
    the stored questionnaires and the match numbers and *nothing else*: no
    photographs, no `dealerhistory` rows, no `dealer_master` block, no second
    lookup of nearby photographs inside the call. All four used to be assembled
    fresh for every pair, up to fifteen times an upload. Only a test says so.
  * **All fifty-five fields, for every photograph.** The questionnaire is the
    evidence now. A digest would be this module deciding the verdict in advance.
  * **Six answers, not twenty-four.** The other eighteen are derived from the
    stored rows by `scene_verdict` for nothing, and `merge` puts the row back
    together in the shape the record and the screen already expect.
  * **The free answer.** A candidate whose `image_id` equals the upload's is one
    photograph filed twice, decided by identity, with no call opened at all.
  * **A gap is named, never silent**, and **a failure leaves the band standing**.
"""
import json

import pytest

from app.config import get_settings
from app.core.candidates import Candidate, CandidateSet
from app.core.comparison import Comparison, apply_judgement
from app.core.gemini_client import GeminiAPIError
from app.core.image_fields import MODEL_FIELDS
from app.core.judgement import (
    Brief,
    Judgement,
    build_brief,
    by_identity,
    judge_enabled,
    judge_pair,
    judge_upload,
    worst_case_cost,
)
from app.core.verdict_model import ASKED, STRUCTURAL_CALCULATION_BASIS, VERDICT_FIELDS

UPLOAD = "https://example.invalid/upload.png"
OTHER = "https://example.invalid/other.png"


# --- the evidence ---------------------------------------------------------------


def scene(**overrides):
    """A questionnaire row, with enough filled in to derive a whole verdict."""
    row = {
        "primary_subject": "building_under_construction",
        "subject_confidence": "high",
        "construction_present": True,
        "construction_stage": "slab_cast",
        "storeys_visible": 2,
        "work_activity": "active_work",
        "people_count": 3,
        "people_activity": "working",
        "ppe_observed": [],
        "equipment_present": ["mixer"],
        "materials_present": ["bricks", "cement_bags"],
        "steel_visible": True,
        "steel_form": "tmt_bars",
        "image_quality": "sharp",
        "image_usable": True,
        "shop_name_text": "Maa Tara Hardware",
        "timestamp_overlay_text": "12/03/2025 09:41",
        "rephotograph_suspected": False,
        "description": "A two-storey frame with slab formwork going in.",
    }
    row.update(overrides)
    return row


def upload_side(image_id="img_upload", **overrides):
    return Candidate(
        index=0,
        source_url=UPLOAD,
        image_id=image_id,
        visit_date=overrides.pop("visit_date", "2025-08-01"),
        dealer_id=overrides.pop("dealer_id", "40219"),
        post_user=overrides.pop("post_user", "U1"),
        fields=overrides.pop("fields", scene()),
        **overrides,
    )


def candidate_side(index=1, image_id="img_other", **overrides):
    return Candidate(
        index=index,
        source_url=overrides.pop("source_url", OTHER),
        image_id=image_id,
        buckets=overrides.pop("buckets", ["nearest_match", "same_dealer"]),
        similarity=overrides.pop("similarity", 0.94),
        distance_m=overrides.pop("distance_m", 41000.0),
        days_apart=overrides.pop("days_apart", 21),
        same_dealer=overrides.pop("same_dealer", False),
        same_user=overrides.pop("same_user", False),
        same_image=overrides.pop("same_image", False),
        visit_date=overrides.pop("visit_date", "2025-07-11"),
        dealer_id=overrides.pop("dealer_id", "33107"),
        post_user=overrides.pop("post_user", "U2"),
        fields=overrides.pop("fields", scene(construction_stage="structural_frame")),
        **overrides,
    )


def found(*candidates, upload=None, gaps=(), dropped=0):
    return CandidateSet(
        upload=upload or upload_side(),
        candidates=list(candidates) or [candidate_side()],
        gaps=list(gaps),
        dropped_unread=dropped,
    )


def brief(*candidates, **kwargs):
    return build_brief(found(*candidates, **kwargs), get_settings())


# --- an answer a judge would give ------------------------------------------------


def answer(**overrides):
    """A well-formed layer-three answer. Six fields, and that is all of them."""
    body = {
        "candidate": 1,
        "pair": "same_photo",
        "fraud": "fraud",
        "fraud_confidence": 0.91,
        "fraud_kind": "reused_photograph",
        "reason": "Candidate 1 is filed against account 33107 and this one against 40219, "
                  "21 days and 41 km apart, at 0.94 similarity.",
    }
    body.update(overrides)
    return body


def body_for(payload, finish="STOP", tokens=(8600, 60)):
    """A Gemini `generateContent` body around one JSON answer."""
    return {
        "candidates": [{
            "content": {"parts": [{
                "text": json.dumps(payload) if isinstance(payload, (dict, list)) else payload
            }]},
            "finishReason": finish,
        }],
        "usageMetadata": {
            "promptTokenCount": tokens[0],
            "candidatesTokenCount": tokens[1],
            "totalTokenCount": sum(tokens),
        },
    }


class FakeJudge:
    """The judge client with the HTTP call replaced by a scripted reply.

    Wraps the real one so the prompt, the schema, the coercion, the derivation,
    the salvage and the temperature ladder are all the real code -- only `post`
    is fake.
    """

    def __init__(self, *bodies, error=None, errors=None, retry_temperatures=()):
        from app.core.image_fields import schema_for
        from app.core.judgement import GeminiJudgeClient
        from app.core.verdict_model import ASKED_FIELDS, PROMPT

        inner = GeminiJudgeClient.__new__(GeminiJudgeClient)
        inner.model = "fake-judge"
        inner.prompt = PROMPT
        inner.schema = schema_for(ASKED_FIELDS)
        inner.temperature = 0.0
        inner.max_output_tokens = 400
        inner.thinking = None
        inner.retry_temperatures = list(retry_temperatures)
        inner.settings = get_settings()

        self._inner = inner
        self.bodies = list(bodies)
        self.errors = list(errors or ([error] if error else []))
        self.calls = []

        async def post(method, payload):
            self.calls.append((method, payload))
            if self.errors:
                raise self.errors.pop(0)
            return self.bodies.pop(0) if self.bodies else body_for(answer())

        inner.post = post

    async def judge(self, brief):
        return await self._inner.judge(brief)

    # --- what the one request actually carried ------------------------------

    @property
    def payload(self):
        assert self.calls, "the judge was never called"
        return self.calls[-1][1]

    @property
    def parts(self):
        return self.payload["contents"][0]["parts"]

    @property
    def text(self):
        return "\n".join(part["text"] for part in self.parts if "text" in part)

    @property
    def inline_images(self):
        return [part for part in self.parts if "inlineData" in part]


@pytest.fixture
def judge_other_on(monkeypatch):
    """The starting rules with `judge_other` switched back on (it ships off)."""
    import copy

    from app.core.verdict_rules import STARTING_RULE_SET, rule

    rules = copy.deepcopy(STARTING_RULE_SET)
    rule(rules, "judge_other")["enabled"] = True
    monkeypatch.setattr("app.core.judgement.active_rule_set",
                        lambda settings=None: (rules, None, ""))


@pytest.fixture(autouse=True)
def judging(monkeypatch):
    """Layer three on, for every test in this file."""
    settings = get_settings()
    monkeypatch.setattr(settings, "judge_enabled", True, raising=False)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key", raising=False)
    return settings


# --- what is sent -----------------------------------------------------------------


async def test_no_photographs_are_sent(judging):
    """The whole rebuild, in one assertion.

    Two inline images per call, fifteen calls an upload, was the bill. The pixel
    signals it carried -- a photograph of a screen, a burned-in timestamp -- are
    already on the questionnaire, so nothing was lost by stopping.
    """
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    assert judge.inline_images == []
    assert all("text" in part for part in judge.parts)
    assert len(judge.parts) == 2, "the evidence, then the instruction. Nothing else"


def _tiny_jpeg(colour=(120, 60, 30)):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def photos(monkeypatch):
    """Every photograph fetches as a tiny JPEG; `fetched` records which, in order."""
    fetched = []

    async def fetch(url):
        fetched.append(url)
        if "unreachable" in url:
            raise OSError("no route")
        return _tiny_jpeg(), "image/jpeg"

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    return fetched


async def test_the_judge_sees_the_upload_and_its_closest_candidates(judging, photos, monkeypatch):
    """2026-10-29: a judge reading only the numbers called two different brick
    houses, 0.947 alike and 5 km apart, a reused photo. With JUDGE_IMAGES set it
    is shown the upload and the candidates it is likeliest to name."""
    monkeypatch.setattr(judging, "judge_images", 2, raising=False)
    judge = FakeJudge()
    near = candidate_side(index=1, image_id="img-1", source_url="https://x/1.png", similarity=0.80)
    best = candidate_side(index=2, image_id="img-2", source_url="https://x/2.png", similarity=0.95)
    next_ = candidate_side(index=3, image_id="img-3", source_url="https://x/3.png", similarity=0.90)

    judgement = await judge_upload(found(near, best, next_), client=judge, settings=judging)

    assert len(judge.inline_images) == 3
    labels = [part["text"] for part in judge.parts if "text" in part and part["text"].startswith("PHOTOGRAPH")]
    assert labels == ["PHOTOGRAPH OF THE UPLOAD", "PHOTOGRAPH OF CANDIDATE [2]", "PHOTOGRAPH OF CANDIDATE [3]"]
    # The evidence first, then the photographs, and the instruction still last.
    assert judge.parts[0]["text"].startswith("THE EVIDENCE")
    assert "inlineData" not in judge.parts[-1]
    assert judge.parts[-1]["text"] == judge._inner.prompt
    assert judgement.images_sent == 3


async def test_a_candidate_the_pixels_matched_is_always_shown(judging, photos, monkeypatch):
    """The copy check's own match is the one a reviewer must be able to check by eye."""
    monkeypatch.setattr(judging, "judge_images", 1, raising=False)
    judge = FakeJudge()
    viewed = candidate_side(index=1, image_id="img-1", source_url="https://x/1.png", similarity=0.70,
                            near_copy="same_view")
    best = candidate_side(index=2, image_id="img-2", source_url="https://x/2.png", similarity=0.95)

    await judge_upload(found(viewed, best), client=judge, settings=judging)

    labels = [part["text"] for part in judge.parts if "text" in part and part["text"].startswith("PHOTOGRAPH")]
    assert labels == ["PHOTOGRAPH OF THE UPLOAD", "PHOTOGRAPH OF CANDIDATE [1]"]


async def test_no_photographs_go_when_the_upload_cannot_be_fetched(judging, photos, monkeypatch):
    """A candidate's picture with no upload to set it beside answers nothing."""
    monkeypatch.setattr(judging, "judge_images", 2, raising=False)
    judge = FakeJudge()
    upload = upload_side()
    upload.source_url = "https://unreachable.invalid/u.png"

    judgement = await judge_upload(found(candidate_side(), upload=upload), client=judge, settings=judging)

    assert judge.inline_images == []
    assert judgement.images_sent == 0
    assert any("photograph" in gap and "could not be fetched" in gap for gap in judgement.gaps)


def test_the_cost_ceiling_counts_the_photographs(judging, monkeypatch):
    from app.core.judgement import worst_case_cost

    without = worst_case_cost(judging, candidates=5)
    monkeypatch.setattr(judging, "judge_images", 3, raising=False)
    assert worst_case_cost(judging, candidates=5) > without


async def test_every_questionnaire_field_is_sent_for_every_photograph(judging):
    """All fifty-five, for the upload and for each candidate. Not a digest.

    The questionnaire IS the evidence now. Choosing here which of its answers
    matter would be this module deciding the verdict before the model sees it.
    """
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    for name in MODEL_FIELDS:
        assert judge.text.count(f"{name}:") >= 2, f"{name} missing for a photograph"


async def test_the_dossier_that_used_to_be_sent_is_not(judging):
    """No visit rows, no account block, no nested neighbour lookup.

    Those three cost a `site_visits`, a `dealer_profiles` and a `visits_in_box`
    -- the last a four-second unindexed scan of 3.3 million rows -- **per pair**,
    up to fifteen times an upload, for evidence that was identical every time.
    """
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    assert "dealer_master" not in judge.text
    assert "entry timestamp" not in judge.text
    assert "selfie" not in judge.text.lower() or "is_selfie" in judge.text
    assert "THE NEAREST" not in judge.text


async def test_the_match_numbers_are_sent_with_each_candidate(judging):
    """The other half of the evidence: how the two actually matched."""
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    assert "0.9400" in judge.text
    assert "41000.0" in judge.text
    assert "days between the two visit dates: 21" in judge.text
    assert "both filed against one account: NO" in judge.text


async def test_why_a_candidate_is_here_is_sent(judging):
    """A photograph three ways of looking picked independently is stronger
    evidence than one a single way found, and the model is told which."""
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    assert "one of the closest matches in the whole corpus" in judge.text
    assert "filed against the same account" in judge.text


async def test_a_candidate_with_no_questionnaire_says_so(judging):
    """Never silence. A candidate with a vector and no scene row is evidence
    about its similarity and nothing else, and the prompt has to say that rather
    than print fifty-five nulls that read as answered."""
    judge = FakeJudge()
    await judge_upload(found(candidate_side(fields={})), client=judge, settings=judging)

    assert "NOT RECORDED for this photograph" in judge.text


async def test_the_gaps_lead_the_prompt(judging):
    """A finding reached without the visit table is weaker than one reached with
    it, and the model must not read an absence as a negative finding."""
    judge = FakeJudge()
    await judge_upload(
        found(gaps=["the visit table could not be read"]), client=judge, settings=judging
    )

    assert judge.text.index("WHAT IS MISSING") < judge.text.index("THE UPLOAD")
    assert "do not treat any of it as a negative finding" in judge.text


# --- what is asked ----------------------------------------------------------------


async def test_only_six_fields_are_asked_for(judging):
    """Seventeen of the twenty-three used to be bought from a model that had
    already been paid to answer them at ingest."""
    judge = FakeJudge()
    await judge_upload(found(), client=judge, settings=judging)

    schema = judge.payload["generationConfig"]["responseSchema"]
    assert set(schema["properties"]) == set(ASKED)
    assert "progress" not in schema["properties"]
    assert "ppe" not in schema["properties"]
    assert "summary" not in schema["properties"]


async def test_the_row_still_carries_every_verdict_field(judging):
    """The row's shape has not changed -- only where each value came from. The
    columns, the screen and `flags_for` are all written against these names."""
    judge = FakeJudge()
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered
    for name in VERDICT_FIELDS:
        assert name in result.fields, name


async def test_the_derived_half_comes_from_the_stored_questionnaires(judging):
    """The model answered none of these. They were read at ingest."""
    judge = FakeJudge()
    result = await judge_upload(found(), client=judge, settings=judging)

    # The candidate is not a photograph of this site -- the fixture puts the two
    # visits far apart -- so `progress` says there is nothing earlier to compare
    # against, which is the honest answer and is emphatically not a finding.
    assert result.get("progress") == "no_earlier_photograph"
    assert result.get("site_activity") == "active_work"
    assert result.get("workers_visible") == 3
    assert result.get("safety_compliance") == "gaps_visible"
    assert result.get("ppe") is None  # PPE is a scene observation, not a fraud verdict.
    assert "reinforcement bar" in result.get("structural_observations")


async def test_the_one_sentence_becomes_both_reason_columns(judging):
    """`pair_reason` and `fraud_reasons` are separate columns because the record
    was built that way. Buying a second sentence to fill the second would be
    paying twice to say one thing."""
    judge = FakeJudge()
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.get("pair_reason").startswith("Candidate 1 is filed against")
    assert result.get("fraud_reasons") == [result.get("pair_reason")]


async def test_no_evidence_carries_no_fraud_reasons(judging):
    """A reason under a finding that was never made would read as evidence for
    it. `coerce` already drops `fraud_kind`; this is the same rule for the list."""
    judge = FakeJudge(body_for(answer(fraud="no_evidence", fraud_kind=None, candidate=None)))
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.get("fraud") == "no_evidence"
    assert result.get("fraud_reasons") == []
    assert result.get("fraud_kind") is None


# --- the one claim the number refutes ----------------------------------------------
#
# The model is handed the cosine and is deliberately not bound by it -- a model
# that never departed from the bars would be the bars. `same_photo` and
# `reused_photograph` are the exception, because they are not statements about
# resemblance at all: they say the two files are one photograph.


async def test_a_reuse_call_the_readings_will_not_carry_is_struck(judging):
    """0.82 between two stored readings is two men posing at one structural frame
    against two other men posing at another. It was reaching reviewers as fraud."""
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(similarity=0.82, distance_m=891_145.7)),
        client=judge, settings=judging,
    )

    assert result.get("fraud") == "no_evidence"
    assert result.get("fraud_kind") is None
    assert result.get("fraud_reasons") == []
    assert result.flagged is False
    assert any("reused photograph" in gap for gap in result.gaps)


async def test_the_pair_drops_to_the_word_its_own_cosine_supports(judging):
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(similarity=0.82)), client=judge, settings=judging
    )

    assert result.get("pair") == "close"
    assert result.get("pair_reason").startswith("These are not one photograph filed twice")
    # Struck, so the model's sentence is marked as overruled and not read as true.
    assert "The model said (overruled):" in result.get("pair_reason")


async def test_the_finding_this_service_exists_for_is_untouched(judging):
    """0.94, two accounts, three weeks and forty kilometres apart -- the pair
    `comparison.py`'s docstring is written about. A guard drawn at the same
    threshold rather than the place threshold would have struck exactly it."""
    judge = FakeJudge()
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.get("pair") == "same_photo"
    assert result.get("fraud") == "fraud"
    assert result.get("fraud_kind") == "reused_photograph"
    assert result.gaps == []


async def test_byte_identity_is_never_overruled_by_a_cosine(judging):
    """The hash is the strongest evidence in the service. A low cosine beside it
    is a fact about the embedding, not about the files."""
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(similarity=0.71, same_image=True)),
        client=judge, settings=judging,
    )

    assert result.get("pair") == "same_photo"
    assert result.get("fraud_kind") == "reused_photograph"


async def test_a_call_that_is_not_about_identity_is_left_alone(judging, judge_other_on):
    """`wrong_time`, `wrong_place` and `staged_or_unrelated` rest on the dates,
    the fixes and the questionnaires, not on the two files being one file."""
    judge = FakeJudge(body_for(answer(pair="close", fraud_kind="wrong_time")))
    result = await judge_upload(
        found(candidate_side(similarity=0.71)), client=judge, settings=judging
    )

    assert result.get("fraud") == "fraud"
    assert result.get("fraud_kind") == "wrong_time"


async def test_the_named_candidate_is_recorded(judging):
    """One call answers the whole list, so the answer has to say which pair it
    is about -- every other candidate keeps its own cosine band."""
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(1), candidate_side(2, image_id="img_third")),
        client=judge, settings=judging,
    )

    assert result.candidate == 1
    assert result.neighbours_read == 2


async def test_a_candidate_number_that_does_not_exist_is_a_gap(judging):
    """Not an exception, and not a silently dropped verdict: the finding is real
    and the pair it points at is not, so the row says so."""
    judge = FakeJudge(body_for(answer(candidate=99)))
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered
    assert result.candidate is None
    assert any("not one of the 1 it was shown" in gap for gap in result.gaps)


async def test_a_missing_decision_field_is_named(judging):
    """Only the ones the model was asked for. A derived field is never absent,
    and reporting it here would blame `scene_verdict` for something it answered."""
    judge = FakeJudge(body_for({"candidate": 1, "reason": "something"}))
    result = await judge_upload(found(), client=judge, settings=judging)

    named = " ".join(result.gaps)
    assert "pair" in named and "fraud" in named
    assert "progress" not in named, "progress is derived, not asked"


# --- the answer that costs nothing ------------------------------------------------


async def test_a_byte_identical_candidate_is_answered_without_a_call(judging):
    """`image_id` is a hash of the bytes. A candidate carrying the upload's own
    id is not similar to it -- it IS it, filed against a second visit. There is
    no judgement to make and nothing a model could add."""
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True)),
        client=judge, settings=judging,
    )

    assert judge.calls == [], "no call was opened"
    assert result.answered
    assert result.by_identity is True
    assert result.cost_usd == 0.0
    assert result.usage.total_tokens == 0
    assert result.get("pair") == "same_photo"
    assert result.get("fraud_kind") == "reused_photograph"


async def test_the_identity_answer_names_both_accounts(judging):
    """The finding is not that two files match. It is that one photograph is
    filed against two different dealers, and the sentence has to say so."""
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True)),
        client=FakeJudge(), settings=judging,
    )

    assert "33107" in result.get("pair_reason")
    assert "40219" in result.get("pair_reason")
    assert result.get("fraud") == "fraud"


async def test_one_account_filing_it_twice_is_suspected_not_fraud(judging):
    """A picture filed twice against one account on one day is a filing
    duplicate. The same picture on two accounts is the finding."""
    result = await judge_upload(
        found(candidate_side(
            image_id="img_upload", same_image=True, same_dealer=True,
            dealer_id="40219", days_apart=0, distance_m=0.0,
        )),
        client=FakeJudge(), settings=judging,
    )

    assert result.get("fraud") == "suspected"


async def test_the_worst_duplicate_is_the_one_named(judging):
    """Several identical candidates: the one on a different account leads."""
    result = await judge_upload(
        found(
            candidate_side(1, image_id="img_upload", same_image=True, same_dealer=True),
            candidate_side(2, image_id="img_upload", same_image=True, same_dealer=False),
        ),
        client=FakeJudge(), settings=judging,
    )

    assert result.candidate == 2


async def test_identity_beats_the_ceiling(judging):
    """A finding that costs nothing must not be refused by a cost ceiling."""
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True)),
        max_cost=0.0000001, client=FakeJudge(), settings=judging,
    )

    assert result.answered
    assert result.by_identity is True


# --- the ways it declines ---------------------------------------------------------


async def test_the_layer_switched_off_answers_nothing(monkeypatch, judging):
    monkeypatch.setattr(judging, "judge_enabled", False, raising=False)
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)

    assert result.answered is False
    assert "JUDGE_ENABLED" in result.unavailable


async def test_nothing_to_judge_is_not_a_verdict_of_different(judging):
    """A model asked about an empty list would produce a confident answer about
    it, and `different` would read as a finding rather than as no evidence."""
    judge = FakeJudge()
    result = await judge_upload(found(*[], upload=upload_side()), client=judge, settings=judging)
    # `found()` defaults to one candidate; ask with a genuinely empty list.
    empty = CandidateSet(upload=upload_side(), candidates=[])
    result = await judge_upload(empty, client=judge, settings=judging)

    assert result.answered is False
    assert "nothing to judge" in result.unavailable


async def test_an_unusable_upload_is_refused_rather_than_judged(judging):
    """The quality gate acts at ingest and at /match. This was the one place it
    observed and did nothing, so an unreadable photograph still cost a verdict."""
    judge = FakeJudge()
    result = await judge_upload(
        found(upload=upload_side(fields=scene(image_usable=False))),
        client=judge, settings=judging,
    )

    assert judge.calls == []
    assert result.answered is False
    assert "nothing in the picture to read" in result.unavailable


async def test_no_questionnaire_anywhere_is_refused(judging):
    """With the pictures gone, the questionnaires are the whole of the evidence.
    Nothing on file means nothing to judge, not a cheap `different`."""
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(fields={}), upload=upload_side(fields={})),
        client=judge, settings=judging,
    )

    assert judge.calls == []
    assert result.answered is False


async def test_the_ceiling_refuses_before_anything_is_sent(judging):
    judge = FakeJudge()
    result = await judge_upload(found(), max_cost=0.0000001, client=judge, settings=judging)

    assert judge.calls == []
    assert result.answered is False
    assert "ceiling" in result.unavailable


async def test_a_gemini_failure_leaves_the_band_standing(judging):
    """`answered: false` is a first-class outcome. The cosine happened and the
    band was computed; losing the judgement must not lose them."""
    judge = FakeJudge(error=GeminiAPIError("503 from 'fake-judge'", status_code=503))
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered is False
    assert "503" in result.unavailable

    comparison = Comparison(
        left_url=UPLOAD, right_url=OTHER, similarity=0.94,
        verdict="same_place", band="same_place",
    )
    apply_judgement(comparison, result)
    assert comparison.verdict == "same_place"
    assert comparison.decided_by == "thresholds"


async def test_a_judge_call_that_failed_is_marked_failed(judging):
    judge = FakeJudge(error=GeminiAPIError("500 from 'fake-judge'", status_code=500))
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.failed is True
    assert result.rate_limited_s is None


async def test_a_429_carries_its_wait(judging):
    judge = FakeJudge(error=GeminiAPIError("429 slow down", status_code=429))
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.failed is True
    assert result.rate_limited_s == 60.0


async def test_a_declined_judgement_is_not_a_failure(judging):
    judge = FakeJudge()
    result = await judge_upload(
        found(upload=upload_side(fields=scene(image_usable=False))),
        client=judge, settings=judging,
    )

    assert result.answered is False
    assert result.failed is False
    assert result.rate_limited_s is None


async def test_a_billed_failure_is_reported_as_billed(judging):
    """A refused call is often a billed call, and reporting it as free would make
    the failures look like the cheap outcome."""
    error = GeminiAPIError("blocked", status_code=400)
    error.usage = {"promptTokenCount": 8600, "candidatesTokenCount": 0}
    judge = FakeJudge(error=error)
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered is False
    assert result.usage.vision_input_tokens == 8600
    assert result.cost_usd > 0


# --- truncation and salvage --------------------------------------------------------


async def test_a_truncated_answer_is_salvaged(judging):
    """`propertyOrdering` puts the decisions before the sentence, so an answer
    cut off inside `reason` still carries the whole fraud block. What is lost is
    the sentence, and the row says which fields were never written rather than
    letting the blanks read as answered."""
    # Cut off part-way through `reason`, which is written last.
    cut = json.dumps(answer())[:-30]
    judge = FakeJudge(body_for(cut, finish="MAX_TOKENS"))

    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered is True
    assert result.truncated is True
    assert result.get("pair") == "same_photo"
    assert result.get("fraud") == "fraud"
    assert result.get("fraud_kind") == "reused_photograph"
    assert any("cut off by the output cap" in gap for gap in result.gaps)


async def test_a_hotter_retry_is_only_for_truncation(judging):
    """A 503 asked again at 0.5 is a 503. Only a repetition loop is worth a
    second call, and everything else is final."""
    judge = FakeJudge(
        error=GeminiAPIError("503 unavailable", status_code=503),
        retry_temperatures=[0.5],
    )
    result = await judge_upload(found(), client=judge, settings=judging)

    assert result.answered is False
    assert len(judge.calls) == 1


async def test_a_second_schema_rejection_still_reaches_the_salvage(judging):
    """The `maxItems` retry used to be unguarded: a second 400 escaped `judge()`
    entirely and skipped the salvage, turning one recoverable schema complaint
    into a lost verdict."""
    judge = FakeJudge(
        errors=[
            GeminiAPIError("bad schema", status_code=400),
            GeminiAPIError("bad schema again", status_code=400),
        ]
    )
    result = await judge_upload(found(), client=judge, settings=judging)

    # Reported as unavailable, not raised out of `judge_upload`.
    assert result.answered is False
    assert "schema" in result.unavailable


# --- the price ---------------------------------------------------------------------


def test_the_worst_case_scales_with_the_candidate_count(judging):
    one = worst_case_cost(judging, candidates=1)
    twenty = worst_case_cost(judging, candidates=20)

    assert one < twenty
    # Twenty candidates is nineteen more questionnaires, not nineteen more calls.
    assert twenty < one * 8


def test_one_batched_verdict_beats_the_calls_it_replaced(judging):
    """The measured shape: fifteen per-pair calls at ~3,900 in and ~650 out each,
    against one call at ~8,700 in and 60 out."""
    batched = worst_case_cost(judging, candidates=20)

    from app.core.costing import Usage
    per_pair = Usage(
        vision_input_tokens=3900 * 15, vision_output_tokens=650 * 15, estimated=True
    ).cost_usd(judging)

    assert batched < per_pair


# --- one pair, for the interactive screen -------------------------------------------


async def test_judge_pair_is_a_batch_of_one(judging, monkeypatch):
    """`POST /compare` and the watcher must not disagree about what a verdict is,
    so there is no second code path for the interactive case."""
    judge = FakeJudge()

    class Scenes:
        def get_many(self, ids):
            return {"img_upload": scene(), "img_other": scene()}

    comparison = Comparison(
        left_url=UPLOAD, right_url=OTHER, similarity=0.94, verdict="same_place",
        band="same_place", left_image_id="img_upload", right_image_id="img_other",
        left_visit_date="2025-08-01", right_visit_date="2025-07-11",
        left_dealer_id="40219", right_dealer_id="33107",
        distance_m=41000.0, days_apart=21, visits_read=True,
    )
    result = await judge_pair(
        comparison, client=judge, settings=judging, scene_store=Scenes()
    )

    assert result.answered
    assert result.neighbours_read == 1
    assert judge.inline_images == []
    assert "CANDIDATE [1]" in judge.text


async def test_judge_pair_answers_an_identical_pair_free(judging):
    """The same short-circuit on the manual screen. Two links, one photograph."""
    class Scenes:
        def get_many(self, ids):
            return {"img_same": scene()}

    judge = FakeJudge()
    comparison = Comparison(
        left_url=UPLOAD, right_url=OTHER, similarity=1.0, verdict="same_photo",
        band="same_photo", left_image_id="img_same", right_image_id="img_same",
        left_dealer_id="40219", right_dealer_id="33107", visits_read=True,
    )
    result = await judge_pair(
        comparison, client=judge, settings=judging, scene_store=Scenes()
    )

    assert judge.calls == []
    assert result.by_identity is True
    assert result.cost_usd == 0.0


# --- the refusal that is written in code, not asked of the model -------------------


async def test_no_structural_calculation_is_ever_claimed(judging):
    """A refusal generated by the thing being refused is not a refusal."""
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)

    assert result.structural_basis == STRUCTURAL_CALCULATION_BASIS
    assert result.to_dict()["structural_basis"] == STRUCTURAL_CALCULATION_BASIS


def test_an_unanswered_judgement_still_serialises_lists_as_lists():
    """A `None` in a list column is a 500 at serialisation time, or an empty chip
    on a screen. Neither is what "the layer did not run" should look like."""
    blank = Judgement(answered=False, unavailable="off").to_dict()

    assert blank["fraud_reasons"] == []
    assert blank["structural_observations"] == []
    assert blank["safety_observations"] == []
    assert blank["candidate"] is None
    assert blank["by_identity"] is False


# --- no building work in the picture is a finding ----------------------------------
#
# `SUSPECT_WITHOUT_CONSTRUCTION`. An IHB OWNER is one house going up; a visit
# photograph filed against one with no construction in it does not show what the
# visit says it shows. Measured before it was built: 14.6% of IHB photographs read
# no construction, against 82.5% of every other kind -- which is why the rule is
# only defensible inside the IHB scope.


def _brief_reading(**fields):
    from app.core.candidates import Candidate, CandidateSet
    from app.core.judgement import build_brief

    from app.config import get_settings

    return build_brief(
        CandidateSet(
            upload=Candidate(index=0, source_url="s3://up.jpg", image_id="img-up",
                             dealer_id="D1", fields=dict(fields)),
            candidates=[Candidate(index=1, source_url="s3://c.jpg", image_id="img-c",
                                  similarity=0.80, dealer_id="D1", fields={})],
        ),
        get_settings(),
    )


def _on():
    from app.config import get_settings

    return get_settings().model_copy(update={"suspect_without_construction": True})


def _off():
    from app.config import get_settings

    return get_settings().model_copy(update={"suspect_without_construction": False})


def test_no_construction_raises_the_pair_to_suspected():
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "close", "fraud": "no_evidence", "fraud_confidence": 0.0,
              "reason": "Nothing here says fraud."}
    gaps = _raise_without_construction(
        answer, _brief_reading(construction_present=False,
                              primary_subject="dealer_shop_interior"), _on()
    )

    assert answer["fraud"] == "suspected"
    assert answer["fraud_kind"] == "staged_or_unrelated"
    assert answer["fraud_confidence"] == 0.5
    # The reason names the reading a reviewer can go and check.
    assert "no building work" in answer["reason"]
    assert "dealer_shop_interior" in answer["reason"]
    # The model's clean sentence no longer describes the call on the row.
    assert "The model said (overruled): Nothing here says fraud." in answer["reason"]
    # A finding, not an absence -- so it does not land in `gaps`.
    assert gaps == []


def test_construction_seen_changes_nothing():
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "close", "fraud": "no_evidence", "fraud_confidence": 0.0}
    assert _raise_without_construction(
        answer, _brief_reading(construction_present=True), _on()
    ) == []
    assert answer["fraud"] == "no_evidence"
    assert "fraud_kind" not in answer


def test_a_missing_reading_is_not_a_negative_one():
    """40 of the 332 stored verdicts have no questionnaire on the upload. Flagging
    those would make "we did not look" indistinguishable from "we looked and there
    was nothing there"."""
    from app.core.judgement import _raise_without_construction

    for fields in ({"construction_present": None}, {}):
        answer = {"pair": "close", "fraud": "no_evidence", "fraud_confidence": 0.0}
        gaps = _raise_without_construction(answer, _brief_reading(**fields), _on())

        assert answer["fraud"] == "no_evidence", fields
        # Said out loud rather than silently skipped.
        assert gaps and "never read" in gaps[0] or "did not answer" in gaps[0]


def test_it_only_ever_raises():
    """A `fraud` the model reached on its own stands, with the kind it gave -- this
    is a floor under the call, not a replacement for it."""
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "same_photo", "fraud": "fraud", "fraud_kind": "reused_photograph",
              "fraud_confidence": 0.95}
    _raise_without_construction(
        answer, _brief_reading(construction_present=False), _on()
    )

    assert answer["fraud"] == "fraud"
    assert answer["fraud_kind"] == "reused_photograph"
    assert answer["fraud_confidence"] == 0.95


def test_an_existing_suspected_keeps_its_kind():
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "close", "fraud": "suspected", "fraud_kind": "wrong_time",
              "fraud_confidence": 0.7}
    _raise_without_construction(
        answer, _brief_reading(construction_present=False), _on()
    )

    assert answer["fraud"] == "suspected"
    assert answer["fraud_kind"] == "wrong_time"
    assert answer["fraud_confidence"] == 0.7


def test_the_rule_can_be_switched_off():
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "close", "fraud": "no_evidence", "fraud_confidence": 0.0}
    assert _raise_without_construction(
        answer, _brief_reading(construction_present=False), _off()
    ) == []
    assert answer["fraud"] == "no_evidence"


# --- the stored reason: cut whole, and an overruled sentence says so ---------------
#
# Job 75: a plain `[:300]` cut the model's sentence at "2026-10-", and the sentence
# a guard had just overruled read on the screen as though it were the finding.


def test_a_long_reason_is_cut_at_a_sentence_end_and_says_it_was_cut():
    from app.core.judgement import _clip_reason

    text = "The house and the stair match the visit. It was seen on 2026-10-14 from the gate"
    out = _clip_reason(text, 50)
    assert out == "The house and the stair match the visit. …"
    assert len(out) <= 50


def test_a_sentence_end_that_keeps_too_little_is_not_used():
    """"Candidate no. 3 shows ..." must not become "Candidate no. …": a sentence end
    is taken only when it keeps at least half the room, else the cut is at a word."""
    from app.core.judgement import _clip_reason

    out = _clip_reason("Candidate no. 3 shows the same blue door and the same stair", 40)
    assert out == "Candidate no. 3 shows the same blue…"
    assert len(out) <= 40


def test_with_no_sentence_end_it_cuts_at_a_word():
    from app.core.judgement import _clip_reason

    out = _clip_reason("one two three four five six seven", 16)
    assert out == "one two three…"
    assert len(out) <= 16


def test_a_reason_that_fits_is_left_alone():
    from app.core.judgement import _clip_reason

    assert _clip_reason("Short. Fine.", 300) == "Short. Fine."
    assert _clip_reason("", 300) == ""


def test_a_flag_reason_is_cut_at_a_sentence_not_mid_word():
    """`fraud_reasons` keeps 120 characters a reason; the reason is up to 300. A raised
    flag's row on stage (2026-10-26) read "... Candidate 1 is 20.2 metr"."""
    from app.core.verdict_model import merge

    reason = ("It lines up with a photo of the same view filed on another account. "
              "The model said (overruled): Candidate 1 is 20.2 metres away and 5 days apart "
              "from the upload, both logged by the same field user.")
    row = merge({"reason": reason, "fraud": "suspected", "fraud_kind": "wrong_place"}, {})

    assert row["fraud_reasons"] == [
        "It lines up with a photo of the same view filed on another account. …"]
    assert row["pair_reason"] == reason, "the 300-character column keeps it whole"


def _long_model_sentence():
    """Long enough that a 300-character cut lands inside it, dated throughout."""
    return " ".join(
        f"Visit {n} shows the same blue door and the same stair on 2026-10-{n:02d}."
        for n in range(1, 12)
    )


def test_an_overruled_model_sentence_is_labelled_and_never_cut_mid_date():
    import re

    from app.core.judgement import _spare_same_dealer

    answer = {"pair": "same_photo", "fraud": "fraud", "fraud_kind": "reused_photograph",
              "fraud_confidence": 0.9, "reason": _long_model_sentence()}
    named = Candidate(index=1, source_url="s3://c.jpg", image_id="img-c",
                      similarity=0.96, same_dealer=True, dealer_id="D1")

    _spare_same_dealer(answer, named, _brief_reading())

    reason = answer["reason"]
    assert reason.startswith("Candidate 1 is another photograph of this same dealer")
    assert "The model said (overruled): Visit 1 shows" in reason
    assert len(reason) <= 300 and reason.endswith("…")
    # Every date that is shown is whole.
    assert not re.search(r"\d{4}-\d{2}-(?!\d{2})", reason)


def test_a_struck_call_labels_the_model_sentence_overruled():
    from app.core.judgement import _strike_unaccepted

    answer = {"fraud": "suspected", "fraud_kind": "wrong_time", "fraud_confidence": 0.6,
              "reason": "The dates do not line up."}
    _strike_unaccepted(answer, {"rules": []}, [])

    assert answer["fraud"] == "no_evidence"
    assert answer["reason"] == ("No rule in force takes the model's call. "
                                "The model said (overruled): The dates do not line up.")


def test_a_flag_a_rule_only_raised_keeps_the_models_sentence_unlabelled():
    """The model flagged it on its own and the rule agreed: nothing was overruled."""
    from app.core.judgement import _raise_without_construction

    answer = {"pair": "close", "fraud": "suspected", "fraud_kind": "wrong_time",
              "fraud_confidence": 0.7, "reason": "The dates do not line up."}
    _raise_without_construction(answer, _brief_reading(construction_present=False), _on())

    assert "(overruled)" not in answer["reason"]
    assert answer["reason"].endswith("The dates do not line up.")


def test_a_struck_call_a_rule_raises_again_quotes_the_model_and_is_not_overruled():
    """The review's chain: the model says suspected, no rule takes that call so it is
    struck, then `no_building_work` raises it back to suspected. The reason used to
    quote the strike's own sentence as "The model said (overruled): ..."; the final
    call agrees with the model's, so nothing was overruled, and the words quoted
    must be the model's own."""
    from app.core.judgement import apply_rules

    answer = {"candidate": 1, "pair": "close", "fraud": "suspected", "fraud_kind": "wrong_time",
              "fraud_confidence": 0.6, "reason": "The dates do not line up with the visit."}
    apply_rules(answer, _brief_reading(construction_present=False,
                                       primary_subject="dealer_shop_interior"), settings=_on())

    reason = answer["reason"]
    assert answer["fraud"] == "suspected"
    assert reason.startswith("The questionnaire read no building work")
    assert "No rule in force takes" not in reason
    assert "(overruled)" not in reason
    assert reason.endswith("The dates do not line up with the visit.")


def test_a_struck_call_that_stays_struck_is_labelled_with_the_models_own_words():
    from app.core.judgement import apply_rules

    answer = {"candidate": 1, "pair": "close", "fraud": "suspected", "fraud_kind": "wrong_time",
              "fraud_confidence": 0.6, "reason": "The dates do not line up with the visit."}
    apply_rules(answer, _brief_reading(construction_present=True), settings=_on())

    assert answer["fraud"] == "no_evidence"
    assert answer["reason"] == ("No rule in force takes the model's call. The model said "
                                "(overruled): The dates do not line up with the visit.")


def test_a_pair_word_the_number_corrects_is_not_an_overruled_call():
    """Only the pair word changed and the fraud call stands, so the model's sentence
    is not marked overruled."""
    from app.core.judgement import _bound_identity

    answer = {"candidate": 1, "pair": "same_photo", "fraud": "suspected",
              "fraud_kind": "wrong_time", "fraud_confidence": 0.6,
              "reason": "Taken on a different day from the visit."}
    named = Candidate(index=1, source_url="s3://c.jpg", image_id="img-c", similarity=0.5,
                      dealer_id="D2")

    _bound_identity(answer, named, _brief_reading())

    assert answer["pair"] != "same_photo" and answer["fraud"] == "suspected"
    assert answer["reason"].startswith("These are not one photograph filed twice")
    assert "(overruled)" not in answer["reason"]
    assert answer["reason"].endswith("Taken on a different day from the visit.")


# --- one dealer: resemblance is expected, difference is the finding ----------------
#
# A dealer's visits photograph one house. Looking like the dealer's other photos
# is the visit working; looking like none of them, by image AND by scene, is the
# flag. Across two accounts nothing changed: that is still reuse.


def _elsewhere(**overrides):
    """A questionnaire that shares almost nothing with `scene()`."""
    row = {
        "primary_subject": "dealer_shop_interior",
        "construction_present": False,
        "work_activity": "no_workers",
        "people_count": 0,
        "people_activity": "none",
        "equipment_present": [],
        "materials_present": ["paint"],
        "steel_visible": False,
        "image_quality": "blurry",
        "shop_name_text": "Sharma Electricals",
        "description": "A shop counter.",
    }
    row.update(overrides)
    return row


def _same_dealer(index=1, image_id="img_other", **overrides):
    return candidate_side(
        index, image_id,
        same_dealer=True, dealer_id="40219", distance_m=overrides.pop("distance_m", 12.0),
        buckets=["same_dealer"], **overrides,
    )


NOTHING_WRONG = answer(candidate=None, pair="different", fraud="no_evidence",
                       fraud_confidence=0.1, fraud_kind=None, reason="Nothing here says fraud.")


async def test_resembling_the_same_dealer_is_not_reuse(judging):
    from app.core.verdict_model import flags_for

    result = await judge_upload(
        found(_same_dealer(similarity=0.96, fields=scene())), client=FakeJudge(), settings=judging
    )

    assert result.get("pair") == "same_place"
    assert result.get("fraud") == "no_evidence"
    assert result.flagged is False
    assert "too_similar" not in [flag["key"] for flag in flags_for(result.fields)]
    assert result.get("dealer_match") == "matches"
    assert any("same dealer" in gap for gap in result.gaps)


async def test_an_unreadable_account_is_not_spared(judging):
    """None is "could not tell", not "the same dealer"."""
    result = await judge_upload(
        found(candidate_side(same_dealer=None)), client=FakeJudge(), settings=judging
    )

    assert result.get("pair") == "same_photo"
    assert result.get("fraud_kind") == "reused_photograph"


async def test_the_identical_file_on_one_dealer_is_still_flagged(judging):
    from app.core.verdict_model import flags_for

    result = await judge_upload(
        found(_same_dealer(image_id="img_upload", same_image=True)),
        client=FakeJudge(), settings=judging,
    )

    assert result.get("fraud") == "suspected"
    assert "too_similar" in [flag["key"] for flag in flags_for(result.fields)]


def _gemini_says(monkeypatch, word, reason="", compared=(1,), **spent):
    """Install a building check that answers `word`, and count the times it is asked."""
    from app.core.same_building import SameBuilding

    asked = []

    async def ask(brief, settings=None, client=None):
        asked.append(brief)
        return SameBuilding(answer=word, reason=reason, photos=len(compared),
                            compared=list(compared), model="fake", **spent)

    monkeypatch.setattr("app.core.same_building.ask", ask)
    return asked


async def test_gemini_saying_different_building_is_suspected(judging, monkeypatch):
    from app.core.verdict_model import flags_for

    asked = _gemini_says(monkeypatch, "different",
                         "The new photo shows a shop front; the earlier one a two-storey house.",
                         compared=(2,), prompt_tokens=1000, output_tokens=40)
    shown = _same_dealer(2, image_id="img_third", similarity=0.60, fields=scene())
    result = await judge_upload(
        found(_same_dealer(1, similarity=0.91, fields=scene()), shown),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert len(asked) == 1
    assert result.facts["gemini_same_building"] == "different"
    assert [one["id"] for one in result.rules] == ["different_building"]
    assert result.get("dealer_match") == "too_different"
    assert result.get("fraud") == "suspected"
    assert result.get("fraud_kind") == "wrong_place"
    assert result.get("fraud_confidence") == 0.5
    # Filed against the photo Gemini was shown, so the verdict lands on a real pair.
    assert result.candidate == 2
    assert result.get("pair_reason").startswith("Gemini set it beside this account's 1 most recent")
    assert "two-storey house" in result.get("pair_reason")
    assert "too_different" in [flag["key"] for flag in flags_for(result.fields)]
    # The numbers are still reported; they decided nothing.
    assert result.get("dealer_similarity") == 0.91
    # And the photo it was shown is on the row, dated, for the screen to draw.
    assert result.get("dealer_compared") == [
        f"{str(shown.visit_date or '')[:10] or '?'} {shown.source_url}"]
    # And its call is on the bill.
    expected = (1000 * judging.price_vision_input_per_m + 40 * judging.price_vision_output_per_m) / 1e6
    assert result.cost_usd >= expected
    assert result.usage.vision_input_tokens >= 1000


async def test_unlike_every_dealer_photo_is_not_enough_any_more(judging, monkeypatch):
    """The two numbers caught 0 of 7 different buildings on the bench. Gemini decides."""
    _gemini_says(monkeypatch, "same", "Same red-brick house with the blue door.")
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("dealer_match") == "matches"
    assert result.get("fraud") == "no_evidence"
    assert result.get("dealer_similarity") == 0.52


async def test_gemini_unsure_flags_nothing(judging, monkeypatch):
    _gemini_says(monkeypatch, "unsure", "Only a face is in the new photo.")
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("fraud") == "no_evidence"
    assert result.rules == []


async def test_gemini_is_not_asked_when_the_rule_is_off(judging, monkeypatch):
    import copy

    from app.core.verdict_rules import STARTING_RULE_SET, rule

    off = copy.deepcopy(STARTING_RULE_SET)
    rule(off, "different_building")["enabled"] = False
    monkeypatch.setattr("app.core.judgement.active_rule_set", lambda settings=None: (off, 7, ""))
    asked = _gemini_says(monkeypatch, "different")
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert asked == []
    assert result.get("fraud") == "no_evidence"


async def test_a_settled_copy_never_asks_gemini(judging, monkeypatch):
    asked = _gemini_says(monkeypatch, "different")
    result = await judge_upload(
        found(_same_dealer(image_id="img_upload", same_image=True)),
        client=FakeJudge(), settings=judging,
    )

    assert asked == []
    assert result.by_identity


async def test_a_building_check_that_failed_is_said_and_flags_nothing(judging, monkeypatch):
    from app.core.same_building import SameBuilding

    async def ask(brief, settings=None, client=None):
        return SameBuilding(answer="unsure", error="the photo could not be fetched: 404")

    monkeypatch.setattr("app.core.same_building.ask", ask)
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("fraud") == "no_evidence"
    assert any("building check did not answer" in gap for gap in result.gaps)


async def test_one_matching_dealer_photo_clears_it(judging):
    result = await judge_upload(
        found(
            _same_dealer(1, similarity=0.52, fields=_elsewhere()),
            _same_dealer(2, image_id="img_third", similarity=0.88, fields=scene()),
        ),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("dealer_match") == "matches"
    assert result.get("fraud") == "no_evidence"
    assert result.get("dealer_photos") == 2


async def test_a_low_cosine_alone_is_not_too_different(judging):
    """The face moves the cosine. The scene has to disagree as well."""
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=scene())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("dealer_match") == "matches"
    assert result.get("fraud") == "no_evidence"


async def test_other_dealers_photos_never_count_as_the_dealers(judging):
    result = await judge_upload(
        found(candidate_side(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("dealer_match") == "no_earlier_photograph"
    assert result.get("fraud") == "no_evidence"


async def test_a_fraud_call_of_the_models_own_keeps_its_kind(judging, judge_other_on):
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(answer(pair="different", fraud="fraud",
                                         fraud_kind="wrong_time", fraud_confidence=0.8,
                                         reason="The burned-in date reads March."))),
        settings=judging,
    )

    assert result.get("fraud") == "fraud"
    assert result.get("fraud_kind") == "wrong_time"
    assert result.get("fraud_confidence") == 0.8
    assert "The burned-in date reads March." in result.get("pair_reason")


async def test_the_dealer_bars_at_zero_switch_the_flag_off(judging, monkeypatch):
    monkeypatch.setattr(judging, "dealer_mismatch_similarity", 0.0, raising=False)
    asked = _gemini_says(monkeypatch, "different")
    result = await judge_upload(
        found(_same_dealer(similarity=0.52, fields=_elsewhere())),
        client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging,
    )

    assert result.get("dealer_match") == "matches"
    assert result.get("fraud") == "no_evidence"
    assert asked == []


async def test_the_pair_carries_its_scene_comparison_beside_the_cosine(judging):
    result = await judge_upload(
        found(candidate_side(fields=scene(construction_stage="structural_frame"))),
        client=FakeJudge(), settings=judging,
    )

    assert 0.0 < result.get("scene_agreement") < 1.0
    assert result.get("scene_differences") == ["construction_stage"]


def test_a_flag_the_rules_carry_points_at_the_photo_the_leading_rule_read():
    """Stage, 2026-11-27 (f109c0af): a photo of a screen showing another account's
    photo, 0.83 alike. The model named the field user's own unrelated photo for
    `photographed_off_a_screen`; no rule takes that call, so it was struck, and
    `shared_between_accounts` flagged it -- but the verdict stayed on the model's
    pick, so the window showed a 0.65 photo beside a reason about another one."""
    from app.config import get_settings
    from app.core.candidates import Candidate, CandidateSet
    from app.core.judgement import apply_rules, build_brief

    brief = build_brief(
        CandidateSet(
            upload=Candidate(index=0, source_url="s3://up.jpg", image_id="img-up",
                             dealer_id="D1", fields={"construction_present": False,
                                                     "primary_subject": "other"}),
            candidates=[
                Candidate(index=1, source_url="s3://own.jpg", image_id="img-own",
                          similarity=0.65, dealer_id="D0", same_dealer=False,
                          same_user=True, fields={}),
                Candidate(index=2, source_url="s3://theirs.jpg", image_id="img-theirs",
                          similarity=0.83, dealer_id="D9", same_dealer=False,
                          same_user=False, near_copy="same_view", distance_m=517000.0,
                          fields={}),
            ],
        ),
        get_settings(),
    )
    answer = {"candidate": 1, "pair": "close", "fraud": "suspected",
              "fraud_kind": "photographed_off_a_screen", "fraud_confidence": 0.6,
              "reason": "Candidate 1 is also a photo of a screen."}

    _notes, fired, _facts, _dealer = apply_rules(answer, brief, settings=_on())

    assert "shared_between_accounts" in {one["id"] for one in fired}
    assert answer["fraud"] == "suspected"
    assert answer["reason"].startswith("It lines up with a photo of the same view")
    assert answer["candidate"] == 2


def test_a_flag_the_model_made_and_a_rule_took_keeps_the_models_photo():
    """The model's own call stands, so the photo it named stays the pair."""
    from app.core.judgement import apply_rules

    answer = {"candidate": 1, "pair": "close", "fraud": "suspected", "fraud_kind": "wrong_time",
              "fraud_confidence": 0.6, "reason": "The dates do not line up with the visit."}
    apply_rules(answer, _brief_reading(construction_present=False,
                                       primary_subject="dealer_shop_interior"), settings=_on())

    assert answer["candidate"] == 1


def test_a_photo_of_a_screen_is_suspected_with_nothing_to_compare_it_with():
    """Stage, 2026-11-27 (img-7f80d200): a photo of a screen whose original is not on
    file. The questionnaire and the model both read a screen; no rule took it, so it
    passed. 20 of 4,674 verdicts on stage read a screen, and nearly all are one."""
    from app.core.judgement import apply_rules

    answer = {"candidate": 1, "pair": "close", "fraud": "suspected",
              "fraud_kind": "photographed_off_a_screen", "fraud_confidence": 0.6,
              "reason": "The upload looks rephotographed."}
    _notes, fired, _facts, _dealer = apply_rules(
        answer, _brief_reading(construction_present=True, rephotograph_suspected=True),
        settings=_on())

    assert "photographed_off_a_screen" in {one["id"] for one in fired}
    assert answer["fraud"] == "suspected"
    assert answer["fraud_kind"] == "photographed_off_a_screen"
    assert answer["reason"].startswith("It is a photo of a screen or a print")

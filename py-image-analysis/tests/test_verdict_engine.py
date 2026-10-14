"""The rule engine in the verdict path: which rule decided, and what the row says."""
import copy
import json

import pytest

from app.config import get_settings
from app.core import judgement as judgement_module
from app.core.candidates import CandidateSet
from app.core.gemini_client import GeminiAPIError
from app.core.judgement import judge_upload
from app.core.verdict_rules import STARTING_RULE_SET, rule

from tests.test_judgement import FakeJudge, answer, body_for, candidate_side, found, upload_side

COPY_RULES = ("same_file_other_account", "edited_copy_other_account",
              "own_photo_repeated", "edited_copy_own_photo")
CLEAN = dict(candidate=None, pair="different", fraud="no_evidence", fraud_kind="none",
             fraud_confidence=0.1, reason="Nothing here says so.")


@pytest.fixture(autouse=True)
def judging(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "judge_enabled", True, raising=False)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key", raising=False)
    return settings


@pytest.fixture
def live(monkeypatch):
    """Put a rule set in force, as a published version would."""

    def install(rule_set, version=7, gap=""):
        monkeypatch.setattr(judgement_module, "active_rule_set",
                            lambda settings=None: (rule_set, version, gap))

    return install


@pytest.fixture
def ai_shaped(monkeypatch):
    """An AI-shaped upload, under rules with the parked AI rule switched back on."""
    monkeypatch.setattr(judgement_module, "_ai_shape", lambda *_: True)
    rules = copy.deepcopy(STARTING_RULE_SET)
    rule(rules, "ai_picture_shape")["enabled"] = True
    monkeypatch.setattr(judgement_module, "active_rule_set",
                        lambda settings=None: (rules, None, ""))


def _changed(**by_rule):
    """The starting rules with some rules' fields replaced."""
    rules = copy.deepcopy(STARTING_RULE_SET)
    for rule_id, fields in by_rule.items():
        rule(rules, rule_id).update(fields)
    return rules


def _ids(result):
    return [one["id"] for one in result.rules]


def _alone():
    """An upload with nothing at all to set it against."""
    return CandidateSet(upload=upload_side(), candidates=[])


# --- certain copies settle without the judge ---------------------------------


async def test_the_starting_rules_settle_an_identical_file_without_the_judge(judging):
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True)),
        client=judge, settings=judging,
    )
    assert judge.calls == []
    assert _ids(result)[0] == "same_file_other_account"
    assert result.get("fraud") == "fraud" and result.by_identity is True
    assert result.facts["same_file_other_account"] is True
    assert result.rule_version is None


async def test_an_edited_copy_of_an_own_photo_is_suspected_and_says_which_rule(judging):
    judge = FakeJudge()
    copy_ = candidate_side(near_copy="same_frame", frame_points=412, frame_agreement=0.93,
                           same_dealer=True)
    result = await judge_upload(found(copy_), client=judge, settings=judging)
    assert judge.calls == []
    assert _ids(result) == ["edited_copy_own_photo"]
    assert result.get("fraud") == "suspected" and result.by_pixels is True


async def test_a_copy_rules_outcome_is_the_one_the_rule_set_gives_it(judging, live):
    live(_changed(own_photo_repeated={"outcome": "fraud"}))
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True, same_dealer=True)),
        client=FakeJudge(), settings=judging,
    )
    assert result.get("fraud") == "fraud" and result.rule_version == 7


async def test_with_every_copy_rule_off_the_judge_is_asked(judging, live):
    live(_changed(**{rule_id: {"enabled": False} for rule_id in COPY_RULES}))
    judge = FakeJudge()
    result = await judge_upload(
        found(candidate_side(image_id="img_upload", same_image=True)),
        client=judge, settings=judging,
    )
    assert len(judge.calls) == 1
    assert result.by_identity is False
    assert _ids(result) == ["judge_reused"] and result.get("fraud") == "fraud"


# --- the judge's call has to be accepted by a rule ---------------------------


async def test_a_judge_call_the_rule_accepts_stands(judging):
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)
    assert _ids(result) == ["judge_reused"]
    assert result.get("fraud") == "fraud" and result.get("pair") == "same_photo"


async def test_a_judge_call_under_the_bar_is_struck_and_no_rule_fires(judging):
    result = await judge_upload(found(candidate_side(similarity=0.85)),
                                client=FakeJudge(), settings=judging)
    assert result.get("fraud") == "no_evidence"
    assert "judge_reused" not in _ids(result)


async def test_the_bar_is_the_rules_own_number(judging, live):
    reused = rule(STARTING_RULE_SET, "judge_reused")["when"]
    stricter = copy.deepcopy(reused)
    stricter[1]["value"] = 0.99
    live(_changed(judge_reused={"when": stricter}))
    struck = await judge_upload(found(candidate_side(similarity=0.95)),
                                client=FakeJudge(), settings=judging)
    assert struck.get("fraud") == "no_evidence"

    looser = copy.deepcopy(reused)
    looser[1]["value"] = 0.80
    live(_changed(judge_reused={"when": looser}))
    kept = await judge_upload(found(candidate_side(similarity=0.85)),
                              client=FakeJudge(), settings=judging)
    assert kept.get("fraud") == "fraud" and "judge_reused" in _ids(kept)


async def test_judge_reused_without_its_bar_or_account_test_accepts_the_judges_call(judging, live):
    live(_changed(judge_reused={"when": [{"fact": "judge_says_reused", "op": "is", "value": True}]}))
    result = await judge_upload(found(candidate_side(similarity=0.5, same_dealer=True)),
                                client=FakeJudge(), settings=judging)
    assert result.get("fraud") == "fraud" and _ids(result) == ["judge_reused"]


async def test_with_the_judge_rule_off_its_call_is_struck_and_the_row_says_why(judging, live):
    live(_changed(judge_other={"enabled": False}))
    said = answer(candidate=1, pair="close", fraud="suspected", fraud_kind="wrong_time",
                  reason="Candidate 1 was filed the same hour 41 km away.")
    result = await judge_upload(found(), client=FakeJudge(body_for(said)), settings=judging)
    assert result.get("fraud") == "no_evidence" and _ids(result) == []
    assert any("no rule" in gap for gap in result.gaps)


async def test_the_judges_other_findings_are_struck_under_the_starting_rules(judging):
    """`judge_other` ships switched off, so a "wrong time" call is struck and says why."""
    said = answer(candidate=1, pair="close", fraud="suspected", fraud_kind="wrong_time",
                  reason="Candidate 1 was filed the same hour 41 km away.")
    result = await judge_upload(found(), client=FakeJudge(body_for(said)), settings=judging)
    assert result.get("fraud") == "no_evidence" and _ids(result) == []
    assert any("no rule" in gap for gap in result.gaps)


async def test_switched_back_on_the_judges_other_findings_stand(judging, live):
    live(_changed(judge_other={"enabled": True}))
    said = answer(candidate=1, pair="close", fraud="suspected", fraud_kind="wrong_time",
                  reason="Candidate 1 was filed the same hour 41 km away.")
    result = await judge_upload(found(), client=FakeJudge(body_for(said)), settings=judging)
    assert result.get("fraud") == "suspected" and _ids(result) == ["judge_other"]


# --- rules that raise a clean verdict ----------------------------------------


async def test_the_ai_shape_rule_raises_a_clean_verdict(judging, ai_shaped):
    result = await judge_upload(found(), client=FakeJudge(body_for(answer(**CLEAN))),
                                settings=judging)
    assert _ids(result) == ["ai_picture_shape"]
    assert result.get("fraud") == "suspected"
    assert result.get("pair_reason").startswith("The picture has the shape an AI image tool writes")
    assert result.facts["ai_shape"] is True


async def test_a_second_view_on_another_account_is_shared_between_accounts(judging):
    view = candidate_side(near_copy="same_view", frame_points=140, frame_agreement=0.55,
                          same_dealer=False, similarity=0.7)
    result = await judge_upload(found(view), client=FakeJudge(body_for(answer(**CLEAN))),
                                settings=judging)
    assert _ids(result) == ["shared_between_accounts"]
    assert result.get("fraud") == "suspected" and result.candidate == 1


async def test_a_rule_that_only_raises_never_lowers_a_fraud_call(judging, ai_shaped):
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)
    assert result.get("fraud") == "fraud"
    assert _ids(result) == ["judge_reused", "ai_picture_shape"]


async def test_under_the_starting_rules_the_ai_check_is_parked(judging, monkeypatch):
    """Parked 2026-10-14: the rule is off, so the tamper row is not even read."""
    asked = []
    monkeypatch.setattr(judgement_module, "_ai_shape", lambda *_: asked.append(1) or True)
    result = await judge_upload(found(), client=FakeJudge(body_for(answer(**CLEAN))),
                                settings=judging)
    assert asked == [] and result.facts["ai_shape"] is False
    assert result.get("fraud") == "no_evidence" and _ids(result) == []


# --- when the judge cannot be asked ------------------------------------------


async def test_photo_only_rules_run_when_there_is_nothing_to_compare(judging, ai_shaped):
    judge = FakeJudge()
    result = await judge_upload(_alone(), client=judge, settings=judging)
    assert judge.calls == []
    assert result.answered and result.model == "rules"
    assert _ids(result) == ["ai_picture_shape", "nothing_to_compare"]
    assert result.get("fraud") == "suspected"
    assert any("was not asked" in gap for gap in result.gaps)


async def test_nothing_fired_and_no_judge_is_still_unavailable(judging):
    result = await judge_upload(_alone(), client=FakeJudge(), settings=judging)
    assert not result.answered and "nothing to judge" in result.unavailable
    assert _ids(result) == ["nothing_to_compare"]
    assert result.facts["photos_compared"] == 0


async def test_a_judge_that_fails_still_leaves_the_photo_only_rules(judging, ai_shaped):
    judge = FakeJudge(error=GeminiAPIError("Gemini API returned 503", status_code=503))
    result = await judge_upload(found(), client=judge, settings=judging)
    assert result.answered and result.model == "rules"
    assert result.get("fraud") == "suspected" and "ai_picture_shape" in _ids(result)


async def test_with_layer_three_switched_off_no_rule_is_read(judging, monkeypatch, ai_shaped):
    monkeypatch.setattr(judging, "judge_enabled", False, raising=False)
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)
    assert not result.answered and result.rules == []


# --- the rule set in force, and the log --------------------------------------


async def test_an_unreadable_rule_store_falls_back_and_says_so_outside_the_prompt(judging, live):
    live(STARTING_RULE_SET, version=None,
         gap="the stored verdict rules could not be read, so the starting rules were used")
    judge = FakeJudge()
    result = await judge_upload(found(), client=judge, settings=judging)
    assert any("starting rules were used" in gap for gap in result.gaps)
    assert "starting rules" not in json.dumps(judge.calls[0][1])
    assert result.get("fraud") == "fraud"


class _Log:
    def __init__(self, fail=False):
        self.rows = []
        self.fail = fail

    def save(self, row):
        if self.fail:
            raise RuntimeError("the record database went away")
        self.rows.append(row)


async def test_the_verdict_is_logged_with_its_facts_and_rules(judging, monkeypatch):
    log = _Log()
    monkeypatch.setattr("app.core.record_db.record_db_enabled", lambda *_: True)
    monkeypatch.setattr("app.core.verdict_record.get_verdict_record_store", lambda: log)
    await judge_upload(found(), client=FakeJudge(), settings=judging)
    assert len(log.rows) == 1
    row = log.rows[0]
    assert row["verdict"] == "fraud" and row["top_rule"] == "judge_reused"
    assert row["decided_by"] == "judge" and row["image_id"] == "img_upload"
    assert json.loads(row["facts"])["judge_says_reused"] is True


async def test_a_failed_log_write_does_not_fail_the_verdict(judging, monkeypatch):
    monkeypatch.setattr("app.core.record_db.record_db_enabled", lambda *_: True)
    monkeypatch.setattr("app.core.verdict_record.get_verdict_record_store", lambda: _Log(fail=True))
    result = await judge_upload(found(), client=FakeJudge(), settings=judging)
    assert result.answered and result.get("fraud") == "fraud"


async def test_the_response_carries_the_rules_and_their_version(judging, live):
    live(STARTING_RULE_SET, version=4)
    body = (await judge_upload(found(), client=FakeJudge(), settings=judging)).to_dict()
    assert body["rule_version"] == 4
    assert body["rules"][0]["id"] == "judge_reused" and body["rules"][0]["family"] == "reupload"


async def test_the_rules_that_flagged_are_named_for_the_queue_sentence(judging, ai_shaped):
    from app.core.judgement import flagging_rules

    result = await judge_upload(_alone(), client=FakeJudge(), settings=judging)
    # The note never flags, so it is not named.
    assert flagging_rules(result) == "AI tool's picture shape"
    assert flagging_rules(None) == ""


async def test_a_row_never_carries_the_unlike_flag_when_the_rule_did_not_fire(judging, live):
    """An edited minimum the account does not meet: no raise, and no flag either."""
    from app.core.verdict_model import flags_for

    from tests.test_judgement import NOTHING_WRONG, _elsewhere, _same_dealer

    when = copy.deepcopy(rule(STARTING_RULE_SET, "different_building")["when"])
    when[0]["value"] = 3
    live(_changed(different_building={"when": when}))
    result = await judge_upload(found(_same_dealer(similarity=0.52, fields=_elsewhere())),
                                client=FakeJudge(body_for(NOTHING_WRONG)), settings=judging)
    assert result.get("fraud") == "no_evidence" and "different_building" not in _ids(result)
    assert "too_different" not in [flag["key"] for flag in flags_for(result.fields)]

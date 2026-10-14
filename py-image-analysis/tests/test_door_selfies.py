"""Until the rule set's `selfie_pass_until`, the front door lets a selfie through."""
from datetime import date

import pytest

from app.core import intake_model
from app.core.verdict_rules import STARTING_RULE_SET

SELFIE = {"selfie_framing": "selfie", "shows_construction": True, "legibility": "clear",
          "frame_has_content": True}


@pytest.fixture
def rules(monkeypatch):
    def install(until):
        held = {**STARTING_RULE_SET, "settings": {**STARTING_RULE_SET["settings"], "selfie_pass_until": until}}
        monkeypatch.setattr("app.core.verdict_rule_store.active_rule_set",
                            lambda settings=None: (held, None, ""))
    return install


def test_on_and_before_the_last_day_a_selfie_passes(rules):
    rules("2026-10-15")
    assert intake_model.selfies_let_through(date(2026, 10, 14)) is True
    assert intake_model.selfies_let_through(date(2026, 10, 15)) is True


def test_after_the_last_day_a_selfie_is_sent_back_again(rules, monkeypatch):
    rules("2026-10-15")
    assert intake_model.selfies_let_through(date(2026, 10, 16)) is False
    monkeypatch.setattr(intake_model, "_today", lambda: date(2026, 10, 16))
    assert "selfie" in [one["rule"] for one in intake_model.reasons_for(SELFIE)]


def test_inside_the_window_the_door_does_not_name_it(rules, monkeypatch):
    rules("2026-10-15")
    monkeypatch.setattr(intake_model, "_today", lambda: date(2026, 10, 14))
    assert "selfie" not in [one["rule"] for one in intake_model.reasons_for(SELFIE)]


@pytest.mark.parametrize("until", ["", None, "not a date"])
def test_blank_or_broken_means_selfies_are_sent_back(rules, until):
    rules(until)
    assert intake_model.selfies_let_through(date(2026, 10, 1)) is False


async def test_the_verdict_flags_a_selfie_the_door_let_through(monkeypatch):
    from app.config import get_settings
    from app.core import judgement as judgement_module
    from app.core.judgement import judge_upload
    from tests.test_judgement import FakeJudge, answer, body_for, found

    settings = get_settings()
    monkeypatch.setattr(settings, "judge_enabled", True, raising=False)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key", raising=False)
    monkeypatch.setattr(judgement_module, "_door_selfie", lambda *_: True)
    clean = answer(candidate=None, pair="different", fraud="no_evidence", fraud_kind="none",
                   fraud_confidence=0.1, reason="Nothing here says so.")
    result = await judge_upload(found(), client=FakeJudge(body_for(clean)), settings=settings)
    assert [one["id"] for one in result.rules] == ["selfie_let_through"]
    assert result.get("fraud") == "suspected" and result.facts["door_selfie"] is True

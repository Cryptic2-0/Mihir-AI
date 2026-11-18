"""The Anthropic key, the Haiku defaults, and the refusal to start without a key.

The model calls move from Gemini to Claude Haiku 5.5. Embeddings stay on Gemini,
so `gemini_api_key` is still required; `anthropic_api_key` is required only when
some step's model is a `claude-*` one -- and then a blank key stops `Settings`
from constructing, the same contract the Gemini key has. No fallback to Gemini.
"""
import pytest

from app.config import Settings
from app.core.judgement import judge_enabled

HAIKU = "claude-haiku-5-5"
GEMINI = "gemini-2.5-flash"

# Every step that sends generateContent, by the setting that names its model.
STEP_MODEL_FIELDS = (
    "gemini_vision_model",
    "gemini_intake_model",
    "gemini_upright_model",
    "judge_model",
    "same_building_model",
    "forecast_model",
    "stage_prompt_model",
    "takeoff_model",
)


def all_gemini(**extra):
    """Every step's model set to a Gemini one, and the Anthropic key blank."""
    fields = {name: GEMINI for name in STEP_MODEL_FIELDS}
    fields["anthropic_api_key"] = ""
    fields.update(extra)
    return fields


def test_claude_model_without_key_refuses_to_start():
    with pytest.raises(ValueError, match="py-image-analysis.v1.anthropicApiKey"):
        Settings(gemini_vision_model=HAIKU, anthropic_api_key="")


def test_claude_model_with_key_starts():
    s = Settings(gemini_vision_model=HAIKU, anthropic_api_key="k")
    assert HAIKU in s.claude_models_in_use()


def test_gemini_models_need_no_anthropic_key():
    s = Settings(**all_gemini())
    assert s.claude_models_in_use() == []


def test_anthropic_key_env_alias(monkeypatch):
    # conftest sets ANTHROPIC_API_KEY, which is the first alias and would win.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_KEY", "abc")
    assert Settings().anthropic_api_key == "abc"


def test_anthropic_api_key_env_name(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "xyz")
    assert Settings().anthropic_api_key == "xyz"


def test_defaults_are_haiku():
    s = Settings()
    assert s.gemini_vision_model == HAIKU
    assert s.gemini_upright_model == HAIKU


def test_claude_price_and_image_defaults():
    s = Settings()
    assert s.price_claude_input_per_m == 0.10
    assert s.price_claude_output_per_m == 0.50
    assert s.claude_image_max_px == 1024


def test_blank_step_models_follow_the_vision_model():
    """Intake, judge, same-building, forecast, stage-prompt and take-off are blank
    by default and resolve through the fall-backs, so a Haiku vision model puts
    all of them on Haiku."""
    s = Settings(gemini_vision_model=HAIKU, gemini_upright_model=GEMINI,
                 anthropic_api_key="k")
    assert s.claude_models_in_use() == [HAIKU] * 7


def test_each_step_is_checked_on_its_own():
    """One Claude step among Gemini ones is enough to need the key."""
    for name in STEP_MODEL_FIELDS:
        fields = all_gemini(**{name: HAIKU})
        with pytest.raises(ValueError, match="py-image-analysis.v1.anthropicApiKey"):
            Settings(**fields)
        s = Settings(**{**fields, "anthropic_api_key": "k"})
        assert s.claude_models_in_use() == [HAIKU], name


def test_fallback_chains_match_the_steps():
    """A blank step model resolves the way the step's own client resolves it:
    same-building, forecast and stage-prompt go through the judge's model."""
    s = Settings(**all_gemini(judge_model=HAIKU, same_building_model="",
                              forecast_model="", stage_prompt_model="",
                              anthropic_api_key="k"))
    assert s.claude_models_in_use() == [HAIKU] * 4  # judge + the three that follow it


def test_tamper_model_counts_only_when_the_check_is_on():
    off = Settings(**all_gemini(gemini_tamper_model=HAIKU, tamper_check_enabled=False))
    assert off.claude_models_in_use() == []

    with pytest.raises(ValueError, match="py-image-analysis.v1.anthropicApiKey"):
        Settings(**all_gemini(gemini_tamper_model=HAIKU, tamper_check_enabled=True))
    on = Settings(**all_gemini(gemini_tamper_model=HAIKU, tamper_check_enabled=True,
                               anthropic_api_key="k"))
    assert on.claude_models_in_use() == [HAIKU]


def test_judge_enabled_reads_the_judge_models_key():
    # model_construct skips the validator, which would refuse the first case.
    claude_no_key = Settings.model_construct(
        judge_enabled=True, judge_model=HAIKU, anthropic_api_key="", gemini_api_key="g"
    )
    assert judge_enabled(claude_no_key) is False

    claude_with_key = Settings.model_construct(
        judge_enabled=True, judge_model=HAIKU, anthropic_api_key="k", gemini_api_key=""
    )
    assert judge_enabled(claude_with_key) is True

    gemini_judge = Settings.model_construct(
        judge_enabled=True, judge_model=GEMINI, anthropic_api_key="", gemini_api_key="g"
    )
    assert judge_enabled(gemini_judge) is True

    gemini_no_key = Settings.model_construct(
        judge_enabled=True, judge_model=GEMINI, anthropic_api_key="k", gemini_api_key=""
    )
    assert judge_enabled(gemini_no_key) is False

    switched_off = Settings.model_construct(
        judge_enabled=False, judge_model=HAIKU, anthropic_api_key="k", gemini_api_key="g"
    )
    assert judge_enabled(switched_off) is False


def test_blank_judge_model_follows_the_vision_model_for_the_key():
    s = Settings.model_construct(
        judge_enabled=True, judge_model="", gemini_vision_model=HAIKU,
        anthropic_api_key="", gemini_api_key="g",
    )
    assert judge_enabled(s) is False

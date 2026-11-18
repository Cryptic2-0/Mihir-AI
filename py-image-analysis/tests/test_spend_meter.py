"""The spend meter: what each Gemini call is priced at, and that it never breaks one."""
import pytest

from app.config import get_settings
from app.core import spend_meter
from app.core.costing import IMAGE_EMBED_TOKENS


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "meter.jsonl"
    monkeypatch.setenv(spend_meter.PATH_ENV, str(path))
    return path


@pytest.fixture
def settings():
    return get_settings().model_copy(update={
        "price_vision_input_per_m": 0.30, "price_vision_output_per_m": 2.50,
        "price_embed_per_m": 0.45, "price_tamper_input_per_m": 0.25,
        "price_tamper_output_per_m": 1.50, "gemini_tamper_model": "tamper-model",
        "price_claude_input_per_m": 0.10, "price_claude_output_per_m": 0.50,
    })


def test_embed_is_counted_at_the_flat_token_figure(log, settings):
    spend_meter.record_call(settings, "gemini-embedding-2", "embedContent", {"embedding": {}})
    (call,) = spend_meter.read_calls(log)
    assert call["in"] == IMAGE_EMBED_TOKENS
    assert call["usd"] == pytest.approx(IMAGE_EMBED_TOKENS * 0.45 / 1e6)


def test_generate_prices_thoughts_at_the_output_rate(log, settings):
    usage = {"promptTokenCount": 1000, "candidatesTokenCount": 100, "thoughtsTokenCount": 400}
    spend_meter.record_call(settings, "gemini-2.5-flash", "generateContent", {"usageMetadata": usage})
    (call,) = spend_meter.read_calls(log)
    assert call["out"] == 500
    assert call["usd"] == pytest.approx((1000 * 0.30 + 500 * 2.50) / 1e6)


def test_tamper_model_uses_its_own_rates(log, settings):
    usage = {"promptTokenCount": 1000, "candidatesTokenCount": 100}
    spend_meter.record_call(settings, "tamper-model", "generateContent", {"usageMetadata": usage})
    (call,) = spend_meter.read_calls(log)
    assert call["usd"] == pytest.approx((1000 * 0.25 + 100 * 1.50) / 1e6)


def test_calls_accumulate_and_a_bad_line_is_skipped(log, settings):
    spend_meter.record_call(settings, "m", "generateContent", {"usageMetadata": {"promptTokenCount": 10}})
    with open(log, "a") as handle:
        handle.write("not json\n")
    spend_meter.record_call(settings, "m", "generateContent", {"usageMetadata": {"promptTokenCount": 10}})
    assert len(spend_meter.read_calls(log)) == 2


def test_an_unwritable_log_never_raises(tmp_path, monkeypatch, settings):
    monkeypatch.setenv(spend_meter.PATH_ENV, str(tmp_path / "no" / "such" / "dir" / "m.jsonl"))
    spend_meter.record_call(settings, "m", "generateContent", {})


def test_off_under_pytest_unless_a_path_is_named(monkeypatch, settings):
    monkeypatch.delenv(spend_meter.PATH_ENV, raising=False)
    assert spend_meter.meter_path() is None


MILLION_EACH = {"promptTokenCount": 1_000_000, "candidatesTokenCount": 1_000_000}


def test_price_call_claude(settings):
    priced = spend_meter.price_call(settings, "claude-haiku-5-5", "generateContent", MILLION_EACH)
    assert priced["usd"] == pytest.approx(0.60)
    assert (priced["in"], priced["out"]) == (1_000_000, 1_000_000)


def test_price_call_gemini_unchanged(settings):
    priced = spend_meter.price_call(settings, "gemini-2.5-flash", "generateContent", MILLION_EACH)
    assert priced["usd"] == pytest.approx(2.80)


def test_a_claude_call_is_recorded_at_the_claude_rates(log, settings):
    usage = {"promptTokenCount": 2000, "candidatesTokenCount": 300, "thoughtsTokenCount": 0,
             "provider": "anthropic"}
    spend_meter.record_call(settings, "claude-haiku-5-5", "generateContent", {"usageMetadata": usage})
    (call,) = spend_meter.read_calls(log)
    assert call["model"] == "claude-haiku-5-5"
    assert call["usd"] == pytest.approx((2000 * 0.10 + 300 * 0.50) / 1e6)

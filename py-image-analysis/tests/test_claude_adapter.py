"""The adapter that turns a Gemini-shaped payload into a Messages API call.

Every model client in the app builds a `generateContent` payload and reads a
Gemini-shaped body back. `app.core.claude_adapter` sits between that and the
Anthropic SDK, so these tests pin both translations: the request a payload
becomes (schema, thinking, token cap, image blocks) and the body a reply becomes
(text, finish reason, usage), plus the errors that must still look like the
Gemini client's own. No network: `generate` gets a fake client whose
`messages.create` returns a message or raises.
"""
import base64
import io
import ssl
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from PIL import Image

from app.core import claude_adapter as adapter
from app.core.gemini_client import GeminiAPIError

HAIKU = "claude-haiku-5-5"
KEY = "sk-ant-SECRET-KEY-VALUE"
JSON_ONLY = "Answer with the JSON object only, no prose and no code fence."
REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def settings(**extra):
    fields = dict(anthropic_api_key=KEY, claude_image_max_px=1024,
                  gemini_max_retries=3, gemini_timeout_seconds=60.0,
                  ssl_verify=True, ssl_ca_bundle=None)
    fields.update(extra)
    return SimpleNamespace(**fields)


def message(text="{}", stop_reason="end_turn", content=None, **usage):
    """What `messages.create` returns, as far as the adapter reads it."""
    counts = dict(input_tokens=10, output_tokens=5,
                  cache_read_input_tokens=0, cache_creation_input_tokens=0)
    counts.update(usage)
    blocks = content if content is not None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=blocks, stop_reason=stop_reason,
                           usage=SimpleNamespace(**counts))


class FakeClient:
    """A stand-in for `AsyncAnthropic`: records the call, returns or raises."""

    def __init__(self, reply=None, error=None):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self._reply, self._error = reply, error

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._reply if self._reply is not None else message()


def status_error(cls, status, text="boom"):
    return cls(text, response=httpx.Response(status, request=REQUEST), body=None)


def encoded(image: Image.Image, fmt: str, **save) -> str:
    buf = io.BytesIO()
    image.save(buf, fmt, **save)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def inline(data: str, mime="image/png") -> dict:
    return {"inlineData": {"mimeType": mime, "data": data}}


def decode(block: dict) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))


def payload(parts=None, **config):
    return {"contents": [{"parts": parts or [{"text": "hello"}]}], "generationConfig": config}


def nullable_object(count: int) -> dict:
    return {"type": "OBJECT",
            "properties": {f"f{i}": {"type": "STRING", "nullable": True} for i in range(count)}}


# ----------------------------------------------------------------- schema ----
def test_schema_nullable_becomes_anyof():
    gemini = {"type": "OBJECT",
              "properties": {"a": {"type": "STRING", "enum": ["x"], "nullable": True}},
              "required": ["a"], "propertyOrdering": ["a"]}
    assert adapter.to_json_schema(gemini) == {
        "type": "object",
        "properties": {"a": {"anyOf": [{"type": "string", "enum": ["x"]}, {"type": "null"}]}},
        "required": ["a"],
        "additionalProperties": False,
    }


def test_schema_drops_gemini_keywords():
    gemini = {"type": "OBJECT", "propertyOrdering": ["xs"],
              "properties": {"xs": {"type": "ARRAY", "maxItems": 3, "minItems": 1,
                                    "items": {"type": "STRING", "maxLength": 40, "format": "date-time",
                                              "nullable": True}}}}
    flat = str(adapter.to_json_schema(gemini))
    for word in ("maxItems", "maxLength", "propertyOrdering", "minItems", "nullable", "format"):
        assert word not in flat


def test_nullable_keeps_description_on_the_union():
    out = adapter.to_json_schema({"type": "STRING", "description": "why", "nullable": True})
    assert out == {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "why"}


def test_union_count_counts_anyof_after_translation():
    assert adapter.union_count(nullable_object(3)) == 3
    assert adapter.union_count(adapter.to_json_schema(nullable_object(3))) == 3
    assert adapter.union_count({"type": "OBJECT", "properties": {"a": {"type": "STRING"}}}) == 0
    assert adapter.MAX_UNIONS == 16


# ---------------------------------------------------------------- request ----
def test_request_has_no_thinking_no_temperature():
    built = adapter.build_request(HAIKU, payload(
        temperature=0, thinkingConfig={"thinkingBudget": 1024}, topP=0.9, topK=40), settings())
    assert built["model"] == HAIKU
    assert built["thinking"] == {"type": "disabled"}
    assert built["output_config"]["effort"] == "low"
    for key in ("temperature", "top_p", "top_k"):
        assert key not in built


def test_max_tokens_scaled():
    assert adapter.build_request(HAIKU, payload(maxOutputTokens=1000), settings())["max_tokens"] == 1500
    assert adapter.build_request(HAIKU, payload(maxOutputTokens=50), settings())["max_tokens"] == 256
    assert adapter.build_request(HAIKU, payload(), settings())["max_tokens"] == 6144   # 4096 default


def test_schema_goes_out_as_json_schema_format():
    schema = nullable_object(2)
    built = adapter.build_request(HAIKU, payload(responseSchema=schema,
                                                 responseMimeType="application/json"), settings())
    assert built["output_config"]["format"] == {"type": "json_schema",
                                                "schema": adapter.to_json_schema(schema)}
    assert built["messages"][-1]["content"][-1]["text"] != JSON_ONLY


def test_over_16_unions_falls_back_to_plain_json():
    built = adapter.build_request(HAIKU, payload(responseSchema=nullable_object(20)), settings())
    assert "format" not in built["output_config"]
    assert built["output_config"]["effort"] == "low"
    assert built["messages"][-1]["content"][-1] == {"type": "text", "text": JSON_ONLY}


def test_exactly_16_unions_still_uses_the_schema():
    built = adapter.build_request(HAIKU, payload(responseSchema=nullable_object(16)), settings())
    assert built["output_config"]["format"]["type"] == "json_schema"


def test_no_schema_sends_no_format():
    built = adapter.build_request(HAIKU, payload(responseMimeType="application/json"), settings())
    assert "format" not in built["output_config"]
    assert built["messages"][-1]["content"] == [{"type": "text", "text": "hello"}]


def test_system_instruction_becomes_system():
    body = payload()
    body["systemInstruction"] = {"parts": [{"text": "You judge photos."}, {"text": "Be brief."}]}
    assert adapter.build_request(HAIKU, body, settings())["system"] == "You judge photos.\nBe brief."
    snake = payload()
    snake["system_instruction"] = {"parts": [{"text": "Snake case too."}]}
    assert adapter.build_request(HAIKU, snake, settings())["system"] == "Snake case too."
    assert "system" not in adapter.build_request(HAIKU, payload(), settings())


def test_roles_and_part_order():
    img = encoded(Image.new("RGB", (40, 30), "red"), "JPEG")
    body = {"contents": [
        {"role": "user", "parts": [{"text": "first"}, inline(img, "image/jpeg"), {"text": "last"}]},
        {"role": "model", "parts": [{"text": "answer"}]},
        {"parts": [{"text": "again"}]},
    ]}
    messages = adapter.build_request(HAIKU, body, settings())["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert [b["type"] for b in messages[0]["content"]] == ["text", "image", "text"]
    assert [b.get("text") for b in messages[0]["content"] if b["type"] == "text"] == ["first", "last"]


def test_snake_case_inline_data_is_read():
    img = encoded(Image.new("RGB", (40, 30), "red"), "JPEG")
    body = {"contents": [{"parts": [{"inline_data": {"mime_type": "image/jpeg", "data": img}}]}]}
    block = adapter.build_request(HAIKU, body, settings())["messages"][0]["content"][0]
    assert block["type"] == "image"


def test_image_is_shrunk_to_the_setting():
    img = encoded(Image.new("RGB", (800, 400), "blue"), "JPEG")
    built = adapter.build_request(HAIKU, payload([inline(img, "image/jpeg")]), settings(claude_image_max_px=200))
    assert max(decode(built["messages"][0]["content"][0]).size) == 200


# ------------------------------------------------------------------ images ----
def test_image_block_trusts_bytes_not_label():
    jpeg = Image.new("RGB", (64, 48), "green")
    data = encoded(jpeg, "JPEG")
    block = adapter.image_block(inline(data, "image/png"), 1024)
    assert block["type"] == "image"
    assert block["source"]["type"] == "base64"
    assert block["source"]["media_type"] == "image/jpeg"
    assert block["source"]["data"] == data   # small and already JPEG: sent as filed

    big = Image.new("RGBA", (2000, 1500), (10, 20, 30, 128))
    shrunk = adapter.image_block(inline(encoded(big, "PNG"), "image/png"), 1024)
    assert shrunk["source"]["media_type"] == "image/jpeg"
    out = decode(shrunk)
    assert out.format == "JPEG" and out.mode == "RGB"
    assert max(out.size) == 1024

    cmyk = Image.new("CMYK", (80, 60), (0, 128, 128, 0))
    converted = adapter.image_block(inline(encoded(cmyk, "JPEG"), "image/jpeg"), 1024)
    assert converted["source"]["media_type"] == "image/jpeg"
    out = decode(converted)
    assert out.format == "JPEG" and out.mode == "RGB"


def test_small_png_without_alpha_is_sent_as_filed():
    data = encoded(Image.new("RGB", (32, 32), "white"), "PNG")
    block = adapter.image_block(inline(data, "image/jpeg"), 1024)
    assert block["source"] == {"type": "base64", "media_type": "image/png", "data": data}


def test_png_with_alpha_or_palette_is_re_encoded():
    rgba = adapter.image_block(inline(encoded(Image.new("RGBA", (32, 32), (1, 2, 3, 0)), "PNG")), 1024)
    assert rgba["source"]["media_type"] == "image/jpeg"
    palette = Image.new("RGB", (32, 32), "red").convert("P")
    assert adapter.image_block(inline(encoded(palette, "PNG")), 1024)["source"]["media_type"] == "image/jpeg"
    keyed = Image.new("RGB", (32, 32), "red")
    keyed_data = encoded(keyed, "PNG", transparency=(255, 0, 0))
    assert adapter.image_block(inline(keyed_data), 1024)["source"]["media_type"] == "image/jpeg"


def test_unlisted_format_becomes_jpeg():
    block = adapter.image_block(inline(encoded(Image.new("RGB", (32, 32), "red"), "BMP"), "image/bmp"), 1024)
    assert block["source"]["media_type"] == "image/jpeg"
    assert decode(block).format == "JPEG"


def test_truncated_jpeg_is_still_read():
    full = io.BytesIO()
    Image.effect_noise((400, 400), 90).convert("RGB").save(full, "JPEG", quality=95)
    cut = full.getvalue()[: len(full.getvalue()) * 3 // 4]
    block = adapter.image_block(inline(base64.b64encode(cut).decode("ascii"), "image/jpeg"), 200)
    assert max(decode(block).size) == 200
    from PIL import ImageFile
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False   # the allowance does not leak


def _noise_file(fmt: str, size=(300, 200)) -> bytes:
    """A small RGB photograph that does not compress to nothing, as filed bytes."""
    buf = io.BytesIO()
    Image.effect_noise(size, 90).convert("RGB").save(buf, fmt, **({"quality": 95} if fmt == "JPEG" else {}))
    return buf.getvalue()


def _assert_loads_whole(block: dict) -> Image.Image:
    """The block's image decodes end to end with Pillow's truncation allowance off."""
    from PIL import ImageFile
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    out = decode(block)
    out.load()   # raises OSError "image file is truncated" on a cut file
    return out


def test_truncated_small_jpeg_is_re_encoded_not_sent_as_filed():
    whole = _noise_file("JPEG")
    cut = whole[: len(whole) * 3 // 4]
    cut_b64 = base64.b64encode(cut).decode("ascii")
    block = adapter.image_block(inline(cut_b64, "image/jpeg"), 1024)
    assert block["source"]["media_type"] == "image/jpeg"
    assert block["source"]["data"] != cut_b64   # not the damaged file
    out = _assert_loads_whole(block)
    assert out.format == "JPEG" and out.mode == "RGB" and out.size == (300, 200)


def test_truncated_small_png_is_re_encoded_not_sent_as_filed():
    whole = _noise_file("PNG")
    cut_b64 = base64.b64encode(whole[: len(whole) * 3 // 4]).decode("ascii")
    block = adapter.image_block(inline(cut_b64, "image/png"), 1024)
    assert block["source"]["media_type"] == "image/jpeg"
    out = _assert_loads_whole(block)
    assert out.format == "JPEG" and out.size == (300, 200)


def test_small_jpeg_missing_only_its_end_marker_is_re_encoded():
    whole = _noise_file("JPEG")
    assert whole.endswith(b"\xff\xd9")
    clipped_b64 = base64.b64encode(whole[:-2]).decode("ascii")
    block = adapter.image_block(inline(clipped_b64, "image/jpeg"), 1024)
    assert block["source"]["data"] != clipped_b64
    assert _assert_loads_whole(block).format == "JPEG"


def test_intact_small_jpeg_is_still_sent_as_filed():
    whole = _noise_file("JPEG")
    data = base64.b64encode(whole).decode("ascii")
    block = adapter.image_block(inline(data, "image/jpeg"), 1024)
    assert block["source"] == {"type": "base64", "media_type": "image/jpeg", "data": data}
    # Zero padding after the end marker is still an intact file.
    padded = base64.b64encode(whole + b"\x00\x00").decode("ascii")
    assert adapter.image_block(inline(padded, "image/jpeg"), 1024)["source"]["data"] == padded
    from PIL import ImageFile
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False   # the strict check puts the switch back


def test_unreadable_image_is_a_gemini_api_error():
    junk = base64.b64encode(b"not an image at all").decode("ascii")
    with pytest.raises(GeminiAPIError) as caught:
        adapter.image_block(inline(junk), 1024)
    assert caught.value.status_code == 400


# ------------------------------------------------------------------- reply ----
def test_stop_reasons_map():
    assert adapter.to_gemini_body(message(stop_reason="end_turn"))["candidates"][0]["finishReason"] == "STOP"
    assert adapter.to_gemini_body(message(stop_reason="stop_sequence"))["candidates"][0]["finishReason"] == "STOP"
    assert adapter.to_gemini_body(message(stop_reason="max_tokens"))["candidates"][0]["finishReason"] == "MAX_TOKENS"
    assert adapter.to_gemini_body(message(stop_reason="pause_turn"))["candidates"][0]["finishReason"] == "OTHER"
    assert adapter.to_gemini_body(message(stop_reason=None))["candidates"][0]["finishReason"] == "OTHER"
    refused = adapter.to_gemini_body(message(stop_reason="refusal", content=[]))
    candidate = refused["candidates"][0]
    assert candidate["finishReason"] == "SAFETY"
    assert candidate["content"]["parts"][0]["text"] == ""


def test_body_shape_and_usage():
    body = adapter.to_gemini_body(message(
        content=[SimpleNamespace(type="text", text="he"), SimpleNamespace(type="thinking", thinking="..."),
                 SimpleNamespace(type="text", text="llo")],
        input_tokens=100, output_tokens=7, cache_read_input_tokens=20, cache_creation_input_tokens=3))
    candidate = body["candidates"][0]
    assert candidate["content"] == {"role": "model", "parts": [{"text": "hello"}]}
    assert body["usageMetadata"] == {"promptTokenCount": 123, "candidatesTokenCount": 7,
                                     "thoughtsTokenCount": 0, "totalTokenCount": 130,
                                     "provider": "anthropic"}


def test_usage_treats_none_counts_as_zero():
    body = adapter.to_gemini_body(message(input_tokens=10, output_tokens=2,
                                          cache_read_input_tokens=None, cache_creation_input_tokens=None))
    assert body["usageMetadata"]["promptTokenCount"] == 10
    assert body["usageMetadata"]["totalTokenCount"] == 12


# ---------------------------------------------------------------- generate ----
async def test_generate_returns_a_gemini_body():
    fake = FakeClient(message('{"a": 1}'))
    body = await adapter.generate(HAIKU, payload(responseMimeType="application/json"), settings(), client=fake)
    assert body["candidates"][0]["content"]["parts"][0]["text"] == '{"a": 1}'
    assert body["usageMetadata"]["provider"] == "anthropic"
    assert fake.calls[0]["model"] == HAIKU
    assert fake.calls[0]["thinking"] == {"type": "disabled"}


async def test_fences_stripped_for_json():
    fenced = '```json\n{"a":1}\n```'
    fake = FakeClient(message(fenced))
    body = await adapter.generate(HAIKU, payload(responseMimeType="application/json"), settings(), client=fake)
    assert body["candidates"][0]["content"]["parts"][0]["text"] == '{"a":1}'
    bare = FakeClient(message("```\n{\"a\":1}\n```"))
    body = await adapter.generate(HAIKU, payload(responseMimeType="application/json"), settings(), client=bare)
    assert body["candidates"][0]["content"]["parts"][0]["text"] == '{"a":1}'


async def test_fences_kept_when_not_json():
    fenced = "```python\nprint(1)\n```"
    body = await adapter.generate(HAIKU, payload(), settings(), client=FakeClient(message(fenced)))
    assert body["candidates"][0]["content"]["parts"][0]["text"] == fenced


@pytest.mark.parametrize("cls,status", [(anthropic.RateLimitError, 429),
                                        (anthropic.APIStatusError, 529),
                                        (anthropic.InternalServerError, 500),
                                        (anthropic.BadRequestError, 400)])
async def test_status_errors_map_to_gemini_api_error(cls, status):
    fake = FakeClient(error=status_error(cls, status, "slow down"))
    with pytest.raises(GeminiAPIError) as caught:
        await adapter.generate(HAIKU, payload(), settings(), client=fake)
    assert caught.value.status_code == status
    assert str(status) in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


async def test_connection_error_has_no_status():
    fake = FakeClient(error=anthropic.APIConnectionError(request=REQUEST))
    with pytest.raises(GeminiAPIError) as caught:
        await adapter.generate(HAIKU, payload(), settings(), client=fake)
    assert caught.value.status_code is None
    assert "APIConnectionError" in str(caught.value)
    timed_out = FakeClient(error=anthropic.APITimeoutError(request=REQUEST))
    with pytest.raises(GeminiAPIError) as caught:
        await adapter.generate(HAIKU, payload(), settings(), client=timed_out)
    assert caught.value.status_code is None


async def test_error_message_never_carries_the_key():
    leaky = status_error(anthropic.APIStatusError, 401, f"invalid x-api-key {KEY}")
    with pytest.raises(GeminiAPIError) as caught:
        await adapter.generate(HAIKU, payload(), settings(), client=FakeClient(error=leaky))
    assert KEY not in str(caught.value)
    assert caught.value.status_code == 401


async def test_error_message_is_the_apis_own_words():
    error = anthropic.BadRequestError("Error code: 400 - {...}", response=httpx.Response(400, request=REQUEST),
                                      body={"type": "error", "error": {"type": "invalid_request_error",
                                                                       "message": "image.source: bad media type"}})
    with pytest.raises(GeminiAPIError) as caught:
        await adapter.generate(HAIKU, payload(), settings(), client=FakeClient(error=error))
    assert str(caught.value) == "Claude API returned 400 for model 'claude-haiku-5-5': image.source: bad media type"


# ------------------------------------------------------------------ client ----
@pytest.mark.real_claude_client
def test_get_client_is_cached_and_follows_the_settings():
    one = adapter.get_client(settings(gemini_max_retries=2, gemini_timeout_seconds=45.0))
    assert isinstance(one, anthropic.AsyncAnthropic)
    assert one.max_retries == 2
    assert one.timeout == 45.0
    assert adapter.get_client(settings(gemini_max_retries=2, gemini_timeout_seconds=45.0)) is one
    assert adapter.get_client(settings(gemini_max_retries=5, gemini_timeout_seconds=45.0)) is not one


@pytest.fixture
def built_verify(monkeypatch):
    """Builds a client for the given settings and returns the `verify` it handed the httpx client."""
    seen = []
    real = anthropic.DefaultAsyncHttpxClient

    def spy(**kwargs):
        seen.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(anthropic, "DefaultAsyncHttpxClient", spy)

    def build(**extra):
        client = adapter.get_client(settings(**extra))
        assert isinstance(client, anthropic.AsyncAnthropic)
        return seen[-1]["verify"]

    return build


@pytest.mark.real_claude_client
def test_client_verifies_tls_by_default(built_verify):
    assert built_verify(gemini_timeout_seconds=61.0) is True


@pytest.mark.real_claude_client
def test_client_honours_ssl_verify_false(built_verify):
    assert built_verify(gemini_timeout_seconds=62.0, ssl_verify=False) is False


@pytest.mark.real_claude_client
def test_client_honours_the_ca_bundle(built_verify, tmp_path):
    import certifi

    pem = open(certifi.where(), encoding="ascii").read()
    end = "-----END CERTIFICATE-----"
    one_cert = pem[: pem.index(end) + len(end)]
    bundle = tmp_path / "proxy-ca.pem"
    bundle.write_text(one_cert, encoding="ascii")
    verify = built_verify(gemini_timeout_seconds=63.0, ssl_ca_bundle=str(bundle))
    # A context holding only the bundle's one certificate, still verifying.
    assert isinstance(verify, ssl.SSLContext)
    assert verify.verify_mode == ssl.CERT_REQUIRED
    assert verify.cert_store_stats()["x509_ca"] == 1


@pytest.mark.real_claude_client
def test_a_changed_ssl_setting_builds_a_new_client(built_verify):
    first = adapter.get_client(settings(gemini_timeout_seconds=64.0))
    assert adapter.get_client(settings(gemini_timeout_seconds=64.0)) is first
    assert adapter.get_client(settings(gemini_timeout_seconds=64.0, ssl_verify=False)) is not first


async def test_the_suite_refuses_to_reach_the_real_claude_client():
    """The autouse guard in conftest: no client, no call -- unless a test opts in."""
    with pytest.raises(RuntimeError, match="real Claude API"):
        adapter.get_client(settings())
    # The path a default-model client takes when its Gemini transport is faked.
    with pytest.raises(RuntimeError, match="real Claude API"):
        await adapter.generate(HAIKU, payload(), settings())


def test_is_claude():
    assert adapter.is_claude("claude-haiku-5-5")
    assert not adapter.is_claude("gemini-2.5-flash")
    assert not adapter.is_claude("models/gemini-embedding-2")

"""Tests for retry behaviour and error sanitisation in the Gemini client.

Every call here is `embed_image`, because that is the client's whole surface:
`embed_text` is gone, and an image is the only thing this service sends to
`embedContent`. The transport is faked, so the bytes only have to be bytes --
what is under test is the retry ladder, the width handling and the error
sanitisation, none of which reads the payload.
"""
import math

import httpx
import pytest

from app.config import get_settings
from app.core.gemini_client import GeminiAPIError, GeminiEmbeddingClient

PNG = b"\x89PNG\r\n\x1a\n-not-a-real-image"


def unit_vector():
    """A correctly sized, already unit-length embedding body.

    The client rejects any vector that is not `EMBEDDING_DIMENSION` long, so a
    stub cannot hand back two floats and expect to be believed. Unit length
    keeps the re-normalisation step an identity, which lets a test that is
    about retries assert on the exact values it sent.
    """
    return [1.0] + [0.0] * (get_settings().embedding_dimension - 1)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Make backoff instant so retry tests stay fast."""

    async def instant(_seconds):
        return None

    monkeypatch.setattr("app.core.gemini_client.asyncio.sleep", instant)


def build_client(handler, max_retries=3):
    client = GeminiEmbeddingClient()
    client.max_retries = max_retries
    client.api_key = "SECRET-KEY-VALUE"
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


@pytest.mark.asyncio
async def test_retries_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(200, json={"embedding": {"values": unit_vector()}})

    client = build_client(handler)
    try:
        assert await client.embed_image(PNG) == unit_vector()
        assert calls["n"] == 3
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_gives_up_after_max_retries():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    client = build_client(handler, max_retries=2)
    try:
        with pytest.raises(GeminiAPIError) as exc:
            await client.embed_image(PNG)
        assert exc.value.status_code == 429
        assert calls["n"] == 3  # initial attempt + 2 retries
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_does_not_retry_client_errors():
    """A 400 is a bad request, not a transient fault -- retrying just wastes quota."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"message": "The image content is empty."}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="The image content is empty"):
            await client.embed_image(PNG)
        assert calls["n"] == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_error_message_never_contains_the_api_key():
    """Regression: raise_for_status() put the key-bearing URL into the response body."""

    def handler(request):
        assert request.url.params["key"] == "SECRET-KEY-VALUE"
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError) as exc:
            await client.embed_image(PNG)
        message = str(exc.value)
        assert "SECRET-KEY-VALUE" not in message
        assert "googleapis.com" not in message
        assert "key=" not in message
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_network_error_is_wrapped():
    def handler(request):
        raise httpx.ConnectError("no route to host")

    client = build_client(handler, max_retries=1)
    try:
        with pytest.raises(GeminiAPIError, match="Could not reach the Gemini API"):
            await client.embed_image(PNG)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_missing_embedding_in_response_is_an_error():
    def handler(request):
        return httpx.Response(200, json={"embedding": {}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="no embedding"):
            await client.embed_image(PNG)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_model_name_prefix_is_normalised(monkeypatch):
    """'models/x' and 'x' must both produce .../models/x:embedContent."""
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"embedding": {"values": unit_vector()}})

    monkeypatch.setenv("GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-2")

    get_settings.cache_clear()
    try:
        client = build_client(handler)
        try:
            await client.embed_image(PNG)
            assert seen["path"].endswith("/models/gemini-embedding-2:embedContent")
            assert "models/models" not in seen["path"]
        finally:
            await client.close()
    finally:
        get_settings.cache_clear()


# --- output width ------------------------------------------------------------
#
# The model emits 3072 floats. Asking for fewer is a Matryoshka prefix, which
# has to be requested explicitly and re-normalised on arrival.


@pytest.mark.asyncio
async def test_truncated_width_is_requested_and_renormalised():
    """A sub-native width goes out as outputDimensionality and comes back unit."""
    seen = {}
    dimension = get_settings().embedding_dimension
    assert dimension != 3072, "this test is about the truncated case"

    def handler(request):
        import json

        seen["body"] = json.loads(request.content)
        # Not unit length: every component is 0.5, so the norm is
        # sqrt(dimension * 0.25), comfortably above 1.
        return httpx.Response(200, json={"embedding": {"values": [0.5] * dimension}})

    client = build_client(handler)
    try:
        vector = await client.embed_image(PNG)
        assert seen["body"]["outputDimensionality"] == dimension
        assert len(vector) == dimension
        assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0, rel_tol=1e-9)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_width_is_neither_requested_nor_touched():
    """At 3072 the vector already arrives unit-length; leave it exactly alone."""
    seen = {}

    def handler(request):
        import json

        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"embedding": {"values": [0.5] * 3072}})

    client = build_client(handler)
    client.dimension = 3072
    try:
        vector = await client.embed_image(PNG)
        assert "outputDimensionality" not in seen["body"]
        assert vector == [0.5] * 3072
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_wrong_width_is_refused_rather_than_stored():
    """A vector of the wrong length cannot be compared with what is indexed."""

    def handler(request):
        return httpx.Response(200, json={"embedding": {"values": [0.1, 0.2]}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="EMBEDDING_DIMENSION"):
            await client.embed_image(PNG)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_zero_vector_is_refused():
    """Normalising by zero would divide by zero; say so instead."""
    dimension = get_settings().embedding_dimension

    def handler(request):
        return httpx.Response(200, json={"embedding": {"values": [0.0] * dimension}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="zero-length"):
            await client.embed_image(PNG)
    finally:
        await client.close()


# --- claude models -------------------------------------------------------------
#
# A `claude-*` model goes to the adapter, never to the Gemini REST endpoint.

CLAUDE_BODY = {
    "candidates": [{"content": {"role": "model", "parts": [{"text": "{}"}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 0,
                      "totalTokenCount": 15, "provider": "anthropic"},
}


def build_claude_client(handler):
    from app.core.gemini_client import GeminiHTTPClient

    client = GeminiHTTPClient("claude-haiku-5-5")
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def never_called(request):
    raise AssertionError("a claude model must not reach the Gemini REST endpoint")


@pytest.mark.asyncio
async def test_claude_model_goes_to_adapter(monkeypatch):
    from app.core import claude_adapter, spend_meter

    seen = {}
    metered = []

    async def fake_generate(model, payload, settings, client=None):
        seen.update(model=model, payload=payload, settings=settings)
        return CLAUDE_BODY

    monkeypatch.setattr(claude_adapter, "generate", fake_generate)
    monkeypatch.setattr(spend_meter, "record_call", lambda *args: metered.append(args))

    client = build_claude_client(never_called)
    payload = {"contents": [{"parts": [{"text": "hi"}]}]}
    try:
        body = await client.post("generateContent", payload)
        assert body is CLAUDE_BODY
        assert seen["model"] == "claude-haiku-5-5"
        assert seen["payload"] is payload
        assert seen["settings"] is client.settings
        assert metered == [(client.settings, "claude-haiku-5-5", "generateContent", CLAUDE_BODY)]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_claude_embed_is_refused(monkeypatch):
    """Embeddings never go to Claude: no adapter call, no HTTP call."""
    from app.core import claude_adapter

    async def must_not_run(*args, **kwargs):
        raise AssertionError("an embed must not reach the Claude adapter")

    monkeypatch.setattr(claude_adapter, "generate", must_not_run)

    client = build_claude_client(never_called)
    try:
        with pytest.raises(GeminiAPIError, match="embedContent"):
            await client.post("embedContent", {"content": {"parts": []}})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_gemini_model_unchanged(monkeypatch):
    """A Gemini model still goes over httpx, and never to the adapter."""
    from app.core import claude_adapter
    from app.core.gemini_client import GeminiHTTPClient

    async def must_not_run(*args, **kwargs):
        raise AssertionError("a Gemini model must not reach the Claude adapter")

    monkeypatch.setattr(claude_adapter, "generate", must_not_run)

    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"candidates": [], "usageMetadata": {}})

    client = GeminiHTTPClient("gemini-2.5-flash")
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        body = await client.post("generateContent", {"contents": []})
        assert body == {"candidates": [], "usageMetadata": {}}
        assert seen["path"].endswith("/models/gemini-2.5-flash:generateContent")
    finally:
        await client.close()

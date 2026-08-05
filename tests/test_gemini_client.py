"""Tests for retry behaviour and error sanitisation in the Gemini client."""
import httpx
import pytest

from app.core.gemini_client import GeminiAPIError, GeminiEmbeddingClient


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
        return httpx.Response(200, json={"embedding": {"values": [0.1, 0.2]}})

    client = build_client(handler)
    try:
        assert await client.embed_text("hi") == [0.1, 0.2]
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
            await client.embed_text("hi")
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
        return httpx.Response(400, json={"error": {"message": "The text content is empty."}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="The text content is empty"):
            await client.embed_text("hi")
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
            await client.embed_text("hi")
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
            await client.embed_text("hi")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_missing_embedding_in_response_is_an_error():
    def handler(request):
        return httpx.Response(200, json={"embedding": {}})

    client = build_client(handler)
    try:
        with pytest.raises(GeminiAPIError, match="no embedding"):
            await client.embed_text("hi")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_model_name_prefix_is_normalised(monkeypatch):
    """'models/x' and 'x' must both produce .../models/x:embedContent."""
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"embedding": {"values": [1.0]}})

    monkeypatch.setenv("GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-2")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        client = build_client(handler)
        try:
            await client.embed_text("hi")
            assert seen["path"].endswith("/models/gemini-embedding-2:embedContent")
            assert "models/models" not in seen["path"]
        finally:
            await client.close()
    finally:
        get_settings.cache_clear()

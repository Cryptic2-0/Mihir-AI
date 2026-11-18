"""Async client for Google Gemini Embedding API."""
import asyncio
import base64
import logging
import math
from typing import Any, Dict, List

import httpx

from app.config import get_settings
from app.core import spend_meter

logger = logging.getLogger(__name__)

# Transient upstream conditions worth retrying.
RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}

# The model's full, untruncated output width. Anything shorter is a Matryoshka
# (MRL) prefix of this vector, requested through `outputDimensionality`.
EMBEDDING_NATIVE_DIMENSION = 3072


def _l2_normalize(values: List[float]) -> List[float]:
    """Scale a vector to unit length.

    Only the full-width output comes back normalised. A truncated one is a
    prefix of it, and a prefix of a unit vector is shorter than unit -- the
    dropped tail carried some of the norm. Cosine similarity divides by the
    norms, so an unnormalised vector still *ranks* correctly against others,
    but its scores are compressed by an amount that varies per image. This
    pipeline compares those scores against fixed duplicate thresholds, so the
    norm has to be put back before the vector is stored or queried.
    """
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0.0:
        raise GeminiAPIError("Gemini API returned a zero-length embedding")
    return [value / norm for value in values]


def _tls_verification(settings):
    """Resolve the httpx `verify` argument from TLS settings.

    Returns a CA bundle path, or False when verification is explicitly
    disabled. Disabling is loud on purpose: the API key travels in the request
    URL, so an unverified connection hands it to whatever terminates the TLS.
    """
    if not settings.ssl_verify:
        logger.warning(
            "TLS certificate verification is DISABLED (SSL_VERIFY=false). "
            "The Gemini API key is sent in the request URL and can be read by "
            "any intermediary. Use SSL_CA_BUNDLE with your proxy's CA instead."
        )
        return False
    if settings.ssl_ca_bundle:
        logger.info("Verifying TLS against CA bundle %s", settings.ssl_ca_bundle)
        return settings.ssl_ca_bundle
    return True


class GeminiAPIError(RuntimeError):
    """Raised when the Gemini API rejects a request or returns no embedding.

    The message is deliberately sanitised: the request URL carries the API key
    as a query parameter, so httpx's own error text must never be surfaced.
    """

    def __init__(self, message: str, status_code: int | None = None, usage: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        # What the failed call was nonetheless billed for. A truncated answer is
        # discarded by us and charged for by Google, and a bill that reports
        # only the calls that worked understates the expensive ones.
        self.usage = usage or {}


class GeminiHTTPClient:
    """Shared transport for the Gemini REST endpoints.

    Holds the retry policy and the error sanitisation, so a second endpoint
    (the vision probe in `vision_client`) cannot re-introduce a code path that
    leaks the key-bearing URL into an exception.
    """

    def __init__(self, model: str):
        self.settings = get_settings()
        self.api_key = self.settings.gemini_api_key
        # Accept either "gemini-embedding-2" or the fully qualified "models/gemini-embedding-2".
        self.model = model.removeprefix("models/")
        self.base_url = self.settings.gemini_base_url.rstrip("/")
        self.max_retries = self.settings.gemini_max_retries
        self.client = httpx.AsyncClient(
            timeout=self.settings.gemini_timeout_seconds,
            verify=_tls_verification(self.settings),
        )

    def _retry_delay(self, response: httpx.Response | None, attempt: int) -> float:
        """Exponential backoff, but honour Retry-After when the server sends one."""
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    return min(float(retry_after), 30.0)
                except ValueError:
                    pass
        return min(2.0**attempt, 30.0)

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        try:
            return response.json().get("error", {}).get("message", "")
        except ValueError:
            return ""

    async def post(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST to `models/<model>:<method>` and return the decoded body.

        Retries the transient statuses, honours Retry-After, and raises
        GeminiAPIError -- never httpx's own error text -- on anything else.

        A `claude-*` model never reaches the Gemini endpoint: its payload goes
        to the adapter and a Gemini-shaped body comes back, so every caller
        reads it as it reads a Gemini one. The adapter's own retries and error
        mapping apply there, not the ladder below.
        """
        # Imported here, not at the top: the adapter imports this module's
        # GeminiAPIError and _tls_verification, so a top-level import is a cycle.
        from app.core import claude_adapter

        if claude_adapter.is_claude(self.model):
            if method != "generateContent":
                # Claude has no embedding endpoint; refuse before anything is sent.
                raise GeminiAPIError(
                    f"Model '{self.model}' is a Claude model and takes generateContent only, "
                    f"not '{method}'; embeddings come from Gemini"
                )
            body = await claude_adapter.generate(self.model, payload, self.settings)
            # Billed whether or not the caller can use the answer.
            spend_meter.record_call(self.settings, self.model, method, body)
            return body

        url = f"{self.base_url}/models/{self.model}:{method}"

        for attempt in range(self.max_retries + 1):
            last_attempt = attempt == self.max_retries
            try:
                response = await self.client.post(url, params={"key": self.api_key}, json=payload)
            except httpx.RequestError as exc:
                if last_attempt:
                    raise GeminiAPIError(
                        f"Could not reach the Gemini API: {type(exc).__name__}"
                    ) from None
                logger.warning(
                    "Gemini request failed (%s), retrying in %.1fs [attempt %d/%d]",
                    type(exc).__name__, self._retry_delay(None, attempt), attempt + 1, self.max_retries,
                )
                await asyncio.sleep(self._retry_delay(None, attempt))
                continue

            if response.status_code in RETRYABLE_STATUSES and not last_attempt:
                delay = self._retry_delay(response, attempt)
                logger.warning(
                    "Gemini returned %d, retrying in %.1fs [attempt %d/%d]",
                    response.status_code, delay, attempt + 1, self.max_retries,
                )
                await asyncio.sleep(delay)
                continue

            if response.status_code != 200:
                detail = self._error_detail(response)
                raise GeminiAPIError(
                    f"Gemini API returned {response.status_code} for model '{self.model}'"
                    + (f": {detail}" if detail else ""),
                    status_code=response.status_code,
                ) from None

            try:
                body = response.json()
            except ValueError:
                raise GeminiAPIError(
                    f"Gemini API returned an unreadable body for model '{self.model}'"
                ) from None
            # Billed whether or not the caller can use the answer.
            spend_meter.record_call(self.settings, self.model, method, body)
            return body

        # Unreachable: the final attempt always returns or raises.
        raise GeminiAPIError("Gemini API request failed after retries")

    async def close(self):
        await self.client.aclose()


class GeminiEmbeddingClient(GeminiHTTPClient):
    """Client for Gemini multimodal embedding API."""

    def __init__(self):
        settings = get_settings()
        super().__init__(settings.gemini_embedding_model)
        self.dimension = settings.embedding_dimension

    async def _embed(self, content: Dict[str, Any], task_type: str) -> List[float]:
        payload: Dict[str, Any] = {"content": content, "taskType": task_type}
        truncated = self.dimension != EMBEDDING_NATIVE_DIMENSION
        if truncated:
            # MRL front-loads the signal, so the leading `dimension` floats are
            # the useful ones and the model can hand back just those.
            payload["outputDimensionality"] = self.dimension

        body = await self.post("embedContent", payload)
        embedding = body.get("embedding", {}).get("values")
        if not embedding:
            raise GeminiAPIError(f"Gemini API returned no embedding for model '{self.model}'")
        if len(embedding) != self.dimension:
            raise GeminiAPIError(
                f"Gemini API returned {len(embedding)} floats for model '{self.model}', "
                f"but EMBEDDING_DIMENSION is {self.dimension}. Either the model does not "
                "support this output width or the setting is wrong -- storing the vector "
                "would corrupt the index."
            )
        return _l2_normalize(embedding) if truncated else embedding

    async def embed_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", task_type: str = "RETRIEVAL_DOCUMENT") -> List[float]:
        """Embed an image. The image part must be the only part.

        Adding a text part does not ask the model anything -- embedContent has
        no instruction channel, so the text is embedded *with* the image and
        both are fused into one vector. Measured, that moves the result to
        cosine 0.75 against the image's own vector, far below the 0.95
        duplicate threshold, so the same photo stops matching itself.
        """
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        content = {"parts": [{"inlineData": {"mimeType": mime_type, "data": encoded}}]}
        return await self._embed(content, task_type)


_gemini_client = None


def get_gemini_client():
    global _gemini_client
    if _gemini_client is None:
        _gemini_client = GeminiEmbeddingClient()
    return _gemini_client

"""Claude Haiku behind the Gemini-shaped model clients.

Every model client in the app builds a `generateContent` payload, sends it through
`GeminiHTTPClient.post` and reads a Gemini-shaped body back. Rewriting them all to
speak the Messages API would touch eight clients and their parsers; this module
puts the translation on one seam instead. `build_request` turns a payload into
the keyword arguments of `messages.create`, `to_gemini_body` turns the reply back,
and `generate` is the call between them with the SDK's errors mapped to
`GeminiAPIError`, which the callers' 429 and retry handling already understands.

What the translation has to get right was measured on the app's own prompts
(2026-11-18, the Haiku 5.5 bench), and each rule below exists because of it:

* The mime label on stage photographs is not the bytes' format (JPEGs filed as
  PNG). Gemini ignores that, the Messages API answers 400, so the type is read
  from the bytes.
* Claude bills an image by its size, where Gemini bills a flat 258 tokens, so a
  photograph is shrunk to `claude_image_max_px` on its long edge.
* Thinking is off and effort low, always. Haiku 5.5 answers 400 to `temperature`,
  so no sampling parameter is ever sent; a retry ladder re-asks the same question.
* A schema becomes `output_config.format`, but Claude allows at most 16 union
  types (`anyOf`) in one, and the questionnaire has 20 nullable fields. Past the
  limit no format is sent, the reply is asked for as bare JSON, and fences are
  stripped from it. The bench saw 0 invalid answers in 120.
* Claude's tokenizer counts more tokens for the same text, so the output cap is
  scaled up by half.
"""
import base64
import io
import re
import ssl
import threading
from contextlib import contextmanager
from typing import Any, Dict, List

import anthropic
from PIL import Image, ImageFile

from app.core.gemini_client import GeminiAPIError, _tls_verification

# Claude's limit on union-typed parameters (`anyOf`) in one structured-output schema.
MAX_UNIONS = 16

JSON_ONLY = "Answer with the JSON object only, no prose and no code fence."

# Keywords Gemini's schema dialect has and Claude's JSON Schema does not accept.
# `nullable` is not here: it is translated, not dropped.
DROP = {"nullable", "propertyOrdering", "maxItems", "minItems", "minimum", "maximum",
        "format", "maxLength", "minLength", "title", "example", "default"}

# The code fence a model wraps JSON in when it was asked for bare JSON.
FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")

FINISH_REASONS = {"end_turn": "STOP", "stop_sequence": "STOP",
                  "max_tokens": "MAX_TOKENS", "refusal": "SAFETY"}

# The formats Claude takes as filed, by what Pillow reads them as.
MEDIA_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}

# What a Gemini caller gets for a call that says nothing about the output length.
DEFAULT_MAX_OUTPUT_TOKENS = 4096
MIN_MAX_TOKENS = 256
# What the request is allowed to write, against the cap the caller asked for.
# Claude spends more tokens than Gemini on the same JSON, so the cap a caller
# sized for Gemini is widened. The ceilings reserve against this same figure
# (`max_tokens_for`), so what they hold back is what a call can be billed.
OUTPUT_CAP_FACTOR = 1.5


def max_tokens_for(wanted: int) -> int:
    """The `max_tokens` a request for `wanted` output tokens is sent with."""
    return max(MIN_MAX_TOKENS, int(wanted * OUTPUT_CAP_FACTOR))


def is_claude(model: str) -> bool:
    """True when `model` names a Claude model rather than a Gemini one."""
    return str(model).startswith("claude-")


# ---------------------------------------------------------------- schema ----
def to_json_schema(schema):
    """A Gemini `responseSchema` as the JSON Schema Claude's structured output takes.

    Types are lower-cased, every object gets `additionalProperties: false`,
    `nullable` becomes `anyOf [x, null]`, and the Gemini-only keywords are dropped.
    """
    if isinstance(schema, list):
        return [to_json_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: Dict[str, Any] = {}
    for key, value in schema.items():
        if key in DROP or key == "type":
            continue
        if key == "properties":
            out[key] = {name: to_json_schema(prop) for name, prop in value.items()}
        elif key == "items":
            out[key] = to_json_schema(value)
        elif key == "anyOf":
            out[key] = [to_json_schema(option) for option in value]
        else:
            out[key] = value
    kind = schema.get("type")
    if isinstance(kind, str):
        kind = kind.lower()
        out["type"] = kind
        if kind == "object":
            out["additionalProperties"] = False
            out.setdefault("properties", {})
        if schema.get("nullable"):
            description = out.pop("description", None)
            out = {"anyOf": [out, {"type": "null"}]}
            if description:
                out["description"] = description
    return out


def union_count(schema: dict) -> int:
    """How many `anyOf` nodes the schema has once it is translated.

    Takes a Gemini schema or an already translated one; translating is idempotent.
    Claude refuses a schema with more than `MAX_UNIONS`.
    """
    def count(node) -> int:
        if not isinstance(node, dict):
            return 0
        total = 1 if "anyOf" in node else 0
        total += sum(count(prop) for prop in (node.get("properties") or {}).values())
        total += count(node.get("items"))
        total += sum(count(option) for option in node.get("anyOf") or [])
        return total

    return count(to_json_schema(schema))


# ----------------------------------------------------------------- images ----
# Pillow's "load a truncated file anyway" switch is process-wide. It is turned on
# only while one photograph is decoded, under a lock so that two threads cannot
# interleave their save and restore and leave it on.
_TRUNCATED_LOCK = threading.Lock()


@contextmanager
def _truncated_images_allowed():
    with _TRUNCATED_LOCK:
        previous = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            yield
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = previous


def _decodes_whole(raw: bytes) -> bool:
    """Whether Pillow reads the file to its last byte with truncation not tolerated.

    `Image.open` is lazy, so a small RGB photograph that goes as filed is never
    decoded -- and a cut-off one would reach Claude as a file it refuses. Call it
    inside `_truncated_images_allowed()` (it holds the lock); it switches the
    allowance off for the one decode and back on.
    """
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        Image.open(io.BytesIO(raw)).load()
        return True
    except (OSError, SyntaxError, ValueError):
        return False
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = True


def image_block(part: dict, max_px: int) -> dict:
    """A Gemini `inlineData` part as a Claude base64 image block.

    The media type is the bytes' own, never the part's label. The photograph is
    re-encoded as an RGB JPEG (quality 90) when its long edge is over `max_px`,
    when it is not a JPEG, PNG, WebP or GIF, when its mode is not RGB or L (CMYK,
    palette, alpha), when it carries transparency or when the file is cut short
    (Gemini read such a file, Claude rejects it); otherwise it goes as filed.
    """
    inline = part.get("inlineData") or part.get("inline_data") or {}
    try:
        raw = base64.b64decode(inline["data"])
        with _truncated_images_allowed():
            image = Image.open(io.BytesIO(raw))
            media_type = MEDIA_TYPES.get(image.format)
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            if (media_type is None or max(image.size) > max_px
                    or image.mode not in ("RGB", "L") or has_alpha
                    or not _decodes_whole(raw)):
                image = image.convert("RGB")
                image.thumbnail((max_px, max_px), Image.LANCZOS)
                out = io.BytesIO()
                image.save(out, "JPEG", quality=90)
                raw, media_type = out.getvalue(), "image/jpeg"
    except (KeyError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        # What Gemini would have said of a file it cannot decode.
        raise GeminiAPIError(
            f"The image could not be read for Claude: {type(exc).__name__}", status_code=400
        ) from None
    return {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                        "data": base64.b64encode(raw).decode("ascii")}}


# ---------------------------------------------------------------- request ----
def _message_blocks(parts, max_px: int) -> List[dict]:
    blocks: List[dict] = []
    for part in parts or []:
        if "inlineData" in part or "inline_data" in part:
            blocks.append(image_block(part, max_px))
        elif (part.get("text") or "").strip():   # Claude rejects an empty text block
            blocks.append({"type": "text", "text": part["text"]})
    return blocks


def build_request(model: str, payload: dict, settings) -> dict:
    """The keyword arguments of `messages.create` for a Gemini `generateContent` payload."""
    config = payload.get("generationConfig") or {}
    instruction = payload.get("systemInstruction") or payload.get("system_instruction") or {}
    system = "\n".join(p["text"] for p in instruction.get("parts") or [] if p.get("text"))

    messages = [{"role": "assistant" if content.get("role") == "model" else "user",
                 "content": _message_blocks(content.get("parts"), settings.claude_image_max_px)}
                for content in payload.get("contents") or []]

    wanted = int(config.get("maxOutputTokens") or DEFAULT_MAX_OUTPUT_TOKENS)
    output_config: Dict[str, Any] = {"effort": "low"}
    request: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens_for(wanted),
        "thinking": {"type": "disabled"},
        "output_config": output_config,
    }
    schema = config.get("responseSchema")
    if schema:
        if union_count(schema) <= MAX_UNIONS:
            output_config["format"] = {"type": "json_schema", "schema": to_json_schema(schema)}
        else:
            # The prompt already lists every field; ask for bare JSON and parse it.
            if not messages:
                messages.append({"role": "user", "content": []})
            messages[-1]["content"].append({"type": "text", "text": JSON_ONLY})
    if system:
        request["system"] = system
    return request


# ------------------------------------------------------------------ reply ----
def to_gemini_body(message) -> dict:
    """A Messages API reply in the shape every Gemini caller reads."""
    text = "".join(block.text for block in message.content if block.type == "text")
    usage = message.usage
    prompt = ((usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", None) or 0)
              + (getattr(usage, "cache_creation_input_tokens", None) or 0))
    produced = usage.output_tokens or 0
    return {
        "candidates": [{
            "content": {"role": "model", "parts": [{"text": text}]},
            "finishReason": FINISH_REASONS.get(message.stop_reason, "OTHER"),
        }],
        "usageMetadata": {
            "promptTokenCount": prompt,
            "candidatesTokenCount": produced,
            "thoughtsTokenCount": 0,
            "totalTokenCount": prompt + produced,
            "provider": "anthropic",
        },
    }


# ----------------------------------------------------------------- client ----
_client = None
_client_key = None


def _verification(settings):
    """The TLS verification the Gemini client uses, in the form the SDK's httpx takes.

    `SSL_CA_BUNDLE` and `SSL_VERIFY=false` exist for a TLS-inspecting proxy, which
    re-signs every HTTPS call: honouring them for Gemini and not for Claude would
    fail each Claude call as if the API were down. httpx deprecates a bundle path
    in favour of an SSL context, so the path is turned into one.
    """
    verify = _tls_verification(settings)
    return ssl.create_default_context(cafile=verify) if isinstance(verify, str) else verify


def get_client(settings) -> anthropic.AsyncAnthropic:
    """The shared SDK client. Its retries, timeout and TLS verification are the Gemini client's own."""
    global _client, _client_key
    key = (settings.anthropic_api_key, settings.gemini_max_retries, settings.gemini_timeout_seconds,
           settings.ssl_verify, settings.ssl_ca_bundle)
    if _client is None or key != _client_key:
        # The SDK's own httpx client, so its default limits and redirect rules stay.
        http_client = anthropic.DefaultAsyncHttpxClient(verify=_verification(settings))
        _client = anthropic.AsyncAnthropic(api_key=key[0], max_retries=key[1], timeout=key[2],
                                           http_client=http_client)
        _client_key = key
    return _client


def _detail(exc: anthropic.APIStatusError, settings) -> str:
    """What the API said went wrong, short, and with the key removed.

    The SDK echoes what the API said, not what we sent, so the key is not expected
    here; it is scrubbed anyway because the message ends up in logs and screens.
    """
    body = exc.body
    error = body.get("error") if isinstance(body, dict) else None
    text = str(error.get("message") or "") if isinstance(error, dict) else ""
    text = text or str(exc)
    key = settings.anthropic_api_key
    return (text.replace(key, "***") if key else text)[:300]


async def generate(model: str, payload: dict, settings, client=None) -> dict:
    """Send a Gemini-shaped payload to Claude and return a Gemini-shaped body.

    Raises `GeminiAPIError` -- with the HTTP status when the API answered, without
    one when it could not be reached -- and never carries the key in its message.
    """
    request = build_request(model, payload, settings)
    client = client or get_client(settings)
    try:
        message = await client.messages.create(**request)
    except anthropic.APIStatusError as exc:
        raise GeminiAPIError(
            f"Claude API returned {exc.status_code} for model '{model}': {_detail(exc, settings)}",
            status_code=exc.status_code,
        ) from None
    except anthropic.APIConnectionError as exc:
        raise GeminiAPIError(f"Could not reach the Claude API: {type(exc).__name__}") from None
    except anthropic.APIError as exc:   # e.g. a reply the SDK could not validate
        raise GeminiAPIError(f"Claude API error: {type(exc).__name__}") from None
    body = to_gemini_body(message)
    if (payload.get("generationConfig") or {}).get("responseMimeType") == "application/json":
        part = body["candidates"][0]["content"]["parts"][0]
        part["text"] = FENCE.sub("", part["text"])
    return body

"""A running tally of what Gemini has been billed, one line per call.

Every Gemini call goes through `GeminiHTTPClient.post`, which hands each 200
response here. The tally is an append-only JSON-lines file rather than a running
total, so the API, a script and a test run can all write to it at once without a
read-modify-write race, and `scripts/spend_meter.py` adds it up on demand.

The meter must never break a request: every failure in here is swallowed.
`embedContent` reports no usage, so an embed is counted at the flat 258 tokens
`costing` already uses; every other method is priced off its `usageMetadata`.
"""
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from app.core.costing import IMAGE_EMBED_TOKENS

PATH_ENV = "SPEND_METER_PATH"
DEFAULT_PATH = Path(__file__).resolve().parents[2] / ".spend_meter.jsonl"


def meter_path() -> Optional[Path]:
    """Where calls are logged; None while a test runs without naming a file."""
    explicit = os.environ.get(PATH_ENV)
    if explicit:
        return Path(explicit)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return DEFAULT_PATH


def price_call(settings, model: str, method: str, usage: Dict[str, Any]) -> Dict[str, Any]:
    """Tokens and dollars for one call."""
    # Imported here, not at the top: the adapter pulls in gemini_client, which
    # imports this module, so a top-level import is a cycle.
    from app.core.claude_adapter import is_claude

    if method == "embedContent":
        tokens_in, tokens_out = IMAGE_EMBED_TOKENS, 0
        usd = tokens_in * settings.price_embed_per_m / 1_000_000.0
        return {"in": tokens_in, "out": tokens_out, "usd": usd}
    tokens_in = int(usage.get("promptTokenCount") or 0)
    # Thought tokens bill at the output rate.
    tokens_out = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
    if is_claude(model):
        rate_in, rate_out = settings.price_claude_input_per_m, settings.price_claude_output_per_m
    elif model == settings.gemini_tamper_model:
        rate_in, rate_out = settings.price_tamper_input_per_m, settings.price_tamper_output_per_m
    else:
        rate_in, rate_out = settings.price_vision_input_per_m, settings.price_vision_output_per_m
    usd = (tokens_in * rate_in + tokens_out * rate_out) / 1_000_000.0
    return {"in": tokens_in, "out": tokens_out, "usd": usd}


def record_call(settings, model: str, method: str, body: Dict[str, Any]) -> None:
    """Append one call to the log. Never raises."""
    try:
        path = meter_path()
        if path is None:
            return
        usage = (body or {}).get("usageMetadata") or {}
        line = {"t": round(time.time(), 3), "model": model, "method": method,
                **price_call(settings, model, method, usage)}
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    except Exception:
        pass


def read_calls(path: Optional[Path] = None):
    """Every logged call; unreadable lines are skipped, a missing file is empty."""
    path = Path(path) if path else meter_path() or DEFAULT_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    calls = []
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
            row["usd"] = float(row["usd"])
            calls.append(row)
        except (ValueError, KeyError, TypeError):
            continue
    return calls

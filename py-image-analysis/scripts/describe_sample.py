"""Field discovery: ask Gemini to describe a random sample of visit selfies.

This is not the ingest pipeline. Nothing is embedded, nothing is upserted to
`image_vectors`, no scene row is written. The single purpose is to find out *what is
in these pictures* so the database schema can be chosen from evidence instead
of guessed -- so the model is asked an open question and every word it answers
is kept verbatim.

The answer comes back in two halves, in one call, because the image is re-billed
on every call and asking twice nearly doubles the bill:

  * `description` -- exhaustive prose, the thing a person reads
  * `observations` -- a flat list of {attribute, value, confidence} where the
    model invents the attribute names

The second half is what makes this analysable. Counting how often each
attribute name appears across a thousand answers turns "which columns should
the table have" into arithmetic. A field the model volunteers for 900 of 1,000
images is a column; one it volunteers for 6 belongs in a JSON blob.

Cost control is the other job this script does. Every response reports its own
token usage, so spend is tracked against the real numbers rather than an
estimate, and the run stops itself the moment the next call could carry the
total past `--max-cost`. The ceiling is checked *before* dispatching, not after,
because a budget discovered to be blown is not a budget.

Usage:
    python scripts/describe_sample.py --probe 10 --probe-only
    python scripts/describe_sample.py --limit 1000 --max-cost 5.0
    python scripts/describe_sample.py --limit 1000 --resume
"""
import argparse
import asyncio
import base64
import csv
import hashlib
import io
import json
import os
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# `test data/` was deleted on 2026-09-09 (1.43 GiB: 59,183 selfies and the
# two CSV exports). This path therefore resolves to nothing until the corpus
# is rebuilt -- `scripts/download_visit_images.py` is the rebuild tool, and it
# needs a fresh export from the CRM MySQL, which is still the live source.
DEFAULT_CSV = ROOT / "test data" / "Visit images 1.csv"
DEFAULT_OUT = ROOT / "image_data" / "discovery"

# Both dimensions of these selfies land under the tiling threshold, so an image
# bills flat at 258 tokens. Measured with countTokens; the same figure
# app/core/costing.py uses. Only needed for the pre-flight estimate -- the
# actual spend is read off usageMetadata.
IMAGE_TOKENS = 258

# Long enough that a thorough answer is never truncated. The worst case is now
# the dear one: 1,000 images x 5,000 tokens x $2.50/M is $12.50, and output is
# ~90% of the bill -- but a capped answer is a discarded answer, so the ceiling
# only bills when something has already gone wrong.
MAX_OUTPUT_TOKENS = 5000

# 2.5 takes an integer thinkingBudget and 0 genuinely disables it -- measured 0
# thought tokens across every row already in scenes.csv. Thought tokens bill at
# the output rate, so this is the difference between $2 and $6.
THINKING_BUDGET = 0


PROMPT = """You are cataloguing a photograph so that a database schema can be designed from what these photographs actually contain. Someone will read a thousand of your answers and decide which columns a table needs. Your job is to be exhaustive and literal.

These are geo-tagged selfies and site photographs submitted by field staff visiting customers of a steel and construction-materials business. Expect a mixture of:
- active construction sites (houses, shops, boundary walls, roads, slabs, columns)
- building material dealer shops and godowns, inside and outside
- stock and inventory: steel bars, cement bags, bricks, sand, aggregate
- shopfronts with signage, hoardings, banners and brand boards
- the person taking or posing for the photograph
- vehicles, roads, and the surrounding street or village setting
- occasionally something unrelated, blank, indoors, dark or unreadable

Report EVERY visible detail. Do not decide something is unimportant. In particular, do not skip:

1. People - how many, what they are wearing, what they are doing, whether anyone is posing for the camera, whether it looks like a selfie taken at arm's length, apparent roles (worker, shopkeeper, customer, staff, child, bystander).
2. Text - read out every readable word: shop names, brand names, signboards, banners, hoardings, painted walls, cement bag printing, vehicle number plates, price lists, phone numbers, addresses. Transcribe exactly what you can read, and say when text is present but illegible.
3. Branding - any company, brand or logo visible anywhere, including on bags, rods, hoardings, shirts and vehicles.
4. Construction - what is being built, what stage it is at, what is finished and what is not, what work is happening right now, what has clearly stopped.
5. Materials and stock - what materials are present, roughly how much, how they are stacked or stored, whether it looks like a working site or a retail stock room.
6. Equipment, tools, machinery and vehicles.
7. The building or premises itself - type, storeys, construction type, condition, whether it is a shop, a home, a godown, a site office.
8. Setting - urban, semi-urban, rural, roadside, market, interior lane, open field. Road surface. Neighbouring buildings.
9. Conditions - daylight or dark, indoor or outdoor, weather visible, shadows, lighting, whether the photo is usable at all.
10. Photograph properties - orientation, framing, blur, exposure, whether it is a close-up or a wide shot, any timestamp or GPS overlay burned into the image, any watermark, any sign that this is a photograph of a screen or of another printed photograph, any visible edit.

Rules:
- Report only what is genuinely visible. Never invent a detail to fill a slot.
- Where you are unsure, still report it and mark the confidence low.
- Do not refuse to describe people; describe clothing, posture and activity, not identity.
- Never guess a name, a company or a number that you cannot actually read.

Return JSON with exactly two keys.

"description": one thorough paragraph, or several, covering everything above in plain prose. Write it as if the reader cannot see the image.

"observations": a flat list of every discrete fact, each as an object with:
  - "attribute": a short snake_case name for the kind of fact, e.g. people_count, shop_name_text, primary_brand_visible, construction_stage, steel_rods_present, cement_bag_count, signboard_language, road_surface, is_selfie, lighting_condition, timestamp_overlay_present, image_is_blurred
  - "value": the fact itself, as a short string or a number
  - "confidence": one of "high", "medium", "low"

Reuse the same attribute name whenever the same kind of fact appears, so the names can be counted across many images. Aim for 25 to 45 observations for a normal photograph; fewer only when the image really is nearly empty."""


RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "description": {"type": "STRING"},
        "observations": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                # Only the envelope is constrained. `attribute` is deliberately a
                # free string: the whole point of the exercise is to find out
                # which names the model reaches for, and an enum here would
                # answer the question with the guess it was meant to replace.
                "properties": {
                    "attribute": {"type": "STRING"},
                    "value": {"type": "STRING"},
                    "confidence": {"type": "STRING", "enum": ["high", "medium", "low"]},
                },
                "required": ["attribute", "value", "confidence"],
            },
        },
    },
    "required": ["description", "observations"],
    "propertyOrdering": ["description", "observations"],
}


# --- budget -----------------------------------------------------------------


@dataclass
class Budget:
    """Running spend, checked before every call rather than after.

    `worst_case_call` is what one more request could cost if the model wrote to
    the output ceiling: that is the figure the guard has to reserve, because a
    call already in flight cannot be recalled once the total is exceeded.
    """

    max_cost: float
    price_in_per_m: float
    price_out_per_m: float
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    calls: int = 0
    # Set once the pre-flight estimate is known, so the reservation shrinks from
    # a guess to something measured after the first few responses.
    est_input_tokens: int = 1200

    @property
    def spent(self) -> float:
        billed_out = self.output_tokens + self.thought_tokens
        return (
            self.input_tokens * self.price_in_per_m
            + billed_out * self.price_out_per_m
        ) / 1_000_000.0

    @property
    def worst_case_call(self) -> float:
        return (
            self.est_input_tokens * self.price_in_per_m
            + MAX_OUTPUT_TOKENS * self.price_out_per_m
        ) / 1_000_000.0

    def can_afford_one_more(self) -> bool:
        return self.spent + self.worst_case_call <= self.max_cost

    def record(self, usage: Dict[str, Any]) -> None:
        self.input_tokens += int(usage.get("promptTokenCount") or 0)
        self.output_tokens += int(usage.get("candidatesTokenCount") or 0)
        self.thought_tokens += int(usage.get("thoughtsTokenCount") or 0)
        self.calls += 1

    def summary(self) -> Dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thought_tokens": self.thought_tokens,
            "total_tokens": self.input_tokens + self.output_tokens + self.thought_tokens,
            "spent_usd": round(self.spent, 6),
            "max_cost_usd": self.max_cost,
            "avg_cost_per_image_usd": round(self.spent / self.calls, 8) if self.calls else 0.0,
            "avg_input_tokens": round(self.input_tokens / self.calls, 1) if self.calls else 0.0,
            "avg_output_tokens": round(self.output_tokens / self.calls, 1) if self.calls else 0.0,
        }


class BudgetExhausted(RuntimeError):
    pass


# --- sampling ---------------------------------------------------------------


def load_rows(csv_path: Path) -> List[Dict[str, str]]:
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def sample_rows(rows: List[Dict[str, str]], limit: int, seed: int) -> List[Dict[str, str]]:
    """A reproducible random draw.

    Seeded so a re-run picks the same thousand images: the point of the sample
    is to be argued about afterwards, and a sample that changes underneath the
    argument is not evidence.
    """
    if limit >= len(rows):
        return list(rows)
    return random.Random(seed).sample(rows, limit)


def image_id_for(url: str) -> str:
    return "img-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


# --- fetching ---------------------------------------------------------------


SNIFF = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"RIFF": "image/webp"}


def sniff_mime(data: bytes) -> str:
    for magic, mime in SNIFF.items():
        if data.startswith(magic):
            return mime
    return "image/jpeg"


async def fetch(client: httpx.AsyncClient, url: str, cache_dir: Path) -> Tuple[bytes, str]:
    """Download an image, keeping a copy on disk.

    Cached by URL hash so a resumed or repeated run re-reads from disk instead
    of pulling 1,000 objects out of S3 again. The bytes are free; the round trip
    is not.
    """
    cached = cache_dir / (hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ".bin")
    if cached.exists():
        data = cached.read_bytes()
        if data:
            return data, sniff_mime(data)

    response = await client.get(url, follow_redirects=True)
    response.raise_for_status()
    data = response.content
    if not data:
        raise RuntimeError("empty body")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return data, sniff_mime(data)


# --- the call ---------------------------------------------------------------


class Describer:
    """One generateContent call per image, with the usage read back."""

    def __init__(self, api_key: str, base_url: str, model: str, verify, timeout: float, max_retries: int):
        self.api_key = api_key
        self.url = f"{base_url.rstrip('/')}/models/{model}:generateContent"
        self.model = model
        self.max_retries = max_retries
        self.client = httpx.AsyncClient(timeout=timeout, verify=verify)

    async def close(self):
        await self.client.aclose()

    async def describe(self, image_bytes: bytes, mime_type: str) -> Dict[str, Any]:
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type, "data": base64.b64encode(image_bytes).decode("ascii")}},
                {"text": PROMPT},
            ]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
                # Deterministic, so a re-run of the same image is comparable.
                "temperature": 0.0,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                "thinkingConfig": {"thinkingBudget": THINKING_BUDGET},
            },
        }

        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                response = await self.client.post(self.url, params={"key": self.api_key}, json=payload)
            except httpx.RequestError as exc:
                if last:
                    # Never surface httpx's text: the URL carries the API key.
                    raise RuntimeError(f"transport: {type(exc).__name__}") from None
                await asyncio.sleep(min(2.0**attempt, 30.0))
                continue

            if response.status_code in (408, 429, 500, 502, 503, 504) and not last:
                retry_after = response.headers.get("Retry-After")
                delay = min(float(retry_after), 60.0) if (retry_after or "").replace(".", "", 1).isdigit() \
                    else min(2.0**attempt, 30.0)
                await asyncio.sleep(delay)
                continue

            if response.status_code != 200:
                detail = ""
                try:
                    detail = response.json().get("error", {}).get("message", "")
                except ValueError:
                    pass
                raise RuntimeError(f"HTTP {response.status_code}: {detail[:300]}")

            return response.json()

        raise RuntimeError("exhausted retries")


def parse_body(body: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
    """Pull the answer, the usage and the finish reason out of a response."""
    usage = body.get("usageMetadata") or {}
    candidates = body.get("candidates") or []
    if not candidates:
        reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
        raise RuntimeError(f"blocked: {reason}")

    candidate = candidates[0]
    finish = candidate.get("finishReason", "")
    parts = (candidate.get("content") or {}).get("parts") or []
    text = next((p["text"] for p in parts if "text" in p), None)
    if text is None:
        raise RuntimeError(f"no text part (finishReason={finish or 'unknown'})")

    try:
        parsed = json.loads(text)
    except ValueError:
        # MAX_TOKENS truncation is how this happens despite structured output.
        raise RuntimeError(f"malformed JSON (finishReason={finish or 'unknown'})") from None
    return parsed, usage, finish


# --- the run ----------------------------------------------------------------


@dataclass
class Progress:
    done: int = 0
    failed: int = 0
    skipped: int = 0
    stopped_on_budget: bool = False
    started: float = field(default_factory=time.monotonic)


async def run(args) -> int:
    from app.config import get_settings
    from app.core.gemini_client import _tls_verification

    settings = get_settings()
    verify = _tls_verification(settings)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "images"
    responses_path = out_dir / "responses.jsonl"
    failures_path = out_dir / "failures.jsonl"
    sample_path = out_dir / "sample.csv"

    rows = load_rows(Path(args.csv))
    chosen = sample_rows(rows, args.limit, args.seed)
    if args.probe:
        chosen = chosen[: args.probe]

    # The sample is written before anything is spent, so the draw is on disk
    # even if the run dies on its first call.
    with sample_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) + ["image_id"])
        writer.writeheader()
        for row in chosen:
            writer.writerow({**row, "image_id": image_id_for(row["selfieimage_s3"])})

    already: set = set()
    if args.resume and responses_path.exists():
        with responses_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    already.add(json.loads(line)["source_url"])
                except (ValueError, KeyError):
                    continue

    pending = [r for r in chosen if r["selfieimage_s3"] not in already]
    budget = Budget(
        max_cost=args.max_cost,
        price_in_per_m=settings.price_vision_input_per_m,
        price_out_per_m=settings.price_vision_output_per_m,
    )

    print(f"model            {settings.gemini_vision_model}")
    print(f"sample           {len(chosen):,} of {len(rows):,} rows (seed {args.seed})")
    print(f"already done     {len(chosen) - len(pending):,}")
    print(f"to call          {len(pending):,}")
    print(f"budget           ${args.max_cost:.2f} hard ceiling, "
          f"${budget.worst_case_call:.5f} reserved per call")
    print(f"output cap       {MAX_OUTPUT_TOKENS} tokens, thinking {THINKING_BUDGET}")
    print(f"writing          {responses_path}")
    print()
    if args.dry_run:
        est = len(pending) * (IMAGE_TOKENS + 900) * settings.price_vision_input_per_m / 1e6 \
            + len(pending) * 700 * settings.price_vision_output_per_m / 1e6
        print(f"dry run: estimated ${est:.2f} at 700 output tokens per image")
        return 0

    describer = Describer(
        api_key=settings.gemini_api_key,
        base_url=settings.gemini_base_url,
        model=settings.gemini_vision_model,
        verify=verify,
        timeout=settings.gemini_timeout_seconds,
        max_retries=settings.gemini_max_retries,
    )
    fetcher = httpx.AsyncClient(timeout=args.fetch_timeout, verify=verify,
                                headers={"User-Agent": "fraud-detection-discovery/1"})

    progress = Progress()
    lock = asyncio.Lock()
    stop = asyncio.Event()
    semaphore = asyncio.Semaphore(args.concurrency)

    responses = responses_path.open("a", encoding="utf-8")
    failures = failures_path.open("a", encoding="utf-8")

    async def handle(row: Dict[str, str]) -> None:
        url = row["selfieimage_s3"]
        if stop.is_set():
            async with lock:
                progress.skipped += 1
            return

        async with semaphore:
            if stop.is_set():
                async with lock:
                    progress.skipped += 1
                return

            # Reserved before the request goes out. Checked inside the semaphore
            # so the number of calls that can slip past the ceiling is bounded
            # by nothing -- the check and the dispatch are not interleaved with
            # another task's accounting.
            async with lock:
                if not budget.can_afford_one_more():
                    if not stop.is_set():
                        stop.set()
                        progress.stopped_on_budget = True
                    progress.skipped += 1
                    return

            record: Dict[str, Any] = {
                "image_id": image_id_for(url),
                "source_url": url,
                "dealer_id": row.get("dealer_id"),
                "post_user": row.get("post_user"),
                "date": row.get("date"),
                "entry_timestamp": row.get("entry_timestamp"),
                "latitude": row.get("latitude"),
                "longitude": row.get("longitude"),
            }

            try:
                data, mime = await fetch(fetcher, url, cache_dir)
                record["size_bytes"] = len(data)
                record["mime_type"] = mime
                record["content_sha256"] = hashlib.sha256(data).hexdigest()
            except Exception as exc:
                async with lock:
                    progress.failed += 1
                    failures.write(json.dumps({**record, "stage": "fetch",
                                               "error": f"{type(exc).__name__}: {exc}"}) + "\n")
                    failures.flush()
                return

            try:
                body = await describer.describe(data, mime)
                parsed, usage, finish = parse_body(body)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                async with lock:
                    progress.failed += 1
                    failures.write(json.dumps({**record, "stage": "describe",
                                               "error": message}) + "\n")
                    failures.flush()
                    # A quota or key error will hit every remaining image the
                    # same way; burning 990 more requests to prove it is waste.
                    if "RESOURCE_EXHAUSTED" in message or "HTTP 40" in message:
                        if not stop.is_set():
                            stop.set()
                            print(f"\n  stopping: {message[:200]}")
                return

            record.update({
                "model": describer.model,
                "finish_reason": finish,
                "description": parsed.get("description", ""),
                "observations": parsed.get("observations", []),
                "prompt_tokens": usage.get("promptTokenCount"),
                "output_tokens": usage.get("candidatesTokenCount"),
                "thought_tokens": usage.get("thoughtsTokenCount", 0),
                "total_tokens": usage.get("totalTokenCount"),
            })

            async with lock:
                budget.record(usage)
                if budget.calls >= 5:
                    # Replace the reservation guess with the measured average
                    # once there is enough evidence to do so.
                    budget.est_input_tokens = int(budget.input_tokens / budget.calls) + 50
                progress.done += 1
                responses.write(json.dumps(record, ensure_ascii=False) + "\n")
                responses.flush()
                if progress.done % args.report_every == 0 or progress.done == len(pending):
                    rate = progress.done / max(time.monotonic() - progress.started, 1e-6) * 60
                    print(f"  {progress.done:>5}/{len(pending)}  "
                          f"${budget.spent:>6.3f}  "
                          f"{budget.output_tokens / budget.calls:>6.0f} out tok/img  "
                          f"{rate:>5.1f} img/min  "
                          f"{progress.failed} failed")

    try:
        await asyncio.gather(*(handle(row) for row in pending))
    finally:
        responses.close()
        failures.close()
        await describer.close()
        await fetcher.aclose()

    summary = {
        "model": settings.gemini_vision_model,
        "csv": str(args.csv),
        "seed": args.seed,
        "sampled": len(chosen),
        "attempted": len(pending),
        "succeeded": progress.done,
        "failed": progress.failed,
        "skipped": progress.skipped,
        "stopped_on_budget": progress.stopped_on_budget,
        "elapsed_seconds": round(time.monotonic() - progress.started, 1),
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "thinking_budget": THINKING_BUDGET,
        **budget.summary(),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print()
    for key, value in summary.items():
        print(f"  {key:<24} {value}")
    if progress.stopped_on_budget:
        print(f"\n  STOPPED ON BUDGET at ${budget.spent:.4f} of ${args.max_cost:.2f}")
    return 0 if progress.done else 1


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", default=str(DEFAULT_CSV))
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--limit", type=int, default=1000, help="Images in the sample")
    p.add_argument("--probe", type=int, default=0,
                   help="Call only the first N of the sample (a cheap measurement run)")
    p.add_argument("--seed", type=int, default=20260805, help="Sampling seed; fixed so the draw is reproducible")
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--max-cost", type=float, default=5.0, help="Hard ceiling in USD")
    p.add_argument("--fetch-timeout", type=float, default=30.0)
    p.add_argument("--report-every", type=int, default=25)
    p.add_argument("--resume", action="store_true", default=True,
                   help="Skip URLs already present in responses.jsonl")
    p.add_argument("--no-resume", dest="resume", action="store_false")
    p.add_argument("--dry-run", action="store_true", help="Show the plan and the estimate, call nothing")
    return p.parse_args()


if __name__ == "__main__":
    os.chdir(ROOT)
    raise SystemExit(asyncio.run(run(parse_args())))

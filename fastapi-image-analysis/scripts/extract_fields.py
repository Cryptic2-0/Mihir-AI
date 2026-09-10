"""Pass 2: fill the fields in docs/image_fields.md, one row per image.

Pass 1 (scripts/describe_sample.py) asked an open question and let the model
invent the attribute names. That answered "which columns" and nothing else: the
values it produced are unusable as data for two reasons.

  * Presence bias. `is_selfie` appeared in 37.5% of the 979 answers and said
    "yes" in 94% of those -- the model volunteers an attribute when it is
    noteworthy and stays silent otherwise, so a blank means "unstated", never
    "no". Every *_present name has that shape.
  * Value spread. `construction_stage` came back with 213 distinct values across
    343 observations, `lighting_condition` 81 across 976.

So this pass asks the same images a closed question. Every field is in `required`,
which forces the key to appear on every answer, and the enums are closed, which
makes the values countable. Blank now means blank.

Three ways a field can say "nothing here", and the difference matters:

  * A presence boolean (`steel_visible`, `watermark_present`) is never null. Its
    whole job is to distinguish absent-from-unstated, and a nullable boolean
    reintroduces exactly the bias this pass exists to remove.
  * A list (`materials_present`, `brands_visible`) comes back empty, not null.
    An empty list is an answer: nothing of this kind is in the picture.
  * A detail field that depends on another (`construction_stage` when nothing is
    under construction, `signboard_text` when there is no signboard) comes back
    null. Not applicable is not the same as false.

FIELDS below is the single source of truth: the response schema, the prompt's
field list and the CSV header are all generated from it, so they cannot drift
apart.

The bytes come from the pass-1 cache by default, so re-analysing the same sample
costs no S3 traffic.

Usage:
    python scripts/extract_fields.py --probe 100 --max-cost 1.00
    python scripts/extract_fields.py --probe 100 --dry-run
    python scripts/extract_fields.py --limit 1000 --max-cost 2.00 --resume
"""
import argparse
import asyncio
import base64
import csv
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from describe_sample import (  # noqa: E402
    Budget,
    fetch,
    image_id_for,
    load_rows,
    sample_rows,
    parse_body,
)

# `test data/` was deleted on 2026-09-09 (1.43 GiB: 59,183 selfies and the
# two CSV exports). This path therefore resolves to nothing until the corpus
# is rebuilt -- `scripts/download_visit_images.py` is the rebuild tool, and it
# needs a fresh export from the CRM MySQL, which is still the live source.
DEFAULT_CSV = ROOT / "test data" / "Visit images 1.csv"
DEFAULT_OUT = ROOT / "image_data" / "fields"
# Pass 1 already pulled these out of S3. Reading them again is free.
DEFAULT_CACHE = ROOT / "image_data" / "discovery" / "images"

# A closed-enum answer is far shorter than pass 1's prose -- measured 613 tokens
# on average across 94 images -- but the average is not what the cap has to
# clear. Six of those 94 ran past 2,000, which is where this started: an image
# dense with signage turns signboard_text into a wall of transcription and the
# rest of the JSON never gets written, so the whole row is lost to truncated
# JSON. The cap costs nothing when it is not reached (measured: a call capped at
# 10,000 that used 1,343 billed 1,343), so it is set to a figure no answer has
# any business exceeding rather than to a figure near the average.
MAX_OUTPUT_TOKENS = 8000

THINKING_BUDGET = 0

# Six of the first 94 answers came back as truncated JSON, and the raw text says
# why: the decoder fell into a repetition loop and emitted one token until the
# cap. Two flavours, both stopping dead on 7,990 output tokens --
# "\n\n\n\n\n..." and "SISCON TMT\nSISCON TMT\nSISCON TMT..." (a brand read off
# a signboard). Greedy decoding at temperature 0 with an unbounded string field
# to loop inside is exactly the condition for it.
#
# Measured on those five images, out of five:
#   temperature 0.0, no bound   1/5
#   maxLength only              3/5
#   temperature 0.3 only        4/5
#   maxLength + temp 0.3        4/5
#   maxLength + temp 1.0        5/5
# frequencyPenalty, the usual instrument for this, is not an option:
# gemini-2.5-flash answers it with HTTP 400, "Penalty is not enabled".
#
# So temperature is the lever that works, and temperature is also the thing this
# pass cannot afford to give up -- the same image has to produce the same row, or
# the data is not comparable across a re-run. Hence a ladder rather than a
# setting: every image is asked at 0.0 first, and only an image that truncates is
# asked again, hotter. 95% of the corpus stays reproducible and the remaining 5%
# is recovered instead of lost. The temperature that produced each row is written
# to the CSV, so a row obtained the unusual way is visible rather than implied.
TEMPERATURE_LADDER = (0.0, 0.5, 1.0)

# What a null looks like in the CSV. Empty, not the string "null": a reader
# doing `if row[col]` should see nothing there, and pandas reads it as NaN.
NULL_CELL = ""


# --- the fields -------------------------------------------------------------
#
# The spec itself now lives in app/core/image_fields.py, because the live ingest
# API asks the same questionnaire and two copies of a fifty-field spec drift.
# Everything below -- the schema, the prompt, the validator -- is generated from
# that one list, so a row produced by this script and a row produced by
# POST /api/v1/main/ingest are the same row.
from app.core.image_fields import (  # noqa: E402
    FIELDS,
    LIST_SEPARATOR,
    MODEL_FIELDS,
    PROMPT,
    RESPONSE_SCHEMA,
    validate,
)

BOOL_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "bool"]
INT_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "int"]
LIST_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "list"]


# Known before any model call, from the visit CSV and the fetch.
PROVENANCE = [
    "image_id", "source_url", "dealer_id", "post_user", "entry_timestamp",
    "visit_date", "latitude", "longitude", "size_bytes", "mime_type", "content_sha256",
]
BOOKKEEPING = [
    "vision_model", "finish_reason", "answer_temperature", "attempts",
    "prompt_tokens", "output_tokens", "thought_tokens", "total_tokens",
    "cost_usd", "analyzed_at",
]
CSV_COLUMNS = PROVENANCE + MODEL_FIELDS + BOOKKEEPING



# --- normalising one answer into one CSV row --------------------------------


def cell(value: Any) -> str:
    if value is None:
        return NULL_CELL
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return LIST_SEPARATOR.join(str(v).strip() for v in value if str(v).strip())
    text_value = str(value).strip()
    # The model occasionally writes the word rather than the JSON literal.
    return NULL_CELL if text_value.lower() in ("null", "none", "n/a", "na") else text_value


def row_for(record: Dict[str, Any]) -> Dict[str, str]:
    return {column: cell(record.get(column)) for column in CSV_COLUMNS}



# --- the call ---------------------------------------------------------------


class Extractor:
    """One generateContent call per image, with usage read back."""

    def __init__(self, api_key, base_url, model, verify, timeout, max_retries):
        self.api_key = api_key
        self.url = f"{base_url.rstrip('/')}/models/{model}:generateContent"
        self.model = model
        self.max_retries = max_retries
        self.client = httpx.AsyncClient(timeout=timeout, verify=verify)

    async def close(self):
        await self.client.aclose()

    async def extract(self, image_bytes: bytes, mime_type: str,
                      temperature: float = 0.0) -> Dict[str, Any]:
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type,
                                "data": base64.b64encode(image_bytes).decode("ascii")}},
                {"text": PROMPT},
            ]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
                "temperature": temperature,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                "thinkingConfig": {"thinkingBudget": THINKING_BUDGET},
            },
        }

        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                response = await self.client.post(self.url, params={"key": self.api_key},
                                                  json=payload)
            except httpx.RequestError as exc:
                if last:
                    # Never surface httpx's text: the URL carries the API key.
                    raise RuntimeError(f"transport: {type(exc).__name__}") from None
                await asyncio.sleep(min(2.0 ** attempt, 30.0))
                continue

            if response.status_code in (408, 429, 500, 502, 503, 504) and not last:
                retry_after = response.headers.get("Retry-After")
                delay = min(float(retry_after), 60.0) \
                    if (retry_after or "").replace(".", "", 1).isdigit() \
                    else min(2.0 ** attempt, 30.0)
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


# --- the run ----------------------------------------------------------------


@dataclass
class Progress:
    done: int = 0
    failed: int = 0
    skipped: int = 0
    invalid: int = 0
    retried: int = 0
    stopped_on_budget: bool = False
    started: float = dataclass_field(default_factory=time.monotonic)


async def run(args) -> int:
    from app.config import get_settings
    from app.core.gemini_client import _tls_verification

    settings = get_settings()
    verify = _tls_verification(settings)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(args.cache)
    answers_path = out_dir / "answers.jsonl"
    failures_path = out_dir / "failures.jsonl"
    csv_path = out_dir / "fields.csv"

    rows = load_rows(Path(args.csv))
    chosen = sample_rows(rows, args.limit, args.seed)
    if args.probe:
        # The head of the same seeded draw pass 1 used, so these images are
        # already in the cache and already have a free-form answer to compare to.
        chosen = chosen[: args.probe]

    already: set = set()
    if args.resume and answers_path.exists():
        with answers_path.open("r", encoding="utf-8") as handle:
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
    # describe_sample.Budget reserves against its own output cap; this pass has
    # a different one, so the reservation is computed here.
    def one_call() -> float:
        return (budget.est_input_tokens * settings.price_vision_input_per_m
                + MAX_OUTPUT_TOKENS * settings.price_vision_output_per_m) / 1e6

    # The reservation covers every rung of the ladder, because an image that
    # truncates is billed for each attempt. Over-reserving only matters within
    # one call of the ceiling; under-reserving means the ceiling is not one.
    reserve = one_call() * len(TEMPERATURE_LADDER)

    def affordable() -> bool:
        return budget.spent + one_call() * len(TEMPERATURE_LADDER) <= budget.max_cost

    schema_json = json.dumps(RESPONSE_SCHEMA)
    print(f"model            {settings.gemini_vision_model}")
    print(f"fields           {len(FIELDS)} model-answered, {len(CSV_COLUMNS)} CSV columns")
    print(f"schema           {len(schema_json):,} chars, prompt {len(PROMPT):,} chars")
    print(f"sample           {len(chosen):,} of {len(rows):,} rows (seed {args.seed})")
    print(f"already done     {len(chosen) - len(pending):,}")
    print(f"to call          {len(pending):,}")
    print(f"cache            {cache_dir}")
    print(f"budget           ${args.max_cost:.2f} hard ceiling, ${reserve:.5f} reserved per call")
    print(f"output cap       {MAX_OUTPUT_TOKENS} tokens, thinking {THINKING_BUDGET}")
    print(f"temperature      ladder {TEMPERATURE_LADDER}, hotter only after truncation")
    print()
    if args.dry_run:
        print(PROMPT)
        print()
        print(f"worst case: {len(pending)} x ${reserve:.5f} = "
              f"${len(pending) * reserve:.2f} if every answer hits the cap")
        return 0

    extractor = Extractor(
        api_key=settings.gemini_api_key,
        base_url=settings.gemini_base_url,
        model=settings.gemini_vision_model,
        verify=verify,
        timeout=settings.gemini_timeout_seconds,
        max_retries=settings.gemini_max_retries,
    )
    fetcher = httpx.AsyncClient(timeout=args.fetch_timeout, verify=verify,
                                headers={"User-Agent": "fraud-detection-fields/1"})

    progress = Progress()
    lock = asyncio.Lock()
    stop = asyncio.Event()
    semaphore = asyncio.Semaphore(args.concurrency)
    answers = answers_path.open("a", encoding="utf-8")
    failures = failures_path.open("a", encoding="utf-8")
    complaints: List[str] = []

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
            async with lock:
                if not affordable():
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
                "entry_timestamp": row.get("entry_timestamp"),
                "visit_date": row.get("date"),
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

            # The ladder. A truncated answer is retried hotter; anything else --
            # a transport failure, a 400, a block -- is final, because a
            # different temperature will not fix it.
            parsed = usage = None
            finish = ""
            message = ""
            used_temperature = TEMPERATURE_LADDER[0]
            attempts = 0
            spent_tokens: List[Dict[str, Any]] = []

            for temperature in TEMPERATURE_LADDER:
                attempts += 1
                used_temperature = temperature
                try:
                    body = await extractor.extract(data, mime, temperature)
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}"
                    break
                try:
                    parsed, usage, finish = parse_body(body)
                    message = ""
                    break
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}"
                    # Billed whether or not it parsed. A 7,990-token runaway
                    # costs two cents and has to show up in the total.
                    spent_tokens.append(body.get("usageMetadata") or {})
                    if "MAX_TOKENS" not in message:
                        break

            async with lock:
                for wasted in spent_tokens:
                    budget.record(wasted)

            if parsed is None or usage is None:
                async with lock:
                    progress.failed += 1
                    failures.write(json.dumps({**record, "stage": "extract",
                                               "attempts": attempts,
                                               "error": message}) + "\n")
                    failures.flush()
                    if "RESOURCE_EXHAUSTED" in message or "HTTP 40" in message:
                        if not stop.is_set():
                            stop.set()
                            print(f"\n  stopping: {message[:200]}")
                return

            problems = validate(parsed)
            billed_out = int(usage.get("candidatesTokenCount") or 0) \
                + int(usage.get("thoughtsTokenCount") or 0)
            record.update({
                **{name: parsed.get(name) for name in MODEL_FIELDS},
                "vision_model": extractor.model,
                "finish_reason": finish,
                "prompt_tokens": usage.get("promptTokenCount"),
                "output_tokens": usage.get("candidatesTokenCount"),
                "thought_tokens": usage.get("thoughtsTokenCount", 0),
                "total_tokens": usage.get("totalTokenCount"),
                "cost_usd": round((int(usage.get("promptTokenCount") or 0)
                                   * settings.price_vision_input_per_m
                                   + billed_out * settings.price_vision_output_per_m) / 1e6, 8),
                "answer_temperature": used_temperature,
                "attempts": attempts,
                "analyzed_at": args.now,
                "schema_problems": problems,
            })

            async with lock:
                budget.record(usage)
                if attempts > 1:
                    progress.retried += 1
                if budget.calls >= 5:
                    budget.est_input_tokens = int(budget.input_tokens / budget.calls) + 50
                progress.done += 1
                if problems:
                    progress.invalid += 1
                    complaints.extend(problems)
                answers.write(json.dumps(record, ensure_ascii=False) + "\n")
                answers.flush()
                if progress.done % args.report_every == 0 or progress.done == len(pending):
                    rate = progress.done / max(time.monotonic() - progress.started, 1e-6) * 60
                    print(f"  {progress.done:>5}/{len(pending)}  "
                          f"${budget.spent:>6.3f}  "
                          f"{budget.output_tokens / budget.calls:>6.0f} out tok/img  "
                          f"{rate:>5.1f} img/min  "
                          f"{progress.failed} failed  {progress.retried} retried  {progress.invalid} off-schema")

    try:
        await asyncio.gather(*(handle(row) for row in pending))
    finally:
        answers.close()
        failures.close()
        await extractor.close()
        await fetcher.aclose()

    # The CSV is rebuilt from the whole JSONL rather than appended to, so it is
    # always consistent with the answers on disk even across resumed runs.
    written = 0
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        with answers_path.open("r", encoding="utf-8") as source:
            for line in source:
                try:
                    writer.writerow(row_for(json.loads(line)))
                    written += 1
                except ValueError:
                    continue

    from collections import Counter
    summary = {
        "model": settings.gemini_vision_model,
        "seed": args.seed,
        "sampled": len(chosen),
        "attempted": len(pending),
        "succeeded": progress.done,
        "failed": progress.failed,
        "off_schema_answers": progress.invalid,
        "needed_a_retry": progress.retried,
        "skipped": progress.skipped,
        "stopped_on_budget": progress.stopped_on_budget,
        "elapsed_seconds": round(time.monotonic() - progress.started, 1),
        "model_fields": len(FIELDS),
        "csv_columns": len(CSV_COLUMNS),
        "csv_rows": written,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "thinking_budget": THINKING_BUDGET,
        "temperature_ladder": list(TEMPERATURE_LADDER),
        "schema_chars": len(schema_json),
        "prompt_chars": len(PROMPT),
        **budget.summary(),
    }
    if budget.calls:
        summary["projected_1000_images_usd"] = round(budget.spent / budget.calls * 1000, 4)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print()
    for key, value in summary.items():
        print(f"  {key:<28} {value}")
    if complaints:
        print(f"\n  schema complaints ({len(complaints)} total, top 15):")
        for problem, n in Counter(complaints).most_common(15):
            print(f"    {n:4d}  {problem}")
    if progress.stopped_on_budget:
        print(f"\n  STOPPED ON BUDGET at ${budget.spent:.4f} of ${args.max_cost:.2f}")
    return 0 if progress.done else 1


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", default=str(DEFAULT_CSV))
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--cache", default=str(DEFAULT_CACHE),
                   help="Image byte cache; defaults to the pass-1 cache, so no S3 traffic")
    p.add_argument("--limit", type=int, default=1000, help="Size of the seeded draw")
    p.add_argument("--probe", type=int, default=0, help="Call only the first N of that draw")
    p.add_argument("--seed", type=int, default=20260805,
                   help="Must match pass 1 for the cache to hit")
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--max-cost", type=float, default=1.0, help="Hard ceiling in USD")
    p.add_argument("--fetch-timeout", type=float, default=30.0)
    p.add_argument("--report-every", type=int, default=10)
    p.add_argument("--now", default="", help="Value written to analyzed_at")
    p.add_argument("--resume", action="store_true", default=True)
    p.add_argument("--no-resume", dest="resume", action="store_false")
    p.add_argument("--dry-run", action="store_true", help="Print the prompt and the worst case")
    return p.parse_args()


if __name__ == "__main__":
    os.chdir(ROOT)
    raise SystemExit(asyncio.run(run(parse_args())))

"""Run the same field-extraction questionnaire past several models and diff the answers.

The 100-image run in `extract_fields.py` proves gemini-2.5-flash can fill the
schema. It does not prove the answers are *right* -- there is no ground truth
for "is this a construction site", and one model agreeing with itself says
nothing. Two models disagreeing, on the other hand, is evidence: it localises
the fields where the schema is ambiguous or the picture genuinely is.

So this sends one identical payload -- same prompt, same responseSchema, same
temperature 0.0 -- to each model in MODELS and reports, per field, how often
they landed on the same answer. Cheap fields that everyone agrees on are safe
to trust from the cheap model. Fields where the models split are the ones that
need either a tighter definition or a better model.

Cost is the other half of the question, so every call's usage is billed at that
model's own published rate and reported per model.

Usage:
    python scripts/compare_models.py --limit 5
    python scripts/compare_models.py --limit 5 --models gemini-2.5-flash,gemini-3.5-flash
    python scripts/compare_models.py --limit 5 --max-cost 0.10 --dry-run
"""
import argparse
import asyncio
import base64
import csv
import json
import sys
from collections import Counter
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import get_settings                      # noqa: E402
from app.core.gemini_client import _tls_verification     # noqa: E402
from describe_sample import fetch, image_id_for, parse_body  # noqa: E402
from extract_fields import (                             # noqa: E402
    BOOL_FIELDS,
    INT_FIELDS,
    LIST_FIELDS,
    LIST_SEPARATOR,
    MODEL_FIELDS,
    PROMPT,
    RESPONSE_SCHEMA,
    validate,
)

DEFAULT_FIELDS_CSV = ROOT / "image_data" / "fields" / "fields.csv"
DEFAULT_OUT = ROOT / "image_data" / "compare"
DEFAULT_CACHE = ROOT / "image_data" / "discovery" / "images"

MAX_OUTPUT_TOKENS = 8000
TEMPERATURE = 0.0


@dataclass(frozen=True)
class Model:
    """A candidate, with its own published token rates.

    Rates are USD per 1M tokens, standard (non-batch) tier, read from Google's
    pricing page on 2026-08-05. Thinking tokens bill at the output rate, which
    is why every call below asks for zero of them.
    """
    name: str
    price_in_per_m: float
    price_out_per_m: float
    label: str


# The three the spend-cap arithmetic came down to: the model already in
# production, a newer generation at exactly the same price, and the premium
# tier at 5x the output rate. If the same-price newer model is no worse, it is
# a free upgrade; if the 5x model is no better, the question is settled.
MODELS: Dict[str, Model] = {
    m.name: m for m in [
        Model("gemini-2.5-flash",      0.30, 2.50, "2.5 Flash (current)"),
        Model("gemini-3.5-flash-lite", 0.30, 2.50, "3.5 Flash-Lite (same price)"),
        Model("gemini-3.5-flash",      1.50, 9.00, "3.5 Flash (premium)"),
    ]
}
DEFAULT_MODELS = list(MODELS)


# --- the call ---------------------------------------------------------------


class Caller:
    """One generateContent call per (image, model).

    Gemini 3.x replaced `thinkingBudget` with `thinkingLevel`, and rejects the
    old field with a 400. Rather than hard-code which generation uses which,
    the first call per model tries each form and remembers what stuck -- the
    comparison is meaningless if one model is silently allowed to think and
    another is not, since thought tokens bill at the output rate.
    """

    THINKING_FORMS = [
        {"thinkingConfig": {"thinkingBudget": 0}},
        {"thinkingConfig": {"thinkingLevel": "low"}},
        {},
    ]

    def __init__(self, api_key, base_url, verify, timeout, max_retries):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.client = httpx.AsyncClient(timeout=timeout, verify=verify)
        self.thinking: Dict[str, Dict[str, Any]] = {}

    async def close(self):
        await self.client.aclose()

    def _payload(self, image_bytes: bytes, mime_type: str, thinking: Dict[str, Any]):
        return {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type,
                                "data": base64.b64encode(image_bytes).decode("ascii")}},
                {"text": PROMPT},
            ]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": RESPONSE_SCHEMA,
                "temperature": TEMPERATURE,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                **thinking,
            },
        }

    async def resolve_thinking(self, model: str, image_bytes: bytes, mime_type: str) -> str:
        """Find the thinking-off spelling this model accepts. Costs one call."""
        if model in self.thinking:
            return json.dumps(self.thinking[model])
        url = f"{self.base_url}/models/{model}:generateContent"
        for form in self.THINKING_FORMS:
            try:
                response = await self.client.post(
                    url, params={"key": self.api_key},
                    json=self._payload(image_bytes, mime_type, form))
            except httpx.RequestError as exc:
                # Never surface httpx's text: the URL carries the API key.
                raise RuntimeError(f"transport: {type(exc).__name__}") from None
            if response.status_code == 200:
                self.thinking[model] = form
                return json.dumps(form)
            if response.status_code != 400:
                break
        self.thinking[model] = {}
        return "{}"

    async def call(self, model: str, image_bytes: bytes, mime_type: str) -> Dict[str, Any]:
        url = f"{self.base_url}/models/{model}:generateContent"
        payload = self._payload(image_bytes, mime_type, self.thinking.get(model, {}))

        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                response = await self.client.post(url, params={"key": self.api_key},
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


# --- comparison -------------------------------------------------------------


def normalise(name: str, value: Any) -> str:
    """Collapse a field value to the string two models must match on.

    Lists are order-insensitive and case-insensitive: two models that both saw
    bricks and cement have agreed, whatever order they listed them in. Free
    text is case-folded and whitespace-collapsed for the same reason -- the
    question is whether they read the same sign, not the same capitalisation.
    """
    if value is None:
        return "∅"                       # explicit null, not the empty string
    if name in LIST_FIELDS:
        parts = sorted(str(v).strip().casefold() for v in value if str(v).strip())
        return LIST_SEPARATOR.join(parts) if parts else "[]"
    if name in BOOL_FIELDS:
        return "true" if value else "false"
    if name in INT_FIELDS:
        return str(value)
    return " ".join(str(value).split()).casefold()


# Free-text fields are compared but never scored as "disagreements" in the
# headline: two models transcribing the same signboard will differ on a comma,
# and calling that a divergence would drown the categorical fields that matter.
TEXT_FIELDS = [f for f in MODEL_FIELDS
               if f not in LIST_FIELDS and f not in BOOL_FIELDS and f not in INT_FIELDS
               and f not in ("primary_subject",)]
CATEGORICAL = [f for f in MODEL_FIELDS if f not in TEXT_FIELDS]


def agreement_rows(answers: Dict[Tuple[str, str], Dict[str, Any]],
                   images: List[str], models: List[str]) -> List[Dict[str, str]]:
    rows = []
    for name in MODEL_FIELDS:
        for image in images:
            seen = {}
            for model in models:
                answer = answers.get((image, model))
                if answer is None:
                    continue
                seen[model] = normalise(name, answer.get(name))
            if len(seen) < 2:
                continue
            distinct = len(set(seen.values()))
            row = {"field": name, "image": image,
                   "distinct": str(distinct),
                   "unanimous": "yes" if distinct == 1 else "no",
                   "kind": "text" if name in TEXT_FIELDS else "categorical"}
            for model in models:
                raw = answers.get((image, model), {}).get(name, "—")
                if isinstance(raw, list):
                    raw = LIST_SEPARATOR.join(str(v) for v in raw) or "[]"
                row[model] = "" if raw is None else str(raw)[:300]
            rows.append(row)
    return rows


# --- the run ----------------------------------------------------------------


def pick_images(path: Path, limit: int) -> List[Dict[str, str]]:
    """One image per primary_subject, richest first.

    Spreading the sample across subjects is what makes a 5-image comparison
    worth anything: five construction sites would only test one branch of the
    schema, and the conditional fields would all be null in every answer.
    """
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    if not rows:
        raise SystemExit(f"no rows in {path}")
    by_subject: Dict[str, List[Dict[str, str]]] = {}
    for row in rows:
        by_subject.setdefault(row.get("primary_subject", ""), []).append(row)

    def richness(row):
        return -(len(row.get("signboard_text", "")) + 3 * len(row.get("brands_visible", "")))

    order = sorted(by_subject, key=lambda s: -len(by_subject[s]))
    picked = []
    while order and len(picked) < limit:
        for subject in list(order):
            bucket = sorted(by_subject[subject], key=richness)
            if not bucket:
                order.remove(subject)
                continue
            picked.append(bucket.pop(0))
            by_subject[subject] = bucket
            if len(picked) >= limit:
                break
    return picked


@dataclass
class Tally:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    failures: List[str] = dc_field(default_factory=list)
    off_schema: int = 0
    finishes: Counter = dc_field(default_factory=Counter)
    per_image_out: List[int] = dc_field(default_factory=list)

    def cost(self, model: Model) -> float:
        return (self.input_tokens * model.price_in_per_m
                + self.output_tokens * model.price_out_per_m) / 1e6


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--limit", type=int, default=5, help="How many images to compare")
    p.add_argument("--models", default=",".join(DEFAULT_MODELS),
                   help="Comma-separated model ids; must be keys of MODELS")
    p.add_argument("--fields-csv", type=Path, default=DEFAULT_FIELDS_CSV,
                   help="Existing extraction output, used to pick a spread of subjects")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    p.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    p.add_argument("--max-cost", type=float, default=0.15,
                   help="Hard USD ceiling; the run stops rather than crossing it")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("--max-retries", type=int, default=3)
    p.add_argument("--dry-run", action="store_true",
                   help="Price the run and exit without calling the API")
    return p.parse_args()


async def run(args) -> int:
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    unknown = [m for m in models if m not in MODELS]
    if unknown:
        raise SystemExit(f"unknown model(s): {', '.join(unknown)}\nknown: {', '.join(MODELS)}")

    picked = pick_images(args.fields_csv, args.limit)
    urls = [row["source_url"] for row in picked]

    # Price it before spending anything. Input is the measured 2,223 tokens the
    # 100-image run billed; output is its median 646, rounded up. One extra
    # call per model is budgeted for probing the thinking-config spelling.
    est_in, est_out = 2250, 700
    estimate = 0.0
    print(f"Comparing {len(urls)} images across {len(models)} models "
          f"({len(urls) * len(models)} calls)\n")
    print(f"  {'model':<24} {'in $/M':>7} {'out $/M':>8} {'est. cost':>10}")
    for name in models:
        model = MODELS[name]
        calls = len(urls) + 1
        cost = calls * (est_in * model.price_in_per_m + est_out * model.price_out_per_m) / 1e6
        estimate += cost
        print(f"  {name:<24} {model.price_in_per_m:>7.2f} {model.price_out_per_m:>8.2f} "
              f"{cost:>10.4f}")
    print(f"  {'':<24} {'':>7} {'TOTAL':>8} {estimate:>10.4f}   (ceiling ${args.max_cost:.2f})")
    if estimate > args.max_cost:
        raise SystemExit(f"\nestimate ${estimate:.4f} exceeds --max-cost ${args.max_cost:.2f}")
    if args.dry_run:
        print("\ndry run; nothing called")
        return 0

    settings = get_settings()
    verify = _tls_verification(settings)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    caller = Caller(settings.gemini_api_key, settings.gemini_base_url, verify,
                    args.timeout, args.max_retries)
    fetcher = httpx.AsyncClient(timeout=60.0, verify=verify)

    tallies = {name: Tally() for name in models}
    answers: Dict[Tuple[str, str], Dict[str, Any]] = {}
    raw_path = args.out_dir / "answers.jsonl"
    raw = raw_path.open("w", encoding="utf-8")

    try:
        images = []
        for url in urls:
            data, mime = await fetch(fetcher, url, args.cache_dir)
            images.append((url, data, mime))
        print(f"\n{len(images)} images fetched ({sum(len(d) for _, d, _ in images) / 1024:.0f} KB, "
              f"from cache where present)\n")

        for name in models:
            model = MODELS[name]
            tally = tallies[name]
            spelling = await caller.resolve_thinking(name, images[0][1], images[0][2])
            print(f"{name:<24} thinking-off config: {spelling}")

            results = await asyncio.gather(
                *(caller.call(name, data, mime) for _, data, mime in images),
                return_exceptions=True)

            for (url, _, _), result in zip(images, results):
                tally.calls += 1
                if isinstance(result, BaseException):
                    tally.failures.append(f"{image_id_for(url)}: "
                                          f"{type(result).__name__}: {result}")
                    continue
                usage = result.get("usageMetadata") or {}
                thoughts = int(usage.get("thoughtsTokenCount") or 0)
                out = int(usage.get("candidatesTokenCount") or 0)
                tally.input_tokens += int(usage.get("promptTokenCount") or 0)
                tally.output_tokens += out + thoughts
                tally.thought_tokens += thoughts
                tally.per_image_out.append(out + thoughts)
                try:
                    parsed, _, finish = parse_body(result)
                except Exception as exc:
                    tally.failures.append(f"{image_id_for(url)}: {type(exc).__name__}: {exc}")
                    continue
                tally.finishes[finish or "?"] += 1
                problems = validate(parsed)
                if problems:
                    tally.off_schema += 1
                answers[(url, name)] = parsed
                raw.write(json.dumps({"source_url": url, "model": name,
                                      "finish_reason": finish, "problems": problems,
                                      "usage": usage, "answer": parsed},
                                     ensure_ascii=False) + "\n")

            spent = sum(tallies[n].cost(MODELS[n]) for n in models)
            ok = tally.calls - len(tally.failures)
            print(f"{'':<24} {ok}/{tally.calls} ok, "
                  f"{tally.output_tokens} output tokens, ${tally.cost(model):.4f}  "
                  f"(running ${spent:.4f})")
            if spent > args.max_cost:
                print(f"\nstopping: ${spent:.4f} crossed the ${args.max_cost:.2f} ceiling")
                break
    finally:
        raw.close()
        await caller.close()
        await fetcher.aclose()

    return report(args, urls, models, tallies, answers)


def report(args, urls, models, tallies, answers) -> int:
    rows = agreement_rows(answers, urls, models)
    grid = args.out_dir / "agreement.csv"
    with grid.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["field", "kind", "image", "distinct",
                                                    "unanimous"] + models)
        writer.writeheader()
        for row in rows:
            row = dict(row)
            row["image"] = image_id_for(row["image"])
            writer.writerow(row)

    def rate(kind):
        subset = [r for r in rows if r["kind"] == kind]
        agreed = sum(1 for r in subset if r["unanimous"] == "yes")
        return agreed, len(subset)

    cat_ok, cat_n = rate("categorical")
    txt_ok, txt_n = rate("text")

    print("\n" + "=" * 78)
    print("COST")
    print("=" * 78)
    print(f"  {'model':<24} {'calls':>5} {'in':>8} {'out':>8} {'think':>6} "
          f"{'$ run':>8} {'$/image':>9} {'$/1000':>8}")
    total = 0.0
    for name in models:
        model, tally = MODELS[name], tallies[name]
        cost = tally.cost(model)
        total += cost
        ok = max(tally.calls - len(tally.failures), 1)
        print(f"  {name:<24} {tally.calls:>5} {tally.input_tokens:>8} "
              f"{tally.output_tokens:>8} {tally.thought_tokens:>6} "
              f"{cost:>8.4f} {cost / ok:>9.5f} {cost / ok * 1000:>8.2f}")
    print(f"  {'':<24} {'':>5} {'':>8} {'':>8} {'TOTAL':>6} {total:>8.4f}")

    print("\n" + "=" * 78)
    print("AGREEMENT  (all models identical on the same image)")
    print("=" * 78)
    if cat_n:
        print(f"  categorical (enum/bool/int/list): {cat_ok}/{cat_n} "
              f"= {cat_ok / cat_n * 100:.1f}%")
    if txt_n:
        print(f"  free text (transcriptions):       {txt_ok}/{txt_n} "
              f"= {txt_ok / txt_n * 100:.1f}%")

    splits = Counter(r["field"] for r in rows
                     if r["kind"] == "categorical" and r["unanimous"] == "no")
    if splits:
        print("\n  fields the models split on (categorical only):")
        for name, count in splits.most_common(20):
            print(f"    {name:<32} {count}/{len(urls)} images")

    summary = {
        "images": len(urls),
        "models": models,
        "cost_usd": round(total, 6),
        "per_model": {
            name: {
                "calls": tallies[name].calls,
                "input_tokens": tallies[name].input_tokens,
                "output_tokens": tallies[name].output_tokens,
                "thought_tokens": tallies[name].thought_tokens,
                "failures": tallies[name].failures,
                "off_schema_answers": tallies[name].off_schema,
                "finish_reasons": dict(tallies[name].finishes),
                "output_tokens_per_image": sorted(tallies[name].per_image_out),
                "cost_usd": round(tallies[name].cost(MODELS[name]), 6),
                "cost_per_1000_usd": round(
                    tallies[name].cost(MODELS[name])
                    / max(tallies[name].calls - len(tallies[name].failures), 1) * 1000, 4),
            } for name in models
        },
        "agreement": {
            "categorical": {"agreed": cat_ok, "compared": cat_n},
            "text": {"agreed": txt_ok, "compared": txt_n},
            "split_fields": dict(splits),
        },
    }
    (args.out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n  answers   {args.out_dir / 'answers.jsonl'}")
    print(f"  grid      {grid}")
    print(f"  summary   {args.out_dir / 'summary.json'}")
    return 0


def main():
    raise SystemExit(asyncio.run(run(parse_args())))


if __name__ == "__main__":
    main()

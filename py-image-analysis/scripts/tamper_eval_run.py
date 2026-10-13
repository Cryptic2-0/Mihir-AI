"""Run the shipped tamper check over the labelled set and keep every answer.

    python scripts/tamper_eval_run.py run <model> <thinking> <cap_usd> [folder-or-@list ...]
    python scripts/tamper_eval_run.py report [model ...]
    python scripts/tamper_eval_run.py shapes        the free shape check, nothing spent

Run from py-image-analysis/, after scripts/tamper_eval_set.py has built the set.
With no folders, `run` takes the whole of made/ and real/. `thinking` is what
TAMPER_THINKING would be for that model: `0` for Gemini 2.5, a level such as
`minimal` for 3.x.

It asks through `app.core.tamper_check.TamperClient` itself, with only the model
and the thinking setting swapped, so what is measured is the prompt, the schema
and the request that ship. A Pro model cannot switch thinking off: give it a
small budget (`256`) and set TAMPER_EVAL_MAX_OUTPUT=2000 so the answer still fits. One photograph at a time. Resumable: a photograph
already answered for a model is skipped, and `cap_usd` stops the run before the
next call once that model's spend reaches it.

PRICES is list price per million tokens on 2026-10-13. A model not in it cannot
be priced and is refused.

Measured 2026-10-13, prompt version 1 -- docs/tamper_check.md has the table.
"""
import asyncio
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.getcwd())

ROOT = os.environ.get("TAMPER_EVAL_DIR") or os.path.join(tempfile.gettempdir(), "tamper_eval")
OUT = os.path.join(ROOT, "results")

PRICES = {  # USD per million tokens, list, 2026-10
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-3.1-pro-preview": (2.00, 12.00),
}

def label_of(path):
    name = os.path.basename(path)
    return name.split("__")[0] if "__" in name else "real"

def files_of(args):
    found = []
    for arg in args:
        if arg.startswith("@"):
            found += [line.strip() for line in open(arg[1:], encoding="utf-8") if line.strip()]
        else:
            found += [os.path.join(arg, n) for n in sorted(os.listdir(arg)) if n.lower().endswith((".jpg", ".jpeg", ".png"))]
    return found

def load(model):
    path = os.path.join(OUT, f"{model}.jsonl")
    rows = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            row = json.loads(line)
            rows[row["file"]] = row
    return path, rows

def cost(model, row):
    price_in, price_out = PRICES[model]
    return (row["prompt_tokens"] * price_in + (row["output_tokens"] + row["thought_tokens"]) * price_out) / 1e6

async def run(model, thinking, cap, files):
    from app.core import tamper_check

    if model not in PRICES:
        raise SystemExit(f"{model} has no price in PRICES; add it before spending on it")
    client = tamper_check.TamperClient()
    client.model = model
    client.thinking = tamper_check._thinking(thinking)
    # A model that cannot switch thinking off spends it out of the same output
    # allowance, and the shipped 300 then cuts the answer short. Raised here only.
    if os.environ.get("TAMPER_EVAL_MAX_OUTPUT"):
        client.max_output_tokens = int(os.environ["TAMPER_EVAL_MAX_OUTPUT"])
    os.makedirs(OUT, exist_ok=True)
    path, done = load(model)
    spent = sum(cost(model, row) for row in done.values())
    asked = failed = 0
    with open(path, "a", encoding="utf-8") as out:
        for file in files:
            key = os.path.basename(file)
            if key in done and not done[key].get("error"):
                continue
            if spent >= cap:
                print(f"stopped at the ${cap:.2f} cap"); break
            data = open(file, "rb").read()
            mime = "image/png" if file.lower().endswith(".png") else "image/jpeg"
            started = time.perf_counter()
            found = await client.check(data, mime)
            row = {"file": key, "label": label_of(file), "model": model, "levels": found.levels,
                   "evidence": found.evidence, "error": found.error, "prompt_tokens": found.prompt_tokens,
                   "output_tokens": found.output_tokens, "thought_tokens": found.thought_tokens,
                   "ms": round((time.perf_counter() - started) * 1000)}
            out.write(json.dumps(row) + "\n"); out.flush()
            done[key] = row
            spent += cost(model, row)
            asked += 1
            failed += bool(found.error)
            if asked % 50 == 0:
                print(f"  {asked} asked, ${spent:.4f}", flush=True)
    await client.close()
    print(f"{model}: {asked} asked ({failed} failed), {len(done)} on file, ${spent:.4f} for this model")

def report(models):
    models = models or [n[:-6] for n in sorted(os.listdir(OUT)) if n.endswith(".jsonl")]
    checks = ("recaptured", "screenshot", "stamp_edited", "ai_made")
    total = 0.0
    for model in models:
        _, rows = load(model)
        rows = [r for r in rows.values()]
        spent = sum(cost(model, r) for r in rows)
        total += spent
        ok = [r for r in rows if not r.get("error")]
        tokens = sorted(r["prompt_tokens"] for r in ok) or [0]
        print(f"\n== {model}: {len(rows)} photos, {len(rows) - len(ok)} failed, ${spent:.4f} "
              f"(${spent / max(1, len(rows)):.6f} each), prompt tokens median {tokens[len(tokens) // 2]}, "
              f"thought tokens {sum(r['thought_tokens'] for r in ok)}, median {sorted(r['ms'] for r in ok)[len(ok) // 2] if ok else 0} ms")
        labels = sorted({r["label"] for r in ok}, key=lambda l: (l != "real", l))
        print(f"{'label':<20}{'n':>4}  " + "  ".join(f"{c:>14}" for c in checks) + "   any clear   any poss+")
        for label in labels:
            group = [r for r in ok if r["label"] == label]
            cells = []
            for c in checks:
                clear = sum(r["levels"][c] == "clear" for r in group)
                poss = sum(r["levels"][c] == "possible" for r in group)
                cells.append(f"{clear:>3} cl {poss:>3} po ")
            any_clear = sum(any(r["levels"][c] == "clear" for c in checks) for r in group)
            any_poss = sum(any(r["levels"][c] != "no" for c in checks) for r in group)
            print(f"{label:<20}{len(group):>4}  " + "  ".join(cells) + f"   {any_clear:>4}/{len(group):<4} {any_poss:>4}/{len(group)}")
    print(f"\ntotal across models: ${total:.4f}")

def shapes():
    """The free half over the whole set: which files have an image tool's shape."""
    from PIL import Image

    from app.core.tamper_check import tool_shape

    tally = {}
    for folder in ("real", "base", "made"):
        directory = os.path.join(ROOT, folder)
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            if not name.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            # base/ is real photographs too; only made/ carries a label in the name.
            label = label_of(name) if folder == "made" else "real"
            try:
                with Image.open(os.path.join(directory, name)) as image:
                    width, height = image.size
            except Exception:
                continue
            found = tool_shape(width, height)
            seen, hit, examples = tally.get(label, (0, 0, []))
            if found:
                examples = examples + [f"{name} {width}x{height} -> {found}"]
            tally[label] = (seen + 1, hit + bool(found), examples)
    print(f"{'label':<20}{'n':>5}{'tool shape':>12}")
    for label in sorted(tally, key=lambda one: (one != "real", one)):
        seen, hit, examples = tally[label]
        print(f"{label:<20}{seen:>5}{hit:>12}")
        for line in examples[:6]:
            print("     ", line)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "run":
        folders = sys.argv[5:] or [os.path.join(ROOT, "made"), os.path.join(ROOT, "real")]
        asyncio.run(run(sys.argv[2], sys.argv[3], float(sys.argv[4]), files_of(folders)))
    elif command == "report":
        report(sys.argv[2:])
    elif command == "shapes":
        shapes()
    else:
        raise SystemExit(__doc__)

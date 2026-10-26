"""How much Gemini has billed, adding up every call the pipeline made.

Usage:
    python scripts/spend_meter.py              # totals since the last reset
    python scripts/spend_meter.py --watch      # refresh every 5 s while tests run
    python scripts/spend_meter.py --reset      # archive the log and start from zero

Every call through GeminiHTTPClient is logged to .spend_meter.jsonl (set
SPEND_METER_PATH to move it), by the API, a script or a test alike.
"""
import argparse
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.spend_meter import DEFAULT_PATH, PATH_ENV, read_calls  # noqa: E402

INR_PER_USD = 88.0


def render(path: Path) -> str:
    calls = read_calls(path)
    if not calls:
        return f"No Gemini calls logged yet ({path})."
    rows = defaultdict(lambda: [0, 0, 0, 0.0])
    for call in calls:
        row = rows[(call.get("model", "?"), call.get("method", "?"))]
        row[0] += 1
        row[1] += int(call.get("in") or 0)
        row[2] += int(call.get("out") or 0)
        row[3] += call["usd"]
    total = sum(row[3] for row in rows.values())
    since = datetime.fromtimestamp(min(c.get("t", 0) for c in calls)).strftime("%Y-%m-%d %H:%M")
    lines = [f"Gemini spend since {since}", "",
             f"{'model':<28}{'method':<18}{'calls':>7}{'in tok':>10}{'out tok':>10}{'USD':>10}{'INR':>9}"]
    for (model, method), (n, tin, tout, usd) in sorted(rows.items(), key=lambda kv: -kv[1][3]):
        lines.append(f"{model:<28}{method:<18}{n:>7}{tin:>10}{tout:>10}{usd:>10.4f}{usd * INR_PER_USD:>9.2f}")
    lines += ["", f"{'TOTAL':<46}{len(calls):>7}{'':>20}{total:>10.4f}{total * INR_PER_USD:>9.2f}",
              f"(INR at {INR_PER_USD:.0f}/USD; embeds counted at 258 tokens, they report no usage)"]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", action="store_true", help="refresh every 5 seconds")
    parser.add_argument("--reset", action="store_true", help="archive the log and start from zero")
    args = parser.parse_args()
    path = Path(os.environ.get(PATH_ENV) or DEFAULT_PATH)

    if args.reset:
        if path.exists():
            archive = path.with_name(f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
            os.replace(path, archive)
            print(f"Archived to {archive.name}; meter is at zero.")
        else:
            print("Nothing to reset.")
        return 0
    if args.watch:
        try:
            while True:
                print("\033[2J\033[H" + render(path), flush=True)
                time.sleep(5)
        except KeyboardInterrupt:
            return 0
    print(render(path))
    return 0


if __name__ == "__main__":
    sys.exit(main())

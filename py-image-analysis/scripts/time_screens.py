"""Time what each screen asks the API for when it opens.

Read-only: every call is a GET, and nothing here writes, embeds or calls Gemini.
Each screen is a list of waves. The calls inside one wave go out together, as
the browser sends them; a wave starts only when the one before it has answered,
as the browser's own chain does. The `/history/names` wave is built from the IDs
in the list that came back, the way the screens build it.

What it reports, per screen:
- the first run (cold) and the median of the rest (warm), in milliseconds;
- the slowest call;
- how many CRM and record-database queries the server ran, from the
  `X-CRM-Queries` and `X-Record-Queries` headers when the API sends them.

    python scripts/time_screens.py                       # against 127.0.0.1:8000
    python scripts/time_screens.py --runs 5 --out logs/screens_before.json
    python scripts/time_screens.py --compare logs/screens_before.json logs/screens_after.json

The browser's own waits (a fixed 250 ms before the module and again before each
list) are not in these numbers. They are client-side and are listed separately.
"""
import argparse
import json
import statistics
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

# The screens and what each sends on open, in the order the browser sends it.
# A tuple is one wave; "names" is the follow-up built from the previous answer.
SCREENS: Dict[str, List[Any]] = {
    "module gate": [("/api/v1/stats",), ("/health?deep=true",)],
    "Verdict": [("/api/v1/compare?limit=25&flagged=true",), "names"],
    "Turned away": [("/api/v1/intake?limit=25",), "names"],
    "Pipeline": [("/api/v1/pipeline?limit=50",), "names"],
    "Stage detection": [
        ("/api/v1/progress/stages", "/api/v1/progress/floor-readings?limit=25"),
        "names",
    ],
    "Decoy": [("/api/v1/decoy/uploads?limit=50", "/api/v1/auto/status")],
    "Stage rules": [("/api/v1/rules/stages", "/api/v1/auto/status")],
}

_USER_KEYS = ("post_user", "left_post_user", "right_post_user", "emp_id")
_DEALER_KEYS = ("dealer_id", "left_dealer_id", "right_dealer_id")
_PROJECT_KEYS = ("project_id",)


def _get(base: str, path: str, timeout: float) -> Dict[str, Any]:
    started = time.perf_counter()
    status, body, crm, record = 0, None, None, None
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as response:
            status = response.status
            raw = response.read()
            crm = response.headers.get("X-CRM-Queries")
            record = response.headers.get("X-Record-Queries")
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            body = None
    except urllib.error.HTTPError as exc:
        status = exc.code
    except Exception as exc:  # noqa: BLE001 -- a timing run reports, never raises
        status = f"{type(exc).__name__}"
    return {
        "path": path,
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "status": status,
        "crm": None if crm is None else int(crm),
        "record": None if record is None else int(record),
        "body": body,
    }


def _ids(body: Any) -> Tuple[set, set, set]:
    """Every user, dealer and project id anywhere in an answer's rows."""
    users, dealers, projects = set(), set(), set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if value in (None, "", 0):
                    continue
                if key in _USER_KEYS:
                    users.add(str(value))
                elif key in _DEALER_KEYS:
                    dealers.add(str(value))
                elif key in _PROJECT_KEYS:
                    projects.add(str(value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(body)
    return users, dealers, projects


def _names_path(previous: List[Dict[str, Any]]) -> Optional[str]:
    users, dealers, projects = set(), set(), set()
    for answer in previous:
        u, d, p = _ids(answer.get("body"))
        users |= u
        dealers |= d
        projects |= p
    if not (users or dealers or projects):
        return None
    query = urllib.parse.urlencode({
        "users": ",".join(sorted(users)),
        "dealers": ",".join(sorted(dealers)),
        "projects": ",".join(sorted(projects)),
        "dealer_projects": "",
    })
    return f"/api/v1/history/names?{query}"


def open_screen(base: str, waves: List[Any], timeout: float) -> Dict[str, Any]:
    started = time.perf_counter()
    calls: List[Dict[str, Any]] = []
    previous: List[Dict[str, Any]] = []
    for wave in waves:
        if wave == "names":
            path = _names_path(previous)
            paths = (path,) if path else ()
        else:
            paths = wave
        if not paths:
            continue
        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            previous = list(pool.map(lambda p: _get(base, p, timeout), paths))
        calls.extend(previous)
    total = round((time.perf_counter() - started) * 1000, 1)
    for call in calls:
        call.pop("body", None)
    return {"total_ms": total, "calls": calls}


def _sum(calls: List[Dict[str, Any]], key: str) -> Optional[int]:
    values = [call[key] for call in calls if call.get(key) is not None]
    return sum(values) if values else None


def run(base: str, runs: int, timeout: float) -> Dict[str, Any]:
    report: Dict[str, Any] = {"base": base, "runs": runs, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "screens": {}}
    for name, waves in SCREENS.items():
        tries = [open_screen(base, waves, timeout) for _ in range(max(1, runs))]
        warm = [one["total_ms"] for one in tries[1:]] or [tries[0]["total_ms"]]
        last = tries[-1]["calls"]
        slowest = max(last, key=lambda call: call["ms"]) if last else None
        report["screens"][name] = {
            "cold_ms": tries[0]["total_ms"],
            "warm_ms": round(statistics.median(warm), 1),
            "slowest": None if slowest is None else f"{slowest['path']} {slowest['ms']} ms",
            "statuses": sorted({str(call["status"]) for one in tries for call in one["calls"]}),
            "crm_queries": _sum(last, "crm"),
            "record_queries": _sum(last, "record"),
            "calls": tries[-1]["calls"],
        }
    return report


def _print(report: Dict[str, Any]) -> None:
    print(f"{report['base']}  {report['at']}  runs={report['runs']}")
    print(f"{'screen':<17}{'cold ms':>10}{'warm ms':>10}{'CRM q':>7}{'PG q':>6}  slowest")
    for name, one in report["screens"].items():
        crm = "-" if one["crm_queries"] is None else one["crm_queries"]
        record = "-" if one["record_queries"] is None else one["record_queries"]
        bad = [s for s in one["statuses"] if s != "200"]
        note = f"  status {','.join(bad)}" if bad else ""
        print(f"{name:<17}{one['cold_ms']:>10}{one['warm_ms']:>10}{crm:>7}{record:>6}  {one['slowest']}{note}")


def _compare(before_path: str, after_path: str) -> None:
    before = json.load(open(before_path, encoding="utf-8"))["screens"]
    after = json.load(open(after_path, encoding="utf-8"))["screens"]
    print(f"{'screen':<17}{'warm before':>13}{'warm after':>12}{'CRM q before':>14}{'after':>7}")
    for name in before:
        if name not in after:
            continue
        b, a = before[name], after[name]
        print(f"{name:<17}{b['warm_ms']:>13}{a['warm_ms']:>12}"
              f"{str(b['crm_queries']):>14}{str(a['crm_queries']):>7}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--out", help="write the full report as JSON here")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args(argv)

    if args.compare:
        _compare(*args.compare)
        return 0
    report = run(args.base.rstrip("/"), args.runs, args.timeout)
    _print(report)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=1)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

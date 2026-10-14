"""Whether a site is on the priority list: no progress over a long stretch says not.

A site that has not moved on is not a fraud, and it stopped being a verdict flag
on 2026-10-14 (`verdict_model.FLAG_RULES` says why). What it is, is a site to
visit less often -- so the count is kept, and the one thing said about it is a
label on the Stage detection screen: "not on the priority list".

**The count.** The furthest stage a site has reached is a running best -- a
building does not un-build itself -- so a visit reading an earlier stage is no
progress, not a step back to start again from. From the visit that first reached
the current best, every visit with a reading counts, that one included, and the
days run from it to the latest. A visit with no reading neither counts nor resets:
nothing was learned about the site that day.

**The two numbers are the verdict rule set's settings**, `no_progress_days` and
`no_progress_visits` (60 and 3 to start), so they are changed where every other
bar is changed, published and versioned with the rules. Both must be met: three
visits in a week say nothing about a stretch, and one visit after ninety days is
a single sighting.

Pure: no I/O. The stage detection route reads the readings and the settings.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = ["NOT_ON_PRIORITY_LIST", "points_from_readings", "priority_of", "settings_of"]

NOT_ON_PRIORITY_LIST = "not_on_priority_list"

Point = Tuple[str, Optional[int]]


def _day(value: Any) -> Optional[str]:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _ordinal(day: str) -> int:
    return date.fromisoformat(day).toordinal()


def points_from_readings(readings: Iterable[Dict[str, Any]]) -> List[Point]:
    """Stage readings as `(day, stage index)` points, oldest first. Undated ones are left out."""
    from app.core.stage_model import stage_index

    points: List[Point] = []
    for reading in readings:
        day = _day(reading.get("visit_date"))
        if day is None:
            continue
        try:
            index = stage_index(reading.get("headline_stage"))
        except ValueError:
            # A stage no ladder has: it sits nowhere, like `indeterminate`.
            index = None
        points.append((day, index))
    return sorted(points, key=lambda point: point[0])


def priority_of(points: Sequence[Point], *, days: int, visits: int) -> Dict[str, Any]:
    """The label for one site, and the count behind it."""
    best_of_day: Dict[str, int] = {}
    for day, index in points:
        if day and index is not None:
            best_of_day[day] = max(best_of_day.get(day, index), index)
    if not best_of_day:
        return {"label": "", "visits_at_stage": 0, "days_at_stage": 0,
                "stage_since": None, "stage": None}

    ordered = sorted(best_of_day)
    reached: Optional[int] = None
    since = ordered[0]
    for day in ordered:
        if reached is None or best_of_day[day] > reached:
            reached, since = best_of_day[day], day
    seen = sum(1 for day in ordered if day >= since)
    span = _ordinal(ordered[-1]) - _ordinal(since)
    stalled = seen >= int(visits) and span >= int(days)
    return {
        "label": NOT_ON_PRIORITY_LIST if stalled else "",
        "visits_at_stage": seen,
        "days_at_stage": span,
        "stage_since": since,
        "stage": reached,
    }


def settings_of(rule_set: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """The two numbers, off a verdict rule set; the starting ones when it has none."""
    from app.core.verdict_rules import STARTING_RULE_SET

    held = dict(STARTING_RULE_SET["settings"])
    held.update((rule_set or {}).get("settings") or {})
    return {"days": int(held["no_progress_days"]), "visits": int(held["no_progress_visits"])}

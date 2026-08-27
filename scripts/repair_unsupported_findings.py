"""Strike the findings in `image_comparisons` that the row's own numbers refute.

Two bugs put rows on the Verdict screen's worklist that never belonged there, and
both are fixed in the code that writes new rows -- `app/core/scene_verdict.py`
and `app/core/judgement.py`. **The rows already written are not re-judged.** A
re-judgement is a `generateContent` per row against a model that would give the
same over-called answer, now corrected by the same two guards; every correction
below is arithmetic over columns the row already carries, so this costs nothing
and reaches the same place.

**The two rules, and they are the ones in the code.**

  1. `progress` is a question about one site over time. A pair whose two visit
     fixes are further apart than `SITE_CLUSTER_RADIUS_M` has no shared timeline,
     so `no_change` / `regressed` -- the `not_progressing` flag -- was a reading
     of two unrelated buildings that happened to share a rung. It becomes
     `no_earlier_photograph`, which is not a finding, and the note says how far
     apart the fixes were. See `scene_verdict.derive_progress`.

  2. `same_photo` and `reused_photograph` claim the two files are ONE
     photograph. Below `COMPARISON_PLACE_THRESHOLD` -- the bar two photographs of
     one *place* read at -- the stored readings will not carry that, and byte
     identity, equal `image_id`, is the only thing that overrules the number. The
     pair drops to the word its own cosine supports and the fraud call drops to
     `no_evidence`, which is emphatically not a finding that the visit was sound.
     0.94 across two accounts is untouched: that is the finding this service
     exists for. See `judgement._bound_identity` on why not the same bar.

Nothing else is touched. `wrong_time`, `wrong_place`, `staged_or_unrelated`, and
every `same_place` or `close` at any similarity are the model's calls to make and
this script has no opinion about them.

**`message`, `summary` and `pair_reason` are rewritten too**, because a row whose
verdict changed and whose prose still argues the old one is worse than either.
The message is rebuilt through `comparison._judged_message` -- the same function
that wrote it -- so a repaired row and a freshly judged one read identically.

Dry run by default. `--apply` writes, inside one transaction.

    python scripts/repair_unsupported_findings.py
    python scripts/repair_unsupported_findings.py --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.core.comparison import Comparison, _judged_message  # noqa: E402
from app.core.comparison_record import TABLE  # noqa: E402
from app.core.judgement import _IDENTITY_BAR, Judgement, _band_for  # noqa: E402
from app.core.record_db import get_record_db  # noqa: E402
from app.core.scene_verdict import _SAME_SITE, _elsewhere_note, site_radius_m  # noqa: E402

# Every column either rule reads or writes. Named rather than `SELECT *` so a
# column added to the table cannot quietly change what this rewrites.
_READ = (
    "comparison_id", "similarity", "verdict", "band", "band_bar", "decided_by", "judged",
    "left_image_id", "right_image_id", "left_dealer_id", "right_dealer_id",
    "left_visit_date", "right_visit_date", "distance_m", "days_apart",
    "pair", "pair_reason", "same_site", "fraud", "fraud_kind", "fraud_confidence",
    "fraud_reasons", "progress", "progress_note", "stage", "summary", "message",
)


def _number(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _word(value: Any) -> str:
    return str(value or "").strip().lower()


def _plain(value: Any) -> Any:
    """One stored value as JSON can hold it. `Decimal` is the only one that cannot."""
    return float(value) if isinstance(value, Decimal) else value


def repair_progress(row: Dict[str, Any], radius: float) -> Dict[str, Any]:
    """Rule 1. The edits for one row, or empty when the rule does not bite."""
    if _word(row.get("progress")) not in ("no_change", "regressed"):
        return {}
    metres = _number(row.get("distance_m"))
    if metres is None or metres <= radius:
        return {}

    note = _elsewhere_note(metres, radius)
    edits: Dict[str, Any] = {"progress": "no_earlier_photograph", "progress_note": note}
    # `scene_verdict._summary` pastes the progress note in verbatim for exactly
    # these two readings, so the stale sentence comes out by the same rule that
    # put it in -- and the new one goes in its place rather than being dropped,
    # which would leave the paragraph explaining a stage with no timeline.
    stale = str(row.get("progress_note") or "").strip()
    summary = str(row.get("summary") or "")
    if stale and stale in summary:
        edits["summary"] = summary.replace(stale, note, 1).strip()
    return edits


def repair_identity(row: Dict[str, Any], bar: float, thresholds: Dict[str, float]) -> Dict[str, Any]:
    """Rule 2. The edits for one row, or empty when the rule does not bite."""
    if not row.get("judged"):
        return {}
    pair, kind = _word(row.get("pair")), _word(row.get("fraud_kind"))
    if pair != "same_photo" and kind != "reused_photograph":
        return {}

    left, right = str(row.get("left_image_id") or ""), str(row.get("right_image_id") or "")
    if left and left == right:
        return {}  # byte-identical: the hash settles it and no cosine overrules it

    similarity = _number(row.get("similarity"))
    if similarity is not None and similarity >= bar:
        return {}

    seen = (
        "no candidate was named to be the same photograph as it"
        if similarity is None
        else f"the two stored readings are {similarity:.0%} alike, below the {bar:.0%} that "
             f"two photographs of one place read, let alone one photograph filed twice"
    )
    edits: Dict[str, Any] = {}
    if pair == "same_photo":
        word = _band_for(similarity, thresholds)
        edits["pair"] = word
        edits["same_site"] = _SAME_SITE.get(word, "indeterminate")
        # `verdict` IS the judgement's pair on a judged row -- see
        # `comparison.apply_judgement` -- so leaving it saying "the same
        # photograph" beside a pair that no longer does is two answers on one row.
        if _word(row.get("decided_by")) == "judgement":
            edits["verdict"] = "not_comparable" if word == "indeterminate" else word
    if kind == "reused_photograph":
        edits["fraud"] = "no_evidence"
        edits["fraud_kind"] = ""
        edits["fraud_confidence"] = 0.0
        # `merge` empties this whenever fraud is no_evidence. Same rule here.
        edits["fraud_reasons"] = ""

    overruled = "These are not one photograph filed twice: " + seen + "."
    was = str(row.get("pair_reason") or "").strip()
    edits["pair_reason"] = (f"{overruled} The model said: {was}" if was else overruled)[:300]
    return edits


def rebuilt_message(row: Dict[str, Any], edits: Dict[str, Any]) -> Optional[str]:
    """The row's one sentence, rewritten by the function that wrote it.

    None when the row was decided by the bars: `_message`'s threshold half reads
    nothing either rule changed, so rewriting it would only reformat it.
    """
    merged = {**row, **edits}
    if _word(merged.get("decided_by")) != "judgement":
        return None

    judgement = Judgement(answered=True, fields={
        "pair": merged.get("pair"),
        "pair_reason": merged.get("pair_reason"),
        "fraud": merged.get("fraud"),
        "fraud_reasons": [one for one in [str(merged.get("fraud_reasons") or "").strip()] if one],
    })
    result = Comparison(
        left_url="", right_url="",
        similarity=_number(merged.get("similarity")),
        verdict=str(merged.get("verdict") or "not_comparable"),
        band=str(merged.get("band") or ""),
        decided_by="judgement",
        judgement=judgement,
        left_dealer_id=merged.get("left_dealer_id") or None,
        right_dealer_id=merged.get("right_dealer_id") or None,
        distance_m=_number(merged.get("distance_m")),
        days_apart=merged.get("days_apart"),
    )
    return _judged_message(result)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write the repairs. Without it, nothing is written.")
    parser.add_argument("--radius-m", type=float, default=None,
                        help="override SITE_CLUSTER_RADIUS_M for rule 1")
    parser.add_argument("--undo", default=None,
                        help="where the previous values go. Default logs/repair-undo.json")
    args = parser.parse_args()

    settings = get_settings()
    radius = site_radius_m(args.radius_m)
    thresholds = {
        "same": float(settings.comparison_same_threshold),
        "place": float(settings.comparison_place_threshold),
        "close": float(settings.comparison_close_threshold),
    }
    # The same bar the guard uses, read off the same name, so the repaired rows
    # and every row written from now on cannot be drawn at two different lines.
    bar = thresholds[_IDENTITY_BAR]
    print(f"one site is {radius:,.0f} m across; a claim of one photograph needs {bar:.0%}\n")

    db = get_record_db()
    rows = db.select(f"SELECT {', '.join(_READ)} FROM {TABLE}")
    print(f"{len(rows):,} row(s) in {TABLE}\n")

    planned: List[tuple] = []
    for row in rows:
        edits: Dict[str, Any] = {}
        edits.update(repair_progress(row, radius))
        edits.update(repair_identity(row, bar, thresholds))
        if not edits:
            continue
        message = rebuilt_message(row, edits)
        if message is not None and message != row.get("message"):
            edits["message"] = message
        planned.append((row, edits))

    if not planned:
        print("nothing to repair.")
        return 0

    for row, edits in planned:
        print(f"{row['comparison_id'][:12]}  "
              f"{_number(row.get('similarity')) or 0:.4f} alike, "
              f"{(_number(row.get('distance_m')) or 0) / 1000:,.1f} km apart")
        for column in sorted(edits):
            if column in ("message", "summary", "pair_reason"):
                print(f"    {column:18} rewritten")
                continue
            print(f"    {column:18} {row.get(column)!r} -> {edits[column]!r}")

    print(f"\n{len(planned):,} row(s) to repair.")
    if not args.apply:
        print("dry run: nothing written. Re-run with --apply.")
        return 0

    # Every column about to be overwritten, as it stands, before anything is
    # written. These rows cannot be recovered by re-running anything -- the
    # original values are a model's answers and getting them back would mean
    # buying them again -- so the old value goes to disk first, always.
    undo = Path(args.undo or (Path(__file__).resolve().parents[1] / "logs" / "repair-undo.json"))
    undo.parent.mkdir(parents=True, exist_ok=True)
    undo.write_text(json.dumps([
        {"comparison_id": row["comparison_id"],
         "was": {column: _plain(row.get(column)) for column in edits}}
        for row, edits in planned
    ], indent=2), encoding="utf-8")
    print(f"previous values written to {undo}")

    with db.transaction() as cursor:
        for row, edits in planned:
            columns = sorted(edits)
            cursor.execute(
                f"UPDATE {TABLE} SET {', '.join(f'{c} = %s' for c in columns)} "
                f"WHERE comparison_id = %s",
                tuple(edits[c] for c in columns) + (row["comparison_id"],),
            )
    print(f"written: {len(planned):,} row(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

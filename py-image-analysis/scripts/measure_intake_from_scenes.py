"""Can the fifty-eight-field questionnaire answer the front door's four questions?

The two-phase ingest puts `embed + scenes` AHEAD of the intake accept/reject, and
that reordering only pays for itself if the verdict can be *derived* from the
questionnaire the probe already bought rather than bought a second time. One pass
is $0.002828; two is $0.003604. This script is the measurement that decides which
of those the pipeline runs, and it spends nothing: both sides are already on disk.

**What it compares.** `image_intake` holds what the purpose-built intake call
concluded, field by field -- `legibility`, `frame_has_content`,
`shows_construction`, `selfie_framing`, `work_framing`, `building_framing` -- and
those six fields are the entire input to `intake_model.REUPLOAD_RULES`.
`image_scenes` holds the fifty-eight answers for the same photograph, joined on
`image_id`. So the question is not a matter of opinion: for every image that has
both, derive the six from the fifty-eight, run the real rule table over them, and
count how often the answer is the same one the service actually acted on.

**Two of the six have no counterpart, and that is the finding this script exists
to quantify.** `legibility` maps onto `image_quality` and `image_usable`,
`shows_construction` onto `construction_present` and `primary_subject`, and
`selfie_framing` onto `is_selfie` -- those are close enough to argue about only at
the edges. But the questionnaire never asks either framing question:

  * `work_framing` -- is enough of the WORK in frame to say what stage it is at.
    The `close_up_only` rule reads it, `INTAKE_REQUIRE_WORK_IN_FRAME` is ON, and
    on the replayed corpus it is the rule that carries most refusals. There is no
    field for it.
  * `building_framing` -- is the building whole in the frame. Read by
    `building_incomplete`, which is OFF in this deployment, so it costs nothing
    today; it would cost something the moment somebody turns it on.

For `work_framing` the questionnaire offers only proxies, and it offers them by
accident: three field notes in `image_fields.py` say in so many words that their
value is a particular thing "for a close-up" -- `footprint_band` goes
`indeterminate`, `floor_stages` comes back empty, `storeys_visible` comes back
null. So the script tries those proxies, separately and together, and reports how
well each predicts the answer the intake call gave. If none of them does, the
honest conclusion is that the reorder still happens and the intake call stays
where it is, and the reorder is then bought for the free challenge rather than for
the saved call.

**It also reports how well-populated the proxy fields are**, because a proxy that
is blank on most rows cannot be evaluated at all, let alone relied on -- and
`footprint_band` and `floor_stages` were added to the questionnaire late, so most
of the corpus predates them.

Usage:

    python scripts/measure_intake_from_scenes.py
    python scripts/measure_intake_from_scenes.py --limit 200 --csv out.csv

Read-only. It writes nothing to the database and calls no model.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.core.intake_model import REUPLOAD_RULES, reasons_for, verdict_for
from app.core.record_db import RecordDatabaseError, get_record_db

# The six fields the rule table reads, and nothing else. Named here so a rule
# added to `intake_model` with a seventh input fails loudly in `_check_inputs`
# rather than being quietly ignored by a mapping that never learned about it.
RULE_INPUTS = (
    "legibility",
    "frame_has_content",
    "shows_construction",
    "selfie_framing",
    "work_framing",
    "building_framing",
)

# What the intake enums actually hold, read off the live table rather than off the
# prompt: `legibility` passes as `clear`, not `legible`, and a mapping written
# against the wrong spelling would refuse every photograph in the corpus.
LEGIBILITY_PASS = "clear"
LEGIBILITY_BLURRED = "blurred"
LEGIBILITY_UNREADABLE = "unreadable"

SELFIE_FAIL = "selfie"
SELFIE_PASS = "people_in_frame"
SELFIE_NONE = "no_people"

WORK_FAIL = "one_detail_only"
WORK_PASS = "site_view"

# The `building_framing` values `building_incomplete` refuses. Kept in step with
# the rule by hand; `_check_inputs` cannot catch a drift here, so this is the one
# constant in the file worth re-reading when that rule changes.
BUILDING_FAIL = ("top_cut_off", "base_cut_off", "top_and_base_cut_off")
BUILDING_PASS = "whole_building"


def _bool(value: Any) -> Optional[bool]:
    """SMALLINT NULL as three states. NULL is not False and never becomes it."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        text = str(value).strip().lower()
        if text in ("true", "t", "yes"):
            return True
        if text in ("false", "f", "no"):
            return False
        return None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _present(value: Any) -> bool:
    """Whether the questionnaire actually answered this field.

    An empty string is how every unanswered enum and every unanswered list is
    stored here, so it is indistinguishable from a field the probe was never
    asked -- which is exactly the case for the fields added under the floor-stage
    work. Counting these is the difference between "the proxy disagrees" and "the
    proxy was never available".
    """
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip() not in ("", "[]", "{}", "null", "none")
    return True


# --- the mapping ---------------------------------------------------------------


def derive(scene: Dict[str, Any], *, close_up_rule: str) -> Dict[str, Any]:
    """The six rule inputs, read out of the fifty-eight scene answers.

    `close_up_rule` picks which proxy stands in for `work_framing`, because that
    is the whole open question and the script measures each candidate rather than
    picking one:

        none        never fire `close_up_only`. The floor: what agreement looks
                    like if the questionnaire simply cannot answer it.
        footprint   `footprint_band == 'indeterminate'`
        floors      `floor_stages` empty
        storeys     `storeys_visible` null
        all_three   all three at once -- the strictest, so the fewest false
                    refusals and the most missed ones
        any_of      any one of them -- the loosest
    """
    usable = _bool(scene.get("image_usable"))
    quality = _text(scene.get("image_quality"))

    # --- legibility and frame_has_content ---------------------------------
    #
    # `image_usable` is documented as "false only when there is genuinely nothing
    # to judge", which is the same sentence `frame_has_content` was written for.
    # `slightly_soft` is deliberately NOT blurred: the intake call accepts a
    # slightly soft photograph and refusing it here would invent refusals the
    # service never made.
    if usable is False:
        legibility = LEGIBILITY_UNREADABLE
    elif quality in ("blurry", "very_blurry"):
        legibility = LEGIBILITY_BLURRED
    else:
        legibility = LEGIBILITY_PASS
    frame_has_content = True if usable is None else usable

    # --- shows_construction -----------------------------------------------
    #
    # Both fields, and the AND is the point. `construction_present` is "any
    # building work, finished or not, visible", which is true of a dealer's shop
    # with a half-built house across the road -- and that photograph is exactly
    # what `not_construction` exists to refuse. `primary_subject` is what the
    # photograph is OF, so requiring it to be the site is the stricter and truer
    # reading of the rule's own wording: "Photograph the building being built."
    present = _bool(scene.get("construction_present"))
    subject = _text(scene.get("primary_subject"))
    shows_construction = bool(present) and subject == "construction_site"

    # --- selfie_framing ----------------------------------------------------
    #
    # `is_selfie` is "held at arm's length, front camera, subject facing the
    # lens", which is the intake question almost word for word. `people_count`
    # only distinguishes the two PASSING values, and no rule reads that
    # difference -- it is carried so the CSV is readable.
    is_selfie = _bool(scene.get("is_selfie"))
    people = _int(scene.get("people_count")) or 0
    if is_selfie:
        selfie_framing = SELFIE_FAIL
    elif people > 0:
        selfie_framing = SELFIE_PASS
    else:
        selfie_framing = SELFIE_NONE

    # --- work_framing: the field with no counterpart ------------------------
    footprint_blank = not _present(scene.get("footprint_band"))
    footprint_indet = _text(scene.get("footprint_band")) == "indeterminate"
    floors_empty = not _present(scene.get("floor_stages"))
    storeys_null = _int(scene.get("storeys_visible")) is None

    signals = {
        "none": False,
        "footprint": footprint_indet,
        "floors": floors_empty,
        "storeys": storeys_null,
        "all_three": (footprint_indet and floors_empty and storeys_null),
        "any_of": (footprint_indet or floors_empty or storeys_null),
    }
    if close_up_rule not in signals:
        raise SystemExit(f"Unknown close-up proxy {close_up_rule!r}")
    work_framing = WORK_FAIL if signals[close_up_rule] else WORK_PASS

    # --- building_framing: also no counterpart -----------------------------
    #
    # Answered as the passing value on every row, deliberately. The rule that
    # reads it is OFF in this deployment, so a guess here would move the measured
    # agreement without changing anything the service does. What the report says
    # instead is how many refusals the intake call made on this rule alone --
    # which is what turning it on would cost.
    building_framing = BUILDING_PASS

    return {
        "legibility": legibility,
        "frame_has_content": frame_has_content,
        "shows_construction": shows_construction,
        "selfie_framing": selfie_framing,
        "work_framing": work_framing,
        "building_framing": building_framing,
    }


def stored_inputs(intake: Dict[str, Any]) -> Dict[str, Any]:
    """The same six fields as the intake call actually answered them."""
    return {
        "legibility": _text(intake.get("legibility")),
        "frame_has_content": _bool(intake.get("frame_has_content")),
        "shows_construction": _bool(intake.get("shows_construction")),
        "selfie_framing": _text(intake.get("selfie_framing")),
        "work_framing": _text(intake.get("work_framing")),
        "building_framing": _text(intake.get("building_framing")),
    }


def _check_inputs() -> None:
    """Fail loudly if a rule has grown an input this mapping does not know about.

    `REUPLOAD_RULES` is the only definition of a refusal and it is meant to be
    edited. A rule reading a seventh field would otherwise be silently handed a
    missing key by `derive`, take its `.get` default, and never fire -- so the
    report would say the questionnaire predicts the verdict perfectly, on a rule
    that was not being evaluated at all.
    """
    probe: Dict[str, Any] = {}

    class _Watcher(dict):
        def get(self, key, default=None):  # noqa: D102
            probe[key] = True
            return super().get(key, default)

    watcher = _Watcher({name: None for name in RULE_INPUTS})
    for rule in REUPLOAD_RULES:
        try:
            rule.fires(watcher, get_settings())
        except Exception:  # noqa: BLE001 -- a rule that raises on nulls is fine here
            pass
    unknown = sorted(set(probe) - set(RULE_INPUTS))
    if unknown:
        print(
            "WARNING: REUPLOAD_RULES now reads %s, which this mapping does not "
            "derive. The agreement below is measured with those fields absent."
            % ", ".join(unknown)
        )


# --- the run -------------------------------------------------------------------


SQL = """
SELECT i.image_id,
       i.verdict, i.primary_reason, i.reasons, i.stage,
       i.legibility, i.frame_has_content, i.shows_construction,
       i.selfie_framing, i.work_framing, i.building_framing,
       s.primary_subject, s.construction_present, s.is_selfie,
       s.image_quality, s.image_usable, s.footprint_band,
       s.storeys_visible, s.floor_stages, s.people_count
  FROM image_intake i
  JOIN image_scenes s ON s.image_id = i.image_id
 WHERE i.status = 'ok'
   AND i.verdict <> ''
 ORDER BY i.checked_at DESC
"""


def load(limit: Optional[int]) -> List[Dict[str, Any]]:
    db = get_record_db()
    sql = SQL if not limit else SQL.rstrip() + f"\n LIMIT {int(limit)}"
    return db.select(sql)


def _pct(part: int, whole: int) -> str:
    return "  n/a" if not whole else f"{100.0 * part / whole:5.1f}%"


def report(rows: List[Dict[str, Any]], *, csv_path: Optional[str]) -> int:
    settings = get_settings()
    total = len(rows)
    if not total:
        print("No image has both an intake verdict and a scene questionnaire.")
        return 1

    print(f"\n{total} photographs have both an intake verdict and a questionnaire.\n")

    # --- how much of the questionnaire is even there ----------------------
    print("PROXY AVAILABILITY -- a field blank on most rows cannot be relied on")
    print("-" * 72)
    for field in ("image_quality", "image_usable", "primary_subject",
                  "construction_present", "is_selfie", "footprint_band",
                  "floor_stages", "storeys_visible"):
        have = sum(1 for r in rows if _present(r.get(field)))
        print(f"  {field:<22} answered on {have:5d} of {total}  {_pct(have, total)}")
    print()

    # --- what the intake call itself refused on ---------------------------
    stored_verdicts = Counter(_text(r.get("verdict")) for r in rows)
    stored_reasons = Counter(
        _text(r.get("primary_reason")) for r in rows if _text(r.get("primary_reason"))
    )
    print("WHAT THE INTAKE CALL CONCLUDED")
    print("-" * 72)
    for verdict, count in stored_verdicts.most_common():
        print(f"  {verdict:<22} {count:5d}  {_pct(count, total)}")
    print("  primary reason, where it refused:")
    for reason, count in stored_reasons.most_common():
        print(f"    {reason:<20} {count:5d}  {_pct(count, total)}")
    print()

    # --- field-by-field agreement, independent of any rule ----------------
    print("FIELD AGREEMENT -- derived from the questionnaire vs what the call said")
    print("-" * 72)
    field_stats: Dict[str, Counter] = {name: Counter() for name in RULE_INPUTS}
    for row in rows:
        want = stored_inputs(row)
        got = derive(row, close_up_rule="none")
        for name in RULE_INPUTS:
            field_stats[name]["total"] += 1
            if want[name] == got[name]:
                field_stats[name]["same"] += 1
    for name in RULE_INPUTS:
        stat = field_stats[name]
        note = ""
        if name == "work_framing":
            note = "  <- no counterpart; measured with the proxy off"
        elif name == "building_framing":
            note = "  <- no counterpart; rule is OFF in this deployment"
        print(f"  {name:<22} {_pct(stat['same'], stat['total'])} agree{note}")
    print()

    # --- verdict agreement, per candidate proxy ---------------------------
    print("VERDICT AGREEMENT -- the whole rule table, per close-up proxy")
    print("-" * 72)
    print(f"  {'proxy':<12} {'agree':>7} {'missed':>8} {'invented':>9}   "
          f"{'refuse rate':>11}")
    print(f"  {'':12} {'':>7} {'refusals':>8} {'refusals':>9}   {'derived':>11}")
    best: Tuple[str, float] = ("none", -1.0)
    per_proxy: Dict[str, Dict[str, int]] = {}
    for proxy in ("none", "footprint", "floors", "storeys", "all_three", "any_of"):
        agree = missed = invented = derived_refusals = 0
        for row in rows:
            want_verdict = _text(row.get("verdict"))
            got = derive(row, close_up_rule=proxy)
            got_verdict = verdict_for(got, settings)
            if got_verdict == "reupload":
                derived_refusals += 1
            if got_verdict == want_verdict:
                agree += 1
            elif want_verdict == "reupload":
                missed += 1          # the call refused it, the questionnaire would not
            else:
                invented += 1        # the call accepted it, the questionnaire would refuse
        per_proxy[proxy] = {"agree": agree, "missed": missed,
                            "invented": invented, "refusals": derived_refusals}
        share = 100.0 * agree / total
        if share > best[1]:
            best = (proxy, share)
        print(f"  {proxy:<12} {_pct(agree, total):>7} {missed:8d} {invented:9d}   "
              f"{_pct(derived_refusals, total):>11}")
    print()
    print(f"  Best proxy: {best[0]} at {best[1]:.1f}% agreement.")
    print()

    # --- the same comparison with the POLICY CONFOUND REMOVED --------------
    #
    # `verdict` on the row is what the gate concluded ON THE DAY, under whatever
    # settings were then in force -- and they have changed since. The framing
    # re-fit turned `intake_require_whole_building` OFF, so a corpus whose
    # refusals are almost all `building_incomplete` is a record of a policy this
    # deployment no longer applies. Comparing a derived verdict against it would
    # measure the policy change and the mapping together and report the sum as
    # the mapping's error.
    #
    # So: run the CURRENT rule table over the stored fields, and compare that to
    # the current rule table over the derived fields. Both sides then answer the
    # same question under the same settings, and the only difference left is the
    # mapping -- which is the thing being decided.
    print("POLICY-NEUTRAL AGREEMENT -- today's rules over stored vs derived fields")
    print("-" * 72)
    print("  (the stored verdict was reached under older settings; this removes that)")
    print(f"  {'proxy':<12} {'agree':>7} {'missed':>8} {'invented':>9}   "
          f"{'stored says':>11}")
    neutral_best: Tuple[str, float] = ("none", -1.0)
    for proxy in ("none", "footprint", "floors", "storeys", "all_three", "any_of"):
        agree = missed = invented = stored_refusals = 0
        for row in rows:
            want = stored_inputs(row)
            want_verdict = verdict_for(want, settings)
            got_verdict = verdict_for(derive(row, close_up_rule=proxy), settings)
            if want_verdict == "reupload":
                stored_refusals += 1
            if got_verdict == want_verdict:
                agree += 1
            elif want_verdict == "reupload":
                missed += 1
            else:
                invented += 1
        share = 100.0 * agree / total
        if share > neutral_best[1]:
            neutral_best = (proxy, share)
        print(f"  {proxy:<12} {_pct(agree, total):>7} {missed:8d} {invented:9d}   "
              f"{_pct(stored_refusals, total):>11}")
    print()
    print(f"  Best proxy, policy-neutral: {neutral_best[0]} at "
          f"{neutral_best[1]:.1f}% agreement.")
    print()

    # --- per-rule, on the best proxy --------------------------------------
    print(f"PER-RULE, using the {best[0]} proxy")
    print("-" * 72)
    print(f"  {'rule':<22} {'call fired':>11} {'derived':>9} {'both':>6} {'enabled':>8}")
    for rule in REUPLOAD_RULES:
        call_fired = derived_fired = both = 0
        for row in rows:
            want = stored_inputs(row)
            got = derive(row, close_up_rule=best[0])
            a = bool(rule.fires(want, settings))
            b = bool(rule.fires(got, settings))
            call_fired += a
            derived_fired += b
            both += (a and b)
        print(f"  {rule.name:<22} {call_fired:11d} {derived_fired:9d} {both:6d} "
              f"{str(rule.enabled(settings)):>8}")
    print()

    # --- the disagreements, so they can be looked at ----------------------
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                ["image_id", "call_verdict", "derived_verdict", "kind",
                 "call_primary_reason", "derived_primary_reason"]
                + [f"call_{n}" for n in RULE_INPUTS]
                + [f"derived_{n}" for n in RULE_INPUTS]
                + ["primary_subject", "image_quality", "image_usable",
                   "footprint_band", "floor_stages", "storeys_visible"]
            )
            for row in rows:
                want_verdict = _text(row.get("verdict"))
                want = stored_inputs(row)
                got = derive(row, close_up_rule=best[0])
                got_verdict = verdict_for(got, settings)
                if got_verdict == want_verdict:
                    continue
                kind = "missed" if want_verdict == "reupload" else "invented"
                got_reasons = reasons_for(got, settings)
                writer.writerow(
                    [row.get("image_id"), want_verdict, got_verdict, kind,
                     _text(row.get("primary_reason")),
                     got_reasons[0]["rule"] if got_reasons else ""]
                    + [want[n] for n in RULE_INPUTS]
                    + [got[n] for n in RULE_INPUTS]
                    + [_text(row.get("primary_subject")), _text(row.get("image_quality")),
                       _bool(row.get("image_usable")), _text(row.get("footprint_band")),
                       _text(row.get("floor_stages")), _int(row.get("storeys_visible"))]
                )
        disagreements = total - per_proxy[best[0]]["agree"]
        print(f"Wrote {disagreements} disagreements to {csv_path}")

    # --- the conclusion, stated rather than left to be inferred -----------
    print("READ THIS")
    print("-" * 72)
    stat = per_proxy[best[0]]
    print(f"  Derived verdicts agree with the intake call on {best[1]:.1f}% of "
          f"{total} photographs.")
    print(f"  It would MISS {stat['missed']} refusals the call made "
          f"({_pct(stat['missed'], total).strip()} of the corpus) -- unusable "
          f"photographs let into the record.")
    print(f"  It would INVENT {stat['invented']} refusals the call did not make "
          f"({_pct(stat['invented'], total).strip()}) -- field visits sent back "
          f"for nothing.")
    print()
    print("  A missed refusal is the expensive mistake: it puts a wrong reading")
    print("  into a permanent record, which is what the gate exists to prevent.")
    print("  An invented one costs a field visit. Weigh them accordingly.")
    print()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None,
                        help="Only the most recent N photographs")
    parser.add_argument("--csv", default=None,
                        help="Write every disagreement to this file")
    args = parser.parse_args()

    _check_inputs()
    try:
        rows = load(args.limit)
    except RecordDatabaseError as exc:
        print(f"Could not read the record database: {exc}")
        return 2
    return report(rows, csv_path=args.csv)


if __name__ == "__main__":
    raise SystemExit(main())

"""What a verdict rule may say, and how a rule set is read against the facts.

The verdict used to be decided in four places: a settle step for identical
files, the judge's instructions, five fixed functions run in a set order, and a
table of labels. Nothing recorded which of them produced a call, and changing a
bar meant changing code. This module is the one place that says what the rules
are.

**Facts, then rules.** A fact is one named thing known about an upload -- the
identical file is on another account, the best match against the account's own
photographs is 0.41, the judge said suspected. `app/core/verdict_facts.py`
computes them; `FACTS` is the catalogue. A rule is a list of conditions over
facts, all of which must hold, and an outcome. Nothing else: no nesting, no
"or" -- two rules say "or" -- so a rule can be read aloud and checked by eye.

**The verdict is the worst outcome among the rules that fired**, and every
fired rule is kept, with its reason, so a reviewer sees why and a count can be
kept of how often each rule fires and how often it is upheld.

**A new fact needs code. A new rule over existing facts does not.** That is the
line this design draws, and `validate` is what holds it: a rule set is checked
whole before it is ever made live, so a rule naming a fact that does not exist,
or comparing a yes/no with a number, is refused at publish and never met at
verdict time.

**The judge is one fact among the others.** Its instructions are not touched --
adding rules to them took duplicate detection from 18 of 19 to between 1 and 5
-- so what the service makes of its answer is said here instead: an outcome of
`judge` takes the judge's own word, and only when the rule's conditions hold.

Pure: no I/O, no settings. The stored versions are `verdict_rule_store`.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "BUILTIN_IDS",
    "FACTS",
    "FAMILIES",
    "OPERATORS",
    "OUTCOMES",
    "STARTING_RULE_SET",
    "bar",
    "evaluate",
    "has_condition",
    "replay",
    "rule",
    "setting",
    "validate",
    "worst",
]


def _flag(label: str) -> Dict[str, Any]:
    return {"kind": "flag", "label": label}


def _number(label: str) -> Dict[str, Any]:
    return {"kind": "number", "label": label}


def _choice(label: str, *choices: str) -> Dict[str, Any]:
    return {"kind": "choice", "label": label, "choices": list(choices)}


# Every fact a rule may test. The order is the order a screen lists them in.
FACTS: Dict[str, Dict[str, Any]] = {
    "same_file_other_account": _flag("The identical file is filed on another account"),
    "same_file_same_account": _flag("The identical file is filed again on this account"),
    "same_shot_other_account": _flag("An edited copy of a photo on another account"),
    "same_shot_same_account": _flag("An edited copy of this account's own photo"),
    "same_view_other_account": _flag("A second photo of the same view, on another account"),
    "same_view_same_account": _flag("A second photo of the same view, on this account"),
    "photos_compared": _number("Earlier photos it was compared with"),
    "own_photos_compared": _number("Of those, this account's own"),
    "own_best_similarity": _number("Best similarity to this account's photos"),
    "own_best_agreement": _number("Best agreement of the answers with this account's photos"),
    "gemini_same_building": _choice("Gemini: the same building as this account's earlier photos",
                                    "same", "different", "unsure", "not_asked"),
    "other_best_similarity": _number("Best similarity to another account's photo"),
    "other_best_distance_km": _number("How far away that other account's photo was filed, km"),
    "building_work": _choice("Building work in the photo", "yes", "no", "unknown"),
    "selfie": _flag("A face is in the frame"),
    "screen_photo": _flag("It looks like a photo of a screen or a print"),
    "ai_shape": _flag("The picture has an AI tool's shape"),
    "door_selfie": _flag("The front door read it as a selfie"),
    "judge_asked": _flag("The AI judge answered"),
    "judge_verdict": _choice("What the AI judge said", "fraud", "suspected", "no_evidence",
                             "indeterminate", "none"),
    "judge_kind": _choice("The kind the AI judge gave", "reused_photograph",
                          "photographed_off_a_screen", "wrong_place", "wrong_time",
                          "staged_or_unrelated", "several", "none"),
    "judge_says_reused": _flag("The AI judge called it a reused photo"),
    "judge_similarity": _number("Similarity of the photo the AI judge named"),
    "judge_same_account": _choice("Whether that photo is on this account", "yes", "no", "unknown"),
}

# Operator -> the kinds of fact it reads.
OPERATORS: Dict[str, Tuple[str, ...]] = {
    "is": ("flag", "choice"),
    "is_not": ("flag", "choice"),
    "at_least": ("number",),
    "at_most": ("number",),
    "below": ("number",),
    "above": ("number",),
    "one_of": ("choice",),
}

# `judge` is the judge's own word, fraud or suspected. `note` never flags.
OUTCOMES = ("fraud", "suspected", "judge", "note")
FAMILIES = ("reupload", "tampering", "same_area", "door", "judge", "note")

_FLAGGING = ("fraud", "suspected", "judge")
_ID = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _rule(rule_id, name, family, when, outcome, kind, reason, settles=False, enabled=True):
    return {
        "id": rule_id, "name": name, "family": family,
        "when": [{"fact": fact, "op": op, "value": value} for fact, op, value in when],
        "outcome": outcome, "kind": kind, "reason": reason,
        "enabled": enabled, "settles": settles, "builtin": True,
    }


# The rules the service starts with, and falls back to when no version is stored.
# The first four are what `judgement.by_identity` decided before this existed; the
# two judge rules carry the bars `_bound_identity` and `_spare_same_dealer` held;
# `different_building` and `no_building_work` are the two raises. The order is
# the order they are tried and the order a fired list reads in.
STARTING_RULE_SET: Dict[str, Any] = {
    "rules": [
        _rule("same_file_other_account", "Same file on another account", "reupload",
              [("same_file_other_account", "is", True)], "fraud", "reused_photograph",
              "The identical file is already filed on another account.", settles=True),
        _rule("edited_copy_other_account", "Edited copy on another account", "tampering",
              [("same_shot_other_account", "is", True)], "fraud", "reused_photograph",
              "This is an edited copy of a photo already filed on another account.", settles=True),
        _rule("own_photo_repeated", "Own photo repeated", "same_area",
              [("same_file_same_account", "is", True)], "suspected", "reused_photograph",
              "The identical file was already filed for this account.", settles=True),
        _rule("edited_copy_own_photo", "Edited copy of own photo", "tampering",
              [("same_shot_same_account", "is", True)], "suspected", "reused_photograph",
              "This is an edited copy of a photo already filed for this account.", settles=True),
        _rule("judge_reused", "AI judge says reused", "reupload",
              [("judge_says_reused", "is", True), ("judge_similarity", "at_least", 0.90),
               ("judge_same_account", "is_not", "yes")], "judge", "",
              "The AI judge called this a reused photo, and the two are {judge_similarity} alike."),
        # Switched off 2026-10-14. Over the 78 verdicts logged by the bench it
        # fired 3 times, all on honest visits and all "wrong time", and on
        # nothing that should have been flagged. Kept, so it can be switched
        # back on from the console.
        _rule("judge_other", "AI judge: other fraud", "judge",
              [("judge_verdict", "one_of", ["fraud", "suspected"]),
               ("judge_says_reused", "is", False)], "judge", "",
              "The AI judge found evidence against this visit.", enabled=False),
        # Gemini's word alone, asked with the pictures (`same_building.py`). It
        # was the similarity and the answers' agreement until 2026-10-14, and on
        # the bench those caught 0 of 7 different buildings: faces and any two
        # building sites read alike to both.
        _rule("different_building", "Different building", "same_area",
              [("gemini_same_building", "is", "different")], "suspected", "wrong_place",
              "Gemini says it shows a different building from this account's earlier photos."),
        _rule("shared_between_accounts", "Shared between accounts", "same_area",
              [("same_view_other_account", "is", True)], "suspected", "wrong_place",
              "It lines up with a photo of the same view filed on another account."),
        # Added 2026-11-27. The questionnaire's reading, not the judge's: on stage
        # it read a screen on 20 of 4,674 verdicts and nearly all were one; the
        # judge's `photographed_off_a_screen` alone was mostly real camera shots.
        _rule("photographed_off_a_screen", "Photographed off a screen", "tampering",
              [("screen_photo", "is", True)], "suspected", "photographed_off_a_screen",
              "It is a photo of a screen or a print, not of the site."),
        _rule("no_building_work", "No building work", "same_area",
              [("building_work", "is", "no")], "suspected", "staged_or_unrelated",
              "The photo shows no building work."),
        # Parked 2026-10-14, switched off and kept: AI-made pictures are left for
        # a later round. The intake check that feeds `ai_shape` is off too
        # (`TAMPER_CHECK_ENABLED`); switch both on to bring it back.
        _rule("ai_picture_shape", "AI tool's picture shape", "tampering",
              [("ai_shape", "is", True)], "suspected", "staged_or_unrelated",
              "The picture has the shape an AI image tool writes, not a phone camera's.",
              enabled=False),
        # The front door refuses a selfie -- except until `selfie_pass_until`,
        # when it lets one through and this flags it instead (2026-10-14, for
        # field staff whose app still takes the visit photo as a selfie).
        _rule("selfie_let_through", "Selfie let through at the door", "door",
              [("door_selfie", "is", True)], "suspected", "staged_or_unrelated",
              "The front door read this photo as a selfie and let it through while selfies "
              "are allowed; check that it shows the site."),
        _rule("nothing_to_compare", "Nothing to compare against", "note",
              [("photos_compared", "at_most", 0)], "note", "none",
              "No earlier photo was available to compare this one with."),
    ],
    "settings": {"no_progress_days": 60, "no_progress_visits": 3,
                 # The last day the front door lets a selfie through (flagged by
                 # `selfie_let_through`). Blank: never. Read by intake_model.
                 "selfie_pass_until": "2026-10-15",
                 # How many of the uploading employee's own photos, the ones most
                 # like the upload, every verdict compares it with: the employee is
                 # the likeliest to reuse a picture (2026-10-27). 0 turns it off.
                 # Read by candidates.gather.
                 "same_user_matches": 3},
}

# Settings that are a date (YYYY-MM-DD, or blank for off) rather than a count.
# Optional, so a version published before one existed is still valid.
DATE_SETTINGS = ("selfie_pass_until",)
# Counts added after versions were already stored. Optional for the same reason
# -- a stored version that fails `validate` is dropped for the starting rules --
# and 0 is allowed, as "off". Missing reads as the starting value.
OPTIONAL_COUNT_SETTINGS = ("same_user_matches",)

# A starting rule can be switched off and its numbers changed. It cannot be
# removed, because the wording and the settle step in `judgement` are tied to it.
BUILTIN_IDS = tuple(one["id"] for one in STARTING_RULE_SET["rules"])
# Starting rules added after versions were already stored. A stored version may
# lack them -- refusing it would drop its edits for the starting rules -- and
# `with_later_rules` adds them, as they start, when it is read.
LATER_BUILTIN_IDS = ("photographed_off_a_screen",)


def with_later_rules(rule_set: Dict[str, Any]) -> Dict[str, Any]:
    """`rule_set` with any later starting rule it lacks added, in starting order."""
    have = {one.get("id") for one in rule_set.get("rules") or []}
    missing = [one for one in STARTING_RULE_SET["rules"]
               if one["id"] in LATER_BUILTIN_IDS and one["id"] not in have]
    if not missing:
        return rule_set
    order = [one["id"] for one in STARTING_RULE_SET["rules"]]
    rules = list(rule_set.get("rules") or [])
    for one in missing:
        # Before the first rule that comes after it in the starting order.
        after = order[order.index(one["id"]) + 1:]
        spot = next((i for i, have_one in enumerate(rules) if have_one.get("id") in after),
                    len(rules))
        rules.insert(spot, dict(one))
    return {**rule_set, "rules": rules}


# --- checking a rule set -------------------------------------------------------


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _condition_problems(where: str, condition: Any) -> List[str]:
    if not isinstance(condition, dict):
        return [f"{where}: a condition must name a fact, an operator and a value."]
    fact, op, value = condition.get("fact"), condition.get("op"), condition.get("value")
    spec = FACTS.get(fact)
    if spec is None:
        return [f"{where}: there is no fact called {fact!r}."]
    kind = spec["kind"]
    if op not in OPERATORS:
        return [f"{where}: {op!r} is not an operator."]
    if kind not in OPERATORS[op]:
        return [f"{where}: {op} cannot be used on {fact}, which is a {kind}."]
    if kind == "flag" and not isinstance(value, bool):
        return [f"{where}: {fact} is yes or no, so its value must be true or false."]
    if kind == "number" and not _is_number(value):
        return [f"{where}: {fact} is a number, and {value!r} is not one."]
    if kind == "choice":
        allowed = spec["choices"]
        if op == "one_of":
            if not isinstance(value, list) or not value:
                return [f"{where}: one_of needs a list of at least one value."]
            wrong = [one for one in value if one not in allowed]
            if wrong:
                return [f"{where}: {fact} cannot be {wrong[0]!r}; it is one of {', '.join(allowed)}."]
        elif value not in allowed:
            return [f"{where}: {fact} cannot be {value!r}; it is one of {', '.join(allowed)}."]
    return []


def _rule_problems(one: Any, seen: set) -> List[str]:
    if not isinstance(one, dict):
        return ["A rule must be an object."]
    rule_id = one.get("id")
    if not isinstance(rule_id, str) or not _ID.match(rule_id):
        return [f"A rule's id must be lower-case letters, digits and underscores; got {rule_id!r}."]
    problems: List[str] = []
    where = f"Rule {rule_id}"
    if rule_id in seen:
        problems.append(f"{where}: this id appears twice.")
    seen.add(rule_id)
    if not str(one.get("name") or "").strip():
        problems.append(f"{where}: it needs a name.")
    if one.get("family") not in FAMILIES:
        problems.append(f"{where}: {one.get('family')!r} is not a family ({', '.join(FAMILIES)}).")
    outcome = one.get("outcome")
    if outcome not in OUTCOMES:
        problems.append(f"{where}: {outcome!r} is not an outcome ({', '.join(OUTCOMES)}).")
    if not isinstance(one.get("enabled", True), bool):
        problems.append(f"{where}: enabled must be true or false.")
    when = one.get("when")
    if not isinstance(when, list):
        return problems + [f"{where}: its conditions must be a list."]
    for condition in when:
        problems.extend(_condition_problems(where, condition))
    if not when and outcome in _FLAGGING:
        problems.append(f"{where}: with no conditions it would flag every photo.")
    for name in _PLACEHOLDER.findall(str(one.get("reason") or "")):
        if name not in FACTS:
            problems.append(f"{where}: its reason names {name!r}, which is not a fact.")
    if one.get("settles"):
        if outcome not in ("fraud", "suspected"):
            problems.append(f"{where}: only a fraud or suspected rule can settle a verdict.")
        if any(isinstance(c, dict) and str(c.get("fact") or "").startswith("judge_") for c in when):
            problems.append(
                f"{where}: a rule that settles runs before the AI judge is asked, so it "
                f"cannot test what the judge said."
            )
    return problems


def validate(rule_set: Any) -> List[str]:
    """Everything wrong with a rule set, in plain sentences. Empty means it may go live."""
    if not isinstance(rule_set, dict):
        return ["A rule set must be an object with rules and settings."]
    rules = rule_set.get("rules")
    if not isinstance(rules, list):
        return ["A rule set needs a list of rules."]
    problems: List[str] = []
    seen: set = set()
    for one in rules:
        problems.extend(_rule_problems(one, seen))
    for rule_id in BUILTIN_IDS:
        if rule_id not in seen and rule_id not in LATER_BUILTIN_IDS:
            problems.append(
                f"The starting rule {rule_id} is missing. Switch it off instead of removing it."
            )
    settings = rule_set.get("settings")
    if not isinstance(settings, dict):
        return problems + ["A rule set needs its settings."]
    for name in STARTING_RULE_SET["settings"]:
        value = settings.get(name)
        if name in DATE_SETTINGS:
            if value not in (None, "") and not _is_day(value):
                problems.append(f"The setting {name} must be a date as YYYY-MM-DD, or blank.")
            continue
        if name in OPTIONAL_COUNT_SETTINGS:
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                      or value < 0):
                problems.append(f"The setting {name} must be a whole number of 0 or more.")
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            problems.append(f"The setting {name} must be a whole number of 1 or more.")
    return problems


def _is_day(value: Any) -> bool:
    from datetime import date

    try:
        date.fromisoformat(str(value))
    except ValueError:
        return False
    return len(str(value)) == 10


# --- reading a rule set against the facts ----------------------------------------


def _holds(condition: Dict[str, Any], facts: Dict[str, Any]) -> bool:
    fact, op, value = condition.get("fact"), condition.get("op"), condition.get("value")
    spec = FACTS.get(fact)
    if spec is None:
        return False
    found = facts.get(fact)
    if spec["kind"] == "number":
        # A number that could not be measured satisfies nothing: "below 0.75" is
        # a claim about a measurement, and there was none.
        if not _is_number(found):
            return False
        return {"at_least": found >= value, "at_most": found <= value,
                "below": found < value, "above": found > value}.get(op, False)
    if spec["kind"] == "flag":
        found = bool(found)
    if op == "is":
        return found == value
    if op == "is_not":
        return found != value
    if op == "one_of":
        return found in (value or [])
    return False


def _said(value: Any) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _reason(text: str, facts: Dict[str, Any]) -> str:
    return _PLACEHOLDER.sub(lambda found: _said(facts.get(found.group(1))), str(text or ""))


def evaluate(rule_set: Dict[str, Any], facts: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The rules that fire on these facts, in rule order.

    A `judge` rule comes back with the judge's own word as its outcome, and does
    not fire at all unless that word is fraud or suspected: a rule cannot take
    the word of a judge who said nothing.
    """
    fired: List[Dict[str, Any]] = []
    for one in (rule_set or {}).get("rules") or []:
        if not one.get("enabled", True):
            continue
        if not all(_holds(condition, facts) for condition in one.get("when") or []):
            continue
        outcome = one.get("outcome")
        if outcome == "judge":
            outcome = facts.get("judge_verdict")
            if outcome not in ("fraud", "suspected"):
                continue
        fired.append({
            "id": one.get("id"),
            "name": one.get("name"),
            "family": one.get("family"),
            "outcome": outcome,
            "kind": one.get("kind") or "",
            "reason": _reason(one.get("reason"), facts),
            "settles": bool(one.get("settles")),
        })
    return fired


def worst(fired: List[Dict[str, Any]]) -> str:
    """The verdict a fired list amounts to: fraud, suspected, or '' for neither."""
    outcomes = {one.get("outcome") for one in fired}
    if "fraud" in outcomes:
        return "fraud"
    return "suspected" if "suspected" in outcomes else ""


# --- reading one rule ------------------------------------------------------------


def rule(rule_set: Dict[str, Any], rule_id: str) -> Optional[Dict[str, Any]]:
    """The rule with this id, or None."""
    for one in (rule_set or {}).get("rules") or []:
        if one.get("id") == rule_id:
            return one
    return None


def _condition(rule_set: Dict[str, Any], rule_id: str, fact: str) -> Optional[Dict[str, Any]]:
    one = rule(rule_set, rule_id)
    if one is None or not one.get("enabled", True):
        return None
    for condition in one.get("when") or []:
        if condition.get("fact") == fact:
            return condition
    return None


def has_condition(rule_set: Dict[str, Any], rule_id: str, fact: str) -> bool:
    """Whether a live rule tests this fact at all."""
    return _condition(rule_set, rule_id, fact) is not None


def setting(rule_set: Optional[Dict[str, Any]], name: str) -> Any:
    """One of a rule set's settings, or the starting value when it has none."""
    held = ((rule_set or {}).get("settings") or {}).get(name)
    return STARTING_RULE_SET["settings"].get(name) if held is None else held


def bar(rule_set: Dict[str, Any], rule_id: str, fact: str, default: Any) -> Any:
    """The value a live rule holds a fact to, or `default` when it holds it to none.

    How the wording in `judgement` learns a rule's number: the sentence that
    says "below the 90% two photographs of one place read" quotes the rule.
    """
    condition = _condition(rule_set, rule_id, fact)
    return default if condition is None else condition.get("value")


# --- trying a rule set before it is live -------------------------------------------


def _bucket(verdict: str) -> str:
    return verdict if verdict in ("fraud", "suspected") else "clear"


def replay(rule_set: Dict[str, Any], rows: List[Dict[str, Any]], *,
           examples: int = 20) -> Dict[str, Any]:
    """What a rule set would have said about verdicts already given. Costs nothing.

    `rows` are verdict log rows (`verdict_record.normalise`). Each row's facts are
    the whole input its verdict was reached on, so a rule set read over them
    gives the verdict it would give -- with one thing it cannot know: a copy that
    was settled without the judge, under a set that no longer settles it, would
    now be put to the judge, and what the judge would say was never asked. Those
    are counted in `needs_judge` and left as they were rather than guessed.

    The judge facts were read after the two reuse guards, so a judge's reuse
    call that a stricter bar struck reads no_evidence here whatever bar is tried.
    """
    before = {"fraud": 0, "suspected": 0, "clear": 0}
    after = dict(before)
    found: List[Dict[str, Any]] = []
    checked = changed = needs_judge = 0
    for row in rows:
        facts = row.get("facts") or {}
        if not facts:
            continue
        checked += 1
        was = _bucket(str(row.get("verdict") or ""))
        before[was] += 1
        fired = evaluate(rule_set, facts)
        now = _bucket(worst(fired))
        if (row.get("decided_by") == "identity" and not facts.get("judge_asked")
                and not any(one.get("settles") for one in fired)):
            needs_judge += 1
            now = was
        after[now] += 1
        if now != was:
            changed += 1
            if len(found) < examples:
                found.append({
                    "image_id": row.get("image_id") or "",
                    "source_url": row.get("source_url") or "",
                    "was": was,
                    "now": now,
                    "rules": [one.get("id") for one in fired if one.get("outcome") in ("fraud", "suspected")],
                })
    return {"checked": checked, "changed": changed, "needs_judge": needs_judge,
            "before": before, "after": after, "examples": found}

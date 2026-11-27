"""The rule model: what a rule set may say, and how one is read against the facts."""
import copy

import pytest

from app.core.verdict_rules import (
    FACTS,
    OPERATORS,
    STARTING_RULE_SET,
    bar,
    evaluate,
    has_condition,
    replay,
    rule,
    setting,
    validate,
    worst,
)

SPEC_IDS = [
    "same_file_other_account",
    "edited_copy_other_account",
    "own_photo_repeated",
    "edited_copy_own_photo",
    "judge_reused",
    "judge_other",
    "different_building",
    "shared_between_accounts",
    "photographed_off_a_screen",
    "no_building_work",
    "ai_picture_shape",
    "selfie_let_through",
    "nothing_to_compare",
]


def _facts(**known):
    """Every fact at rest -- nothing found, three photographs compared -- then `known`."""
    resting = {}
    for name, spec in FACTS.items():
        resting[name] = {"flag": False, "number": None, "choice": spec.get("choices", [""])[-1]}[spec["kind"]]
    resting.update(photos_compared=3, building_work="yes", judge_verdict="none",
                   judge_kind="none", judge_same_account="unknown")
    resting.update(known)
    return resting


def _changed(rule_id, **changes):
    rules = copy.deepcopy(STARTING_RULE_SET)
    rule(rules, rule_id).update(changes)
    return rules


def _ids(fired):
    return [one["id"] for one in fired]


# --- the starting set --------------------------------------------------------


def test_the_starting_rule_set_is_valid_and_is_the_eleven_in_the_design():
    assert validate(STARTING_RULE_SET) == []
    assert [one["id"] for one in STARTING_RULE_SET["rules"]] == SPEC_IDS
    assert STARTING_RULE_SET["settings"] == {"no_progress_days": 60, "no_progress_visits": 3,
                                             "selfie_pass_until": "2026-10-15",
                                             "same_user_matches": 3}


def test_at_rest_nothing_fires():
    assert evaluate(STARTING_RULE_SET, _facts()) == []


def test_the_four_copy_rules_settle_and_nothing_else_does():
    settling = [one["id"] for one in STARTING_RULE_SET["rules"] if one["settles"]]
    assert settling == SPEC_IDS[:4]


# --- reading a rule set against the facts ------------------------------------


def test_the_worst_outcome_wins_and_every_fired_rule_is_kept():
    fired = evaluate(STARTING_RULE_SET, _facts(building_work="no", same_file_other_account=True))
    assert _ids(fired) == ["same_file_other_account", "no_building_work"]
    assert worst(fired) == "fraud"
    assert fired[0]["family"] == "reupload" and fired[0]["settles"] is True


# What `different_building` read until 2026-10-14. A person can still write it.
_BY_NUMBERS = [{"fact": "own_photos_compared", "op": "at_least", "value": 1},
               {"fact": "own_best_similarity", "op": "below", "value": 0.75},
               {"fact": "own_best_agreement", "op": "below", "value": 0.70}]


def test_a_number_condition_never_holds_on_an_empty_number():
    by_numbers = _changed("different_building", when=copy.deepcopy(_BY_NUMBERS))
    known = dict(own_photos_compared=2, own_best_similarity=None, own_best_agreement=0.2)
    assert "different_building" not in _ids(evaluate(by_numbers, _facts(**known)))
    known["own_best_similarity"] = 0.41
    assert "different_building" in _ids(evaluate(by_numbers, _facts(**known)))


def test_different_building_is_geminis_word_alone():
    for word in ("same", "unsure", "not_asked"):
        unlike = _facts(own_photos_compared=2, own_best_similarity=0.10, own_best_agreement=0.10,
                        gemini_same_building=word)
        assert "different_building" not in _ids(evaluate(STARTING_RULE_SET, unlike))
    alike = _facts(own_photos_compared=2, own_best_similarity=0.99, own_best_agreement=0.99,
                   gemini_same_building="different")
    assert _ids(evaluate(STARTING_RULE_SET, alike)) == ["different_building"]


def test_a_judge_rule_takes_the_judges_word_and_needs_one():
    on = _changed("judge_other", enabled=True)
    said = _facts(judge_asked=True, judge_verdict="suspected", judge_kind="wrong_time")
    fired = evaluate(on, said)
    assert _ids(fired) == ["judge_other"] and fired[0]["outcome"] == "suspected"
    said["judge_verdict"] = "no_evidence"
    assert evaluate(on, said) == []


def test_the_judges_other_calls_ship_switched_off():
    """Off since 2026-10-14: on the bench it flagged only honest visits."""
    assert rule(STARTING_RULE_SET, "judge_other")["enabled"] is False
    said = _facts(judge_asked=True, judge_verdict="suspected", judge_kind="wrong_time")
    assert evaluate(STARTING_RULE_SET, said) == []


def test_the_judges_reuse_call_needs_the_bar_and_another_account():
    said = _facts(judge_asked=True, judge_verdict="fraud", judge_kind="reused_photograph",
                  judge_says_reused=True, judge_similarity=0.93, judge_same_account="no")
    assert _ids(evaluate(STARTING_RULE_SET, said)) == ["judge_reused"]
    assert evaluate(STARTING_RULE_SET, {**said, "judge_similarity": 0.89}) == []
    assert evaluate(STARTING_RULE_SET, {**said, "judge_same_account": "yes"}) == []
    # An account that could not be read is not the same account.
    assert _ids(evaluate(STARTING_RULE_SET, {**said, "judge_same_account": "unknown"})) == ["judge_reused"]


def test_a_switched_off_rule_does_not_fire():
    off = _changed("no_building_work", enabled=False)
    assert evaluate(off, _facts(building_work="no")) == []


def test_the_ai_picture_rule_ships_switched_off():
    """Parked 2026-10-14: AI-made pictures are left for a later round."""
    assert rule(STARTING_RULE_SET, "ai_picture_shape")["enabled"] is False
    assert evaluate(STARTING_RULE_SET, _facts(ai_shape=True)) == []
    assert evaluate(_changed("ai_picture_shape", enabled=True), _facts(ai_shape=True))


def test_a_note_never_flags():
    fired = evaluate(STARTING_RULE_SET, _facts(photos_compared=0))
    assert _ids(fired) == ["nothing_to_compare"] and fired[0]["outcome"] == "note"
    assert worst(fired) == ""


def test_a_reason_fills_in_the_values_of_the_facts_it_names():
    told = _changed("different_building", when=copy.deepcopy(_BY_NUMBERS),
                    reason="Only {own_best_similarity} alike over {own_photos_compared} photos; shape {ai_shape}.")
    fired = evaluate(told, _facts(own_photos_compared=3, own_best_similarity=0.4123,
                                  own_best_agreement=0.2))
    assert fired[0]["reason"] == "Only 0.41 alike over 3 photos; shape no."


# --- what a rule set may not say ---------------------------------------------


def _with_rule(**fields):
    rules = copy.deepcopy(STARTING_RULE_SET)
    new = {"id": "extra", "name": "Extra", "family": "tampering", "outcome": "suspected",
           "when": [{"fact": "ai_shape", "op": "is", "value": True}], "kind": "none",
           "reason": "Because.", "enabled": True, "settles": False, "builtin": False}
    new.update(fields)
    rules["rules"].append(new)
    return rules


def test_a_new_rule_over_existing_facts_is_valid():
    assert validate(_with_rule()) == []


@pytest.mark.parametrize("fields, said", [
    (dict(when=[{"fact": "moon_phase", "op": "is", "value": True}]), "moon_phase"),
    (dict(when=[{"fact": "ai_shape", "op": "at_least", "value": 1}]), "at_least"),
    (dict(when=[{"fact": "own_best_similarity", "op": "below", "value": "low"}]), "number"),
    (dict(when=[{"fact": "ai_shape", "op": "is", "value": "yes"}]), "yes or no"),
    (dict(when=[{"fact": "building_work", "op": "is", "value": "maybe"}]), "maybe"),
    (dict(when=[{"fact": "judge_kind", "op": "one_of", "value": []}]), "one_of"),
    (dict(outcome="guilty"), "guilty"),
    (dict(family="vibes"), "vibes"),
    (dict(id="same_file_other_account"), "twice"),
    (dict(id="Not A Slug"), "id"),
    (dict(name=""), "name"),
    (dict(when=[]), "every photo"),
    (dict(reason="Saw {moon_phase}."), "moon_phase"),
    (dict(settles=True, when=[{"fact": "judge_asked", "op": "is", "value": True}]), "judge"),
    (dict(settles=True, outcome="note"), "settle"),
])
def test_validate_refuses(fields, said):
    problems = validate(_with_rule(**fields))
    assert problems and any(said in problem for problem in problems), problems


def test_a_built_in_rule_may_be_switched_off_but_not_removed():
    off = _changed("no_building_work", enabled=False)
    assert validate(off) == []
    gone = copy.deepcopy(STARTING_RULE_SET)
    gone["rules"] = [one for one in gone["rules"] if one["id"] != "no_building_work"]
    assert any("no_building_work" in problem for problem in validate(gone))


@pytest.mark.parametrize("settings", [
    {"no_progress_days": 0, "no_progress_visits": 3},
    {"no_progress_days": 60, "no_progress_visits": 1.5},
    {"no_progress_days": 60},
    {"no_progress_days": True, "no_progress_visits": 3},
])
def test_the_settings_are_positive_whole_numbers(settings):
    rules = copy.deepcopy(STARTING_RULE_SET)
    rules["settings"] = settings
    assert validate(rules)


def test_something_that_is_not_a_rule_set_is_refused_and_not_raised_on():
    assert validate(None) and validate({"rules": "all of them"}) and validate({})


# --- reading one rule's numbers ----------------------------------------------


def test_bar_reads_a_rules_number_and_falls_back():
    assert bar(STARTING_RULE_SET, "judge_reused", "judge_similarity", 0.0) == 0.90
    assert bar(_changed("judge_reused", enabled=False), "judge_reused", "judge_similarity", 0.0) == 0.0
    no_bar = _changed("judge_reused", when=[{"fact": "judge_says_reused", "op": "is", "value": True}])
    assert bar(no_bar, "judge_reused", "judge_similarity", 0.0) == 0.0
    assert bar(STARTING_RULE_SET, "no_such_rule", "judge_similarity", 0.5) == 0.5


def test_has_condition_says_whether_a_live_rule_tests_a_fact():
    assert has_condition(STARTING_RULE_SET, "judge_reused", "judge_same_account")
    assert not has_condition(STARTING_RULE_SET, "judge_reused", "ai_shape")
    assert not has_condition(_changed("judge_reused", enabled=False), "judge_reused", "judge_same_account")


def test_every_operator_names_the_kinds_it_reads():
    assert set(OPERATORS) == {"is", "is_not", "at_least", "at_most", "below", "above", "one_of"}
    for kinds in OPERATORS.values():
        assert set(kinds) <= {"flag", "number", "choice"}


# --- trying a rule set over logged verdicts -----------------------------------


def _logged(image_id, verdict, decided_by="judge", **known):
    """A verdict log row as `VerdictRecordStore.recent` gives it back."""
    facts = _facts(**known)
    return {"image_id": image_id, "source_url": f"s3://{image_id}.jpg", "verdict": verdict,
            "decided_by": decided_by, "facts": facts,
            "rules": evaluate(STARTING_RULE_SET, facts)}


def _three():
    return [
        _logged("reused", "fraud", judge_asked=True, judge_verdict="fraud",
                judge_kind="reused_photograph", judge_says_reused=True,
                judge_similarity=0.92, judge_same_account="no"),
        _logged("clean", "no_evidence", judge_asked=True, judge_verdict="no_evidence"),
        _logged("copy", "suspected", "identity", same_file_same_account=True),
    ]


def test_replaying_the_rules_in_force_changes_nothing():
    found = replay(STARTING_RULE_SET, _three())
    assert found["checked"] == 3 and found["changed"] == 0
    assert found["before"] == found["after"] == {"fraud": 1, "suspected": 1, "clear": 1}


def test_a_moved_bar_reports_the_verdict_it_would_change():
    reused = copy.deepcopy(rule(STARTING_RULE_SET, "judge_reused")["when"])
    reused[1]["value"] = 0.95
    found = replay(_changed("judge_reused", when=reused), _three())
    assert found["changed"] == 1
    assert found["after"] == {"fraud": 0, "suspected": 1, "clear": 2}
    example = found["examples"][0]
    assert (example["image_id"], example["was"], example["now"]) == ("reused", "fraud", "clear")


def test_a_settled_copy_whose_rule_is_off_needs_the_judge_and_is_not_guessed():
    found = replay(_changed("own_photo_repeated", enabled=False), _three())
    assert found["needs_judge"] == 1 and found["changed"] == 0
    assert found["after"]["suspected"] == 1


def test_a_rule_that_only_reads_the_photo_can_be_tried_on_old_verdicts():
    rows = [_logged("shaped", "", "rules", ai_shape=True)]
    found = replay(_changed("ai_picture_shape", enabled=True), rows)
    assert found["changed"] == 1 and found["examples"][0]["now"] == "suspected"
    assert found["examples"][0]["rules"] == ["ai_picture_shape"]


# --- selfies at the door ------------------------------------------------------------


def test_a_selfie_the_door_let_through_is_flagged():
    fired = evaluate(STARTING_RULE_SET, _facts(door_selfie=True))
    assert _ids(fired) == ["selfie_let_through"] and worst(fired) == "suspected"


@pytest.mark.parametrize("value, ok", [("2026-10-15", True), ("", True), (None, True),
                                       ("15/10/2026", False), ("2026-13-01", False), (20261015, False)])
def test_the_selfie_date_is_a_day_or_blank(value, ok):
    rules = copy.deepcopy(STARTING_RULE_SET)
    rules["settings"]["selfie_pass_until"] = value
    problems = validate(rules)
    assert (problems == []) is ok, problems


# --- the uploading employee's own photos ---------------------------------------------


def test_same_user_matches_starts_at_three_and_an_older_version_stays_valid():
    """A stored version that fails `validate` is dropped for the starting rules, so a
    setting added later must not make every version stored before it invalid."""
    assert setting(STARTING_RULE_SET, "same_user_matches") == 3
    older = copy.deepcopy(STARTING_RULE_SET)
    del older["settings"]["same_user_matches"]
    assert validate(older) == []
    assert setting(older, "same_user_matches") == 3
    assert setting(None, "same_user_matches") == 3


@pytest.mark.parametrize("value, valid", [(0, True), (5, True), (-1, False), (1.5, False),
                                          (True, False), ("3", False)])
def test_same_user_matches_is_a_whole_number_and_zero_turns_it_off(value, valid):
    rules = copy.deepcopy(STARTING_RULE_SET)
    rules["settings"]["same_user_matches"] = value
    assert (validate(rules) == []) is valid

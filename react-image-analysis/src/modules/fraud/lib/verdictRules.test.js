import { describe, expect, it } from "vitest";

import {
  blankRule,
  byFamily,
  defaultValue,
  describeCondition,
  operatorsFor,
  problemsOf,
  sameRules,
} from "./verdictRules.js";

const FACTS = {
  own_best_similarity: { kind: "number", label: "Best similarity to this account's photos" },
  ai_shape: { kind: "flag", label: "The picture has an AI tool's shape" },
  building_work: { kind: "choice", label: "Building work in the photo", choices: ["yes", "no", "unknown"] },
};
const OPERATORS = {
  is: ["flag", "choice"],
  is_not: ["flag", "choice"],
  below: ["number"],
  at_least: ["number"],
  one_of: ["choice"],
};

function rule(fields) {
  return { ...blankRule(), id: "a_rule", name: "A rule", ...fields };
}

describe("reading a condition aloud", () => {
  it("names the fact, the comparison and the value", () => {
    expect(describeCondition({ fact: "own_best_similarity", op: "below", value: 0.75 }, FACTS))
      .toBe("Best similarity to this account's photos below 0.75");
    expect(describeCondition({ fact: "ai_shape", op: "is", value: true }, FACTS))
      .toBe("The picture has an AI tool's shape is yes");
    expect(describeCondition({ fact: "building_work", op: "one_of", value: ["no", "unknown"] }, FACTS))
      .toBe("Building work in the photo is one of no, unknown");
  });

  it("falls back to the fact's own name when the service does not know it", () => {
    expect(describeCondition({ fact: "gone", op: "is", value: false }, FACTS)).toBe("gone is no");
  });
});

describe("a new rule", () => {
  it("is switched on, flags as suspected, settles nothing and can be removed", () => {
    const fresh = blankRule("tampering");
    expect(fresh).toMatchObject({ family: "tampering", outcome: "suspected", enabled: true,
                                  settles: false, builtin: false, when: [] });
  });

  it("gets a value of the right kind when a fact is picked", () => {
    expect(defaultValue(FACTS.ai_shape)).toBe(true);
    expect(defaultValue(FACTS.own_best_similarity)).toBe(0);
    expect(defaultValue(FACTS.building_work)).toBe("yes");
  });

  it("is offered only the comparisons its fact allows", () => {
    expect(operatorsFor(FACTS.own_best_similarity, OPERATORS)).toEqual(["below", "at_least"]);
    expect(operatorsFor(FACTS.building_work, OPERATORS)).toEqual(["is", "is_not", "one_of"]);
  });
});

describe("problems said early", () => {
  const settings = { no_progress_days: 60, no_progress_visits: 3 };

  it("finds nothing wrong with a sound rule set", () => {
    const sound = { rules: [rule({ when: [{ fact: "ai_shape", op: "is", value: true }] })], settings };
    expect(problemsOf(sound, FACTS, OPERATORS)).toEqual([]);
  });

  it("refuses a flagging rule with no conditions", () => {
    const empty = { rules: [rule({})], settings };
    expect(problemsOf(empty, FACTS, OPERATORS)[0]).toMatch(/would flag every photo/);
    // A note flags nothing, so it may hold unconditionally.
    expect(problemsOf({ rules: [rule({ outcome: "note" })], settings }, FACTS, OPERATORS)).toEqual([]);
  });

  it("says when a fact, an operator or a value is wrong", () => {
    const wrong = {
      rules: [rule({ when: [
        { fact: "nope", op: "is", value: true },
        { fact: "own_best_similarity", op: "is", value: "high" },
      ] })],
      settings,
    };
    const problems = problemsOf(wrong, FACTS, OPERATORS).join(" ");
    expect(problems).toMatch(/no fact called nope/);
    expect(problems).toMatch(/cannot be used on Best similarity/);
    expect(problems).toMatch(/is a number/);
  });

  it("says when an id is bad or used twice, a name is missing or a setting is not whole", () => {
    const twice = {
      rules: [rule({ id: "Bad Id", when: [{ fact: "ai_shape", op: "is", value: true }] }),
              rule({ name: "", when: [{ fact: "ai_shape", op: "is", value: true }] }),
              rule({ when: [{ fact: "ai_shape", op: "is", value: true }] })],
      settings: { no_progress_days: 1.5, no_progress_visits: 3 },
    };
    const problems = problemsOf(twice, FACTS, OPERATORS).join(" ");
    expect(problems).toMatch(/lower-case letters/);
    expect(problems).toMatch(/needs a name/);
    expect(problems).toMatch(/appears twice/);
    expect(problems).toMatch(/no_progress_days must be a whole number/);
  });

  it("lets the uploader's own photos be switched off with 0, but not negative", () => {
    const withCount = (same_user_matches) => problemsOf(
      { rules: [rule({ outcome: "note" })], settings: { no_progress_days: 60, no_progress_visits: 3, same_user_matches } },
      FACTS, OPERATORS,
    );
    expect(withCount(0)).toEqual([]);
    expect(withCount(3)).toEqual([]);
    expect(withCount(-1).join(" ")).toMatch(/same_user_matches must be a whole number, 0 or more/);
    expect(withCount(1.5).join(" ")).toMatch(/same_user_matches/);
  });
});

describe("the rest", () => {
  it("tells an unchanged rule set from a changed one", () => {
    const one = { rules: [rule({})], settings: { a: 1 } };
    expect(sameRules(one, JSON.parse(JSON.stringify(one)))).toBe(true);
    expect(sameRules(one, { ...one, settings: { a: 2 } })).toBe(false);
  });

  it("groups rules by family in the service's order, remembering where each sits", () => {
    const rules = [rule({ family: "note" }), rule({ family: "reupload" }), rule({ family: "note" })];
    const groups = byFamily(rules, ["reupload", "tampering", "note"]);
    expect(groups.map((group) => group.family)).toEqual(["reupload", "note"]);
    expect(groups[1].rules.map((one) => one.at)).toEqual([0, 2]);
  });
});

describe("the front door's date", () => {
  it("is a day or blank, never a count", () => {
    const base = { rules: [], settings: { no_progress_days: 60, no_progress_visits: 3 } };
    expect(problemsOf({ ...base, settings: { ...base.settings, selfie_pass_until: "2026-10-15" } }, {}, {})).toEqual([]);
    expect(problemsOf({ ...base, settings: { ...base.settings, selfie_pass_until: "" } }, {}, {})).toEqual([]);
    expect(problemsOf({ ...base, settings: { ...base.settings, selfie_pass_until: "15/10/2026" } }, {}, {})[0])
      .toMatch(/must be a date/);
  });
});

/**
 * The verdict rules, as the console reads and edits them. Pure: no React, no fetch.
 *
 * The service is the authority on what a rule may say -- it validates the whole
 * set before anything goes live -- and these helpers only say the same things
 * early, so a person sees a problem as they type rather than after pressing
 * Publish. The vocabulary (facts, operators) always comes from the server.
 */

const OPERATOR_WORDS = {
  is: "is",
  is_not: "is not",
  at_least: "at least",
  at_most: "at most",
  below: "below",
  above: "above",
  one_of: "is one of",
};

export const FAMILY_LABELS = {
  reupload: "Re-upload",
  tampering: "Edited copies",
  same_area: "Same area",
  door: "Front door",
  judge: "AI judge",
  note: "Notes",
};

export const OUTCOME_LABELS = {
  fraud: "Fraud",
  suspected: "Suspected",
  judge: "The AI judge's word",
  note: "Note only",
};

const FLAGGING = new Set(["fraud", "suspected", "judge"]);
// Settings that are a day (YYYY-MM-DD) or blank, not a count.
export const DATE_SETTINGS = ["selfie_pass_until"];
// Counts where 0 means "off" rather than a mistake.
export const ZERO_ALLOWED_SETTINGS = ["same_user_matches"];
const ID = /^[a-z][a-z0-9_]{1,63}$/;

function said(value) {
  if (value === true) return "yes";
  if (value === false) return "no";
  if (Array.isArray(value)) return value.join(", ");
  return String(value ?? "");
}

/** One condition, read aloud: "Best similarity to this account's photos below 0.75". */
export function describeCondition(condition, facts) {
  const fact = facts?.[condition?.fact];
  const label = fact?.label || condition?.fact || "?";
  const op = OPERATOR_WORDS[condition?.op] || condition?.op || "?";
  return `${label} ${op} ${said(condition?.value)}`;
}

/** A new rule to fill in. Not a starting rule, so it can be removed again. */
export function blankRule(family = "same_area") {
  return {
    id: "",
    name: "",
    family,
    when: [],
    outcome: "suspected",
    kind: "none",
    reason: "",
    enabled: true,
    settles: false,
    builtin: false,
  };
}

/** A value of the right kind for a fact, for a condition just switched to it. */
export function defaultValue(fact) {
  if (!fact) return "";
  if (fact.kind === "flag") return true;
  if (fact.kind === "number") return 0;
  return (fact.choices || [])[0] ?? "";
}

/** The operators that may be used on a fact. */
export function operatorsFor(fact, operators) {
  return Object.entries(operators || {})
    .filter(([, kinds]) => (kinds || []).includes(fact?.kind))
    .map(([op]) => op);
}

/**
 * Problems the service would refuse, in plain sentences. Empty means it looks
 * publishable -- the service still checks it whole.
 */
export function problemsOf(ruleSet, facts, operators) {
  const problems = [];
  const seen = new Set();
  for (const rule of ruleSet?.rules || []) {
    const where = rule.name || rule.id || "A new rule";
    if (!ID.test(rule.id || "")) {
      problems.push(`${where}: the id must be lower-case letters, digits and underscores.`);
    } else if (seen.has(rule.id)) {
      problems.push(`${where}: the id ${rule.id} appears twice.`);
    }
    seen.add(rule.id);
    if (!String(rule.name || "").trim()) problems.push(`${rule.id || "A new rule"} needs a name.`);
    if (FLAGGING.has(rule.outcome) && !(rule.when || []).length) {
      problems.push(`${where} has no conditions, so it would flag every photo.`);
    }
    for (const condition of rule.when || []) {
      const fact = facts?.[condition.fact];
      if (!fact) {
        problems.push(`${where}: there is no fact called ${condition.fact || "(blank)"}.`);
        continue;
      }
      if (!(operators?.[condition.op] || []).includes(fact.kind)) {
        problems.push(`${where}: "${OPERATOR_WORDS[condition.op] || condition.op}" cannot be used on ${fact.label}.`);
      }
      if (fact.kind === "number" && (typeof condition.value !== "number" || Number.isNaN(condition.value))) {
        problems.push(`${where}: ${fact.label} is a number.`);
      }
    }
  }
  for (const [name, value] of Object.entries(ruleSet?.settings || {})) {
    if (DATE_SETTINGS.includes(name)) {
      if (value && !/^\d{4}-\d{2}-\d{2}$/.test(String(value))) problems.push(`The setting ${name} must be a date, or blank.`);
      continue;
    }
    if (ZERO_ALLOWED_SETTINGS.includes(name)) {
      if (!Number.isInteger(value) || value < 0) problems.push(`The setting ${name} must be a whole number, 0 or more.`);
      continue;
    }
    if (!Number.isInteger(value) || value < 1) problems.push(`The setting ${name} must be a whole number above 0.`);
  }
  return problems;
}

/** Whether two rule sets say the same thing. */
export function sameRules(left, right) {
  return JSON.stringify(left ?? null) === JSON.stringify(right ?? null);
}

/** The rules grouped by family, in the service's family order. */
export function byFamily(rules, families) {
  const order = families?.length ? families : Object.keys(FAMILY_LABELS);
  const groups = order.map((family) => ({ family, rules: [] }));
  const index = Object.fromEntries(order.map((family, at) => [family, at]));
  (rules || []).forEach((rule, at) => {
    const slot = index[rule.family];
    if (slot !== undefined) groups[slot].rules.push({ rule, at });
  });
  return groups.filter((group) => group.rules.length);
}

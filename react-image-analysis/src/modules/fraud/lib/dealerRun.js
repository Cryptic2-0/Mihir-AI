// The Dealer run screen's words, kept out of the component so they can be tested.
// See app/core/dealer_run.py for what the numbers mean.

import { screenAt } from "../routes.js";

/**
 * Whose run the URL names: an IHB (`/dealer-run/<id>`) or a field employee
 * (`/dealer-run/user/<emp_id>`), `{kind, id}`; the bare screen is `{dealer, ""}`.
 * Read by the route table's Dealer run row, like every other screen's subject.
 */
export function runSubjectFromPath(pathname) {
  const found = screenAt(pathname);
  return found?.screen === "dealer" ? found.params : { kind: "dealer", id: "" };
}

/** The dealer number in `/dealer-run/<id>`, or "" on the bare screen and on an employee's run. */
export function dealerIdFromPath(pathname) {
  const { kind, id } = runSubjectFromPath(pathname);
  return kind === "dealer" ? id : "";
}

/** Whether any of the dealer's visits is still waiting or running. */
export function isRunning(overview) {
  return Boolean(overview && overview.pending > 0);
}

function rupees(value) {
  return "₹" + (Math.round(Number(value || 0) * 100) / 100).toString();
}

/** What running the rest would cost: the door for every visit, then the verdict
 *  for each one the door lets through. */
export function estimateLine(overview) {
  const left = overview?.to_queue || 0;
  if (!left) return "Nothing left to run.";
  const { door_inr: door, past_door_inr_each: each = [], worst_inr: worst } = overview.estimate || {};
  const [low, high] = each;
  return (
    `${rupees(door)} at the door for ${left} visit${left === 1 ? "" : "s"}; ` +
    `each one the door passes adds ${rupees(low)}–${String(high)} ` +
    `(at most ${rupees(worst)} in all)`
  );
}

// Most decisive first: what a demo is looking for, then where the rest stand.
const ORDER = [
  "fraud",
  "suspected",
  "in review",
  "closed",
  "staged",
  "cleared",
  "no_evidence",
  "indeterminate",
  "sent back at the door",
  "unreadable",
  "failed",
  "running",
  "waiting",
  "done",
  "not run",
];

/** `[outcome, count]` pairs, most decisive first, without the empty ones. */
export function outcomeRows(overview) {
  const counts = overview?.outcomes || {};
  const rank = (word) => {
    const at = ORDER.indexOf(word);
    return at === -1 ? ORDER.length : at;
  };
  return Object.entries(counts)
    .filter(([, count]) => count > 0)
    .sort(([a], [b]) => rank(a) - rank(b));
}

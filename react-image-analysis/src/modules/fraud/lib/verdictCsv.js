/**
 * The Verdict screen as a CSV: one line per row the screen lists under its
 * filters, every page of it, not just the one on screen. Read off the API's own
 * `/compare` rows, so the file says what the screen says.
 */
import { cell } from "./fraudCsv.js";

const yes = (value) => (value === true ? "yes" : value === false ? "no" : "");
const joined = (list, pick = (one) => one) => (list || []).map(pick).filter(Boolean).join("; ");

export const VERDICT_CSV_COLUMNS = [
  { name: "checked_at", get: (r) => r.compared_at },
  { name: "upload_visit_date", get: (r) => r.left_visit_date },
  { name: "upload_ihb_id", get: (r) => r.left_dealer_id },
  { name: "upload_ihb_name", get: (r) => r.dealer_name },
  { name: "upload_employee_id", get: (r) => r.left_post_user },
  { name: "upload_employee_name", get: (r) => r.left_post_user_name },
  { name: "matched_visit_date", get: (r) => r.right_visit_date },
  { name: "matched_ihb_id", get: (r) => r.right_dealer_id },
  { name: "matched_employee_id", get: (r) => r.right_post_user },
  { name: "matched_employee_name", get: (r) => r.right_post_user_name },
  { name: "same_ihb", get: (r) => yes(r.same_dealer) },
  { name: "same_employee", get: (r) => yes(r.same_user) },
  { name: "similarity_pct", get: (r) => r.similarity_pct },
  { name: "days_apart", get: (r) => r.days_apart },
  { name: "distance_m", get: (r) => r.distance_m },
  { name: "verdict", get: (r) => r.label || r.verdict },
  { name: "fraud_call", get: (r) => r.judgement?.fraud },
  { name: "fraud_confidence", get: (r) => r.judgement?.fraud_confidence },
  { name: "flags", get: (r) => joined(r.flags, (one) => one.label) },
  { name: "flag_details", get: (r) => joined(r.flags, (one) => one.detail) },
  { name: "rules_fired", get: (r) => joined(r.rules, (one) => one.name) },
  { name: "judge_reason", get: (r) => r.judgement?.pair_reason },
  { name: "review_state", get: (r) => r.review_state },
  { name: "review_reason", get: (r) => joined(r.review_reason) },
  { name: "objected", get: (r) => yes(r.challenged) },
  { name: "objection", get: (r) => r.challenge_reason },
  { name: "decided_by", get: (r) => r.review_decided_by },
  { name: "decided_at", get: (r) => r.review_decided_at },
  { name: "head_office_note", get: (r) => r.review_note },
  { name: "upload_photo_url", get: (r) => r.left_url },
  { name: "matched_photo_url", get: (r) => r.right_url },
  { name: "comparison_id", get: (r) => r.comparison_id },
];

/** The CSV text, with a byte-order mark so Excel reads names in any script. */
export function verdictCsv(rows) {
  const lines = [VERDICT_CSV_COLUMNS.map((one) => one.name).join(",")];
  for (const row of rows) lines.push(VERDICT_CSV_COLUMNS.map((one) => cell(one.get(row))).join(","));
  return "﻿" + lines.join("\r\n") + "\r\n";
}

/** Ids per name lookup: what `GET /history/names` reads of one list. */
export const NAME_BATCH = 500;

/**
 * The rows with each side's employee name added (`left_post_user_name`,
 * `right_post_user_name`). A `/compare` row carries only the ids -- the screen
 * names them through `/history/names` -- so the file asks the same lookup once
 * per distinct id, `batch` ids a call. `lookup(ids)` answers `{id: name}`; an id
 * it does not know is left blank.
 */
export async function withEmployeeNames(rows, lookup, { batch = NAME_BATCH } = {}) {
  const ids = [...new Set(
    rows.flatMap((r) => [r.left_post_user, r.right_post_user]).map((id) => String(id ?? "").trim()),
  )].filter(Boolean);
  const names = {};
  for (let at = 0; at < ids.length; at += batch) {
    Object.assign(names, (await lookup(ids.slice(at, at + batch))) || {});
  }
  const nameOf = (id) => names[String(id ?? "").trim()] || "";
  return rows.map((r) => ({
    ...r,
    left_post_user_name: nameOf(r.left_post_user),
    right_post_user_name: nameOf(r.right_post_user),
  }));
}

/** Rows asked for per request: the API's COMPARISON_PAGE_MAX. */
export const EXPORT_PAGE = 200;
/** The most one file holds, so an unfiltered export cannot pull the whole table. */
export const EXPORT_MAX = 20000;

/**
 * Every row behind `params`, page by page, in the screen's order. `fetchPage`
 * answers one `/compare` page; it stops at the total, an empty page, or `max`.
 */
export async function collectVerdicts(
  fetchPage, params, { pageSize = EXPORT_PAGE, max = EXPORT_MAX, onProgress, rowsKey = "verdicts" } = {},
) {
  const rows = [];
  let total = Infinity;
  while (rows.length < Math.min(total, max)) {
    const body = await fetchPage({ ...params, limit: pageSize, offset: rows.length });
    const page = body[rowsKey] || [];
    total = Number.isFinite(body.total) ? body.total : rows.length + page.length;
    if (!page.length) break;
    rows.push(...page.slice(0, max - rows.length));
    if (onProgress) onProgress(rows.length, Math.min(total, max));
  }
  return rows;
}

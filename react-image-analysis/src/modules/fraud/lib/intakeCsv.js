/**
 * The Turned away (and Challenged) screen as a CSV: one line per front-door
 * check the screen lists under its filters, every page of it. Read off the API's
 * own `/intake` rows, so the file says what the screen says.
 */
import { cell } from "./fraudCsv.js";

const yes = (value) => (value === true || value === 1 ? "yes" : value === false || value === 0 ? "no" : "");
const joined = (list) => (Array.isArray(list) ? list.filter(Boolean).join("; ") : list);

export const INTAKE_CSV_COLUMNS = [
  { name: "checked_at", get: (r) => r.checked_at },
  { name: "visit_date", get: (r) => r.visit_date },
  { name: "ihb_id", get: (r) => r.dealer_id },
  { name: "ihb_name", get: (r) => r.dealer_name },
  { name: "employee_id", get: (r) => r.post_user },
  { name: "crm_visit_dh_id", get: (r) => r.dh_id },
  { name: "verdict", get: (r) => r.verdict },
  { name: "primary_reason", get: (r) => r.primary_reason },
  { name: "reasons", get: (r) => joined(r.reasons) },
  { name: "legibility", get: (r) => r.legibility },
  { name: "shows_construction", get: (r) => yes(r.shows_construction) },
  { name: "selfie_framing", get: (r) => r.selfie_framing },
  { name: "building_framing", get: (r) => r.building_framing },
  { name: "work_framing", get: (r) => r.work_framing },
  { name: "confidence", get: (r) => r.confidence },
  { name: "intake_note", get: (r) => r.intake_note },
  { name: "photo_description", get: (r) => r.photo_description },
  { name: "quality_status", get: (r) => r.quality_status },
  { name: "quality_reason", get: (r) => r.quality_reason },
  { name: "model", get: (r) => r.intake_model },
  { name: "objected", get: (r) => yes(r.challenged) },
  { name: "objected_by", get: (r) => r.challenger },
  { name: "objection", get: (r) => r.challenge_reason },
  { name: "objected_at", get: (r) => r.challenged_at },
  { name: "released", get: (r) => yes(r.released) },
  { name: "released_at", get: (r) => r.released_at },
  { name: "review_state", get: (r) => r.review_state },
  { name: "review_reason", get: (r) => joined(r.review_reason) },
  { name: "photo_url", get: (r) => r.source_url },
  { name: "image_id", get: (r) => r.image_id },
  { name: "intake_id", get: (r) => r.intake_id },
];

/** The CSV text, with a byte-order mark so Excel reads names in any script. */
export function intakeCsv(rows) {
  const lines = [INTAKE_CSV_COLUMNS.map((one) => one.name).join(",")];
  for (const row of rows) lines.push(INTAKE_CSV_COLUMNS.map((one) => cell(one.get(row))).join(","));
  return "﻿" + lines.join("\r\n") + "\r\n";
}

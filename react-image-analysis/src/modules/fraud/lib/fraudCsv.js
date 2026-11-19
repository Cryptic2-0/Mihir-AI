/**
 * The fraud employee report as a CSV: one row per upheld ruling, with the
 * employee's two totals repeated on each so the file sorts and filters on its
 * own in a spreadsheet. The same columns the API's report carries.
 */
const KIND_WORD = { fraud: "confirmed fraud", refusal: "refusal upheld" };

export const FRAUD_CSV_COLUMNS = [
  { name: "employee_id", get: (p) => p.emp_id },
  { name: "employee_name", get: (p) => p.name },
  { name: "confirmed_frauds", get: (p) => p.frauds },
  { name: "refusals_upheld", get: (p) => p.refusals_upheld },
  { name: "kind", get: (p, i) => KIND_WORD[i.kind] || i.kind },
  { name: "visit_date", get: (p, i) => i.visit_date },
  { name: "crm_visit_dh_id", get: (p, i) => i.dh_id },
  { name: "ihb_id", get: (p, i) => i.ihb_id },
  { name: "ihb_name", get: (p, i) => i.ihb_name },
  { name: "finding", get: (p, i) => i.finding },
  { name: "finding_detail", get: (p, i) => i.detail },
  { name: "why_refused", get: (p, i) => i.why_refused },
  { name: "head_office_note", get: (p, i) => i.note },
  { name: "ruled_by", get: (p, i) => i.reviewer },
  { name: "ruled_at", get: (p, i) => i.decided_at },
  { name: "photo_url", get: (p, i) => i.photo_url },
  { name: "matched_photo_url", get: (p, i) => i.matched_url },
  { name: "matched_ihb_id", get: (p, i) => i.matched_ihb_id },
  { name: "matched_ihb_name", get: (p, i) => i.matched_ihb_name },
];

export function cell(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** The CSV text, with a byte-order mark so Excel reads names in any script. */
export function fraudCsv(employees) {
  const lines = [FRAUD_CSV_COLUMNS.map((one) => one.name).join(",")];
  for (const person of employees) {
    for (const item of person.items || []) {
      lines.push(FRAUD_CSV_COLUMNS.map((one) => cell(one.get(person, item))).join(","));
    }
  }
  return "﻿" + lines.join("\r\n") + "\r\n";
}

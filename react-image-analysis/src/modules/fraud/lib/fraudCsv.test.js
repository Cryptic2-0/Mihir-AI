import { describe, expect, it } from "vitest";

import { FRAUD_CSV_COLUMNS, fraudCsv } from "./fraudCsv.js";

const PERSON = {
  emp_id: "3453", name: "Ekramul Haque", frauds: 1, refusals_upheld: 1,
  items: [
    { kind: "fraud", visit_date: "2026-04-24", dh_id: 13793532, ihb_id: "233120949",
      ihb_name: "ADEEB, ANJUM", finding: "Same photograph", detail: 'He said "same"',
      note: "Fraud", reviewer: "soumya", decided_at: "2026-10-29 14:23:28",
      photo_url: "https://x/a.png", matched_url: "https://x/b.png", matched_ihb_id: "233088011",
      matched_ihb_name: "TAUSIK PAK ISMAIL" },
    { kind: "refusal", visit_date: "2026-05-01", dh_id: 2, why_refused: "No building in frame" },
  ],
};

describe("the fraud employee CSV", () => {
  it("has one row per ruling, with the employee's totals on each", () => {
    const lines = fraudCsv([PERSON]).trim().split("\r\n");
    expect(lines[0]).toBe(FRAUD_CSV_COLUMNS.map((one) => one.name).join(","));
    expect(lines[0].startsWith("employee_id,employee_name,confirmed_frauds,refusals_upheld,kind,")).toBe(true);
    expect(lines).toHaveLength(3);
    expect(lines[1].startsWith("3453,Ekramul Haque,1,1,confirmed fraud,2026-04-24,13793532,233120949,")).toBe(true);
    expect(lines[2].startsWith("3453,Ekramul Haque,1,1,refusal upheld,2026-05-01,2,")).toBe(true);
  });

  it("quotes commas and quotes", () => {
    const row = fraudCsv([PERSON]).split("\r\n")[1];
    expect(row).toContain('"ADEEB, ANJUM"');
    expect(row).toContain('"He said ""same"""');
  });

  it("starts with a byte-order mark so Excel reads the names right", () => {
    expect(fraudCsv([]).charCodeAt(0)).toBe(0xfeff);
  });
});

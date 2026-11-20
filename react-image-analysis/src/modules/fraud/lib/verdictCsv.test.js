import { describe, expect, it, vi } from "vitest";

import { collectVerdicts, verdictCsv, VERDICT_CSV_COLUMNS, withEmployeeNames } from "./verdictCsv.js";

const ROW = {
  comparison_id: "c1",
  compared_at: "2026-11-19 12:28:09",
  left_visit_date: "2026-10-01",
  right_visit_date: "2026-09-16",
  left_dealer_id: "233188159",
  right_dealer_id: "233071935",
  dealer_name: "Ramesh, Builder",
  left_post_user: "4447",
  right_post_user: "4447",
  same_dealer: false,
  same_user: true,
  similarity_pct: 93,
  days_apart: 15,
  distance_m: 3524.7,
  label: "Same photograph",
  judgement: { fraud: "fraud", fraud_confidence: 0.9, pair_reason: 'Said "same wall"' },
  flags: [{ label: "Same photograph", detail: "Edited copy on another account" }],
  rules: [{ name: "Edited copy on another account" }, { name: "Shared between accounts" }],
  review_state: "awaiting",
  review_reason: ["fraud"],
  challenged: false,
  left_url: "https://example.invalid/a.png",
  right_url: "https://example.invalid/b.png",
};

describe("the Verdict screen's CSV", () => {
  it("writes one line per row under a header, quoting what needs it", () => {
    const text = verdictCsv([ROW]);
    expect(text.charCodeAt(0)).toBe(0xfeff);
    const [header, line] = text.slice(1).trimEnd().split("\r\n");
    expect(header.split(",")).toEqual(VERDICT_CSV_COLUMNS.map((one) => one.name));
    expect(line).toContain("2026-10-01");
    expect(line).toContain('"Ramesh, Builder"');
    expect(line).toContain('"Said ""same wall"""');
    expect(line).toContain("Edited copy on another account; Shared between accounts");
    expect(line).toContain(",no,yes,93,");
  });

  it("writes blanks, not 'undefined', for what a row does not carry", () => {
    const line = verdictCsv([{ comparison_id: "c2" }]).trimEnd().split("\r\n")[1];
    expect(line).not.toContain("undefined");
    expect(line).not.toContain("null");
  });
});

describe("employee names in the CSV", () => {
  it("writes each side's employee name beside its id", () => {
    const names = VERDICT_CSV_COLUMNS.map((one) => one.name);
    expect(names.indexOf("upload_employee_name")).toBe(names.indexOf("upload_employee_id") + 1);
    expect(names.indexOf("matched_employee_name")).toBe(names.indexOf("matched_employee_id") + 1);
    const line = verdictCsv([{ ...ROW, left_post_user_name: "Asha Rao", right_post_user_name: "Asha Rao" }]);
    expect(line).toContain(",4447,Asha Rao,");
  });

  it("looks up each employee once, in batches, and leaves an unknown one blank", async () => {
    const rows = [
      { left_post_user: "1", right_post_user: "2" },
      { left_post_user: "2", right_post_user: "3" },
      { left_post_user: "", right_post_user: null },
    ];
    const lookup = vi.fn(async (ids) => Object.fromEntries(ids.filter((id) => id !== "3").map((id) => [id, `E${id}`])));
    const named = await withEmployeeNames(rows, lookup, { batch: 2 });
    expect(lookup.mock.calls.map(([ids]) => ids)).toEqual([["1", "2"], ["3"]]);
    expect(named.map((r) => [r.left_post_user_name, r.right_post_user_name])).toEqual([
      ["E1", "E2"], ["E2", ""], ["", ""],
    ]);
  });
});

describe("collecting every row behind the page's filters", () => {
  it("pages through with the same filters until the total is reached", async () => {
    const pages = { 0: [ROW, ROW], 2: [ROW] };
    const fetchPage = vi.fn(async (params) => ({ verdicts: pages[params.offset] || [], total: 3 }));
    const progress = vi.fn();
    const rows = await collectVerdicts(fetchPage, { flag: "same_photo", pipeline_state: "in_review" },
      { pageSize: 2, onProgress: progress });
    expect(rows).toHaveLength(3);
    expect(fetchPage.mock.calls.map(([p]) => [p.offset, p.limit, p.flag, p.pipeline_state])).toEqual([
      [0, 2, "same_photo", "in_review"],
      [2, 2, "same_photo", "in_review"],
    ]);
    expect(progress).toHaveBeenLastCalledWith(3, 3);
  });

  it("stops at the cap rather than pulling an unbounded list", async () => {
    const fetchPage = vi.fn(async () => ({ verdicts: [ROW, ROW], total: 1000 }));
    const rows = await collectVerdicts(fetchPage, {}, { pageSize: 2, max: 5 });
    expect(rows).toHaveLength(5);
  });

  it("stops on an empty page even if the total says more", async () => {
    const fetchPage = vi.fn(async ({ offset }) => ({ verdicts: offset ? [] : [ROW], total: 9 }));
    expect(await collectVerdicts(fetchPage, {}, { pageSize: 1 })).toHaveLength(1);
  });
});

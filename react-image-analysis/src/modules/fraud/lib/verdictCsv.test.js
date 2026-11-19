import { describe, expect, it, vi } from "vitest";

import { collectVerdicts, verdictCsv, VERDICT_CSV_COLUMNS } from "./verdictCsv.js";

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

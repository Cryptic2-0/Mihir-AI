import { describe, expect, it } from "vitest";

import { INTAKE_CSV_COLUMNS, intakeCsv } from "./intakeCsv.js";

describe("the Turned away screen's CSV", () => {
  it("writes one line per check under a header, quoting what needs it", () => {
    const text = intakeCsv([{
      checked_at: "2026-11-19 14:01:12", visit_date: "2026-10-06", dealer_id: "233190249",
      dealer_name: "Das, Builders", post_user: "2950", verdict: "reupload",
      primary_reason: "close_up_only", reasons: ["close_up_only", "not_construction"],
      shows_construction: false, challenged: true, challenge_reason: 'He said "it is the site"',
      source_url: "https://example.invalid/p.png",
    }]);
    expect(text.charCodeAt(0)).toBe(0xfeff);
    const [header, line] = text.slice(1).trimEnd().split("\r\n");
    expect(header.split(",")).toEqual(INTAKE_CSV_COLUMNS.map((one) => one.name));
    expect(line).toContain('"Das, Builders"');
    expect(line).toContain("close_up_only; not_construction");
    expect(line).toContain('"He said ""it is the site"""');
    expect(line).toContain(",no,");
    expect(line).not.toContain("undefined");
  });
});

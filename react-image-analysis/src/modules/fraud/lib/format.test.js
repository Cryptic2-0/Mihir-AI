import { describe, expect, it } from "vitest";

import { EMPTY, filedAt, waitingWord } from "./format.js";

describe("waitingWord", () => {
  it("calls a photograph the checks flagged 'Awaiting approval', not 'Challenged'", () => {
    // Stage, 2026-10-26: every row waiting on head office read "Challenged",
    // though nobody had objected to anything.
    expect(waitingWord({ needs_approval: true, challenged: false })).toBe("Awaiting approval");
  });

  it("calls a photograph somebody argued past the door 'Challenged'", () => {
    expect(waitingWord({ needs_approval: true, challenged: true })).toBe("Challenged");
  });
});

describe("filedAt", () => {
  it("shows when a visit was filed, on the visit's own day", () => {
    expect(filedAt("2026-10-23 15:01:06", "2026-10-23")).toBe("2026-10-23 15:01");
  });

  it("hides a timestamp from another day: the CRM rewrote it", () => {
    // entry_timestamp is ON UPDATE CURRENT_TIMESTAMP; 2026-10-14 touched every row.
    expect(filedAt("2026-10-14 15:27:46", "2024-11-25")).toBe(EMPTY);
  });

  it("falls back to the timestamp when the visit has no day", () => {
    expect(filedAt("2026-10-23 15:01:06", null)).toBe("2026-10-23 15:01");
  });
});

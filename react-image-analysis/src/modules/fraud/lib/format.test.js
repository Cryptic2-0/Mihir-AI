import { describe, expect, it } from "vitest";

import { waitingWord } from "./format.js";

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

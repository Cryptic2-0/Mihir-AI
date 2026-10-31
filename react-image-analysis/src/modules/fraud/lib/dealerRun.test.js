import { describe, expect, it } from "vitest";

import { dealerIdFromPath, estimateLine, isRunning, outcomeRows, runSubjectFromPath } from "./dealerRun.js";

const overview = {
  visits: 4,
  checked: 1,
  pending: 1,
  to_queue: 2,
  outcomes: { "not run": 2, waiting: 1, staged: 1 },
  estimate: { door_inr: 0.66, past_door_inr_each: [0.33, 1.73], worst_inr: 4.12 },
};

describe("dealer run", () => {
  it("reads the dealer number off the URL", () => {
    expect(dealerIdFromPath("/dealer-run/233100001")).toBe("233100001");
    expect(dealerIdFromPath("/dealer-run")).toBe("");
    // A broken escape is no subject, not a thrown error.
    expect(dealerIdFromPath("/dealer-run/%E0")).toBe("");
    expect(runSubjectFromPath("/dealer-run/user/%E0")).toEqual({ kind: "user", id: "" });
    expect(dealerIdFromPath("/fraud/dealer-run/233100001/")).toBe("233100001");
    // An employee's run: `/dealer-run/user/<emp_id>`.
    expect(runSubjectFromPath("/dealer-run/user/4666")).toEqual({ kind: "user", id: "4666" });
    expect(runSubjectFromPath("/dealer-run/233100001")).toEqual({ kind: "dealer", id: "233100001" });
    expect(runSubjectFromPath("/dealer-run")).toEqual({ kind: "dealer", id: "" });
  });

  it("is running while any visit waits or runs", () => {
    expect(isRunning(overview)).toBe(true);
    expect(isRunning({ ...overview, pending: 0 })).toBe(false);
    expect(isRunning(null)).toBe(false);
  });

  it("states the cost of what is left to run, door first", () => {
    expect(estimateLine(overview)).toBe(
      "₹0.66 at the door for 2 visits; each one the door passes adds ₹0.33–1.73 (at most ₹4.12 in all)",
    );
    expect(estimateLine({ ...overview, to_queue: 0 })).toBe("Nothing left to run.");
  });

  it("lists outcomes most decisive first, leaving out the empty ones", () => {
    expect(outcomeRows({ outcomes: { "not run": 2, fraud: 1, staged: 3, waiting: 0 } })).toEqual([
      ["fraud", 1],
      ["staged", 3],
      ["not run", 2],
    ]);
  });
});

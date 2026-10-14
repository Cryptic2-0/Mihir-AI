import { describe, expect, it } from "vitest";

import { SKELETON_AFTER_MS, showAfter } from "./useDelayed.js";

describe("a loading state shown only when the load is slow", () => {
  it("shows nothing for a load still inside the grace period", () => {
    expect(showAfter(true, SKELETON_AFTER_MS - 1)).toBe(false);
  });

  it("shows once the load has run past it", () => {
    expect(showAfter(true, SKELETON_AFTER_MS)).toBe(true);
  });

  it("never shows when nothing is loading", () => {
    expect(showAfter(false, 10_000)).toBe(false);
  });

  it("waits 200 ms by default, which a warm load (about 50 ms) never reaches", () => {
    expect(SKELETON_AFTER_MS).toBe(200);
  });
});

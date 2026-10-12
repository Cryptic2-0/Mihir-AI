import { describe, expect, it } from "vitest";

import { waitBeforeLoad } from "./listLoad.js";

describe("list loading", () => {
  it("does not wait before the first load", () => {
    expect(waitBeforeLoad(false)).toBe(0);
  });

  it("debounces every load after the first, which is when typing happens", () => {
    expect(waitBeforeLoad(true)).toBe(250);
    expect(waitBeforeLoad(true, 400)).toBe(400);
  });
});

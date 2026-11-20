// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";

import { lookupNames, nameAndId, photosLoaded } from "./listPdf.js";

describe("names for the PDF", () => {
  it("looks up each employee and IHB once, in batches, side by side", async () => {
    const rows = [
      { a: "1", b: "2", ihb: "10" },
      { a: "2", b: "3", ihb: "10" },
      { a: "", b: null, ihb: "" },
    ];
    const lookup = vi.fn(async (users, dealers) => ({
      users: Object.fromEntries(users.map((id) => [id, `E${id}`])),
      dealers: Object.fromEntries(dealers.map((id) => [id, `D${id}`])),
    }));
    const names = await lookupNames(rows, { users: (r) => [r.a, r.b], dealers: (r) => [r.ihb] }, lookup, { batch: 2 });
    expect(lookup.mock.calls).toEqual([[["1", "2"], ["10"]], [["3"], []]]);
    expect(names).toEqual({ users: { 1: "E1", 2: "E2", 3: "E3" }, dealers: { 10: "D10" } });
  });

  it("writes a name beside its id, the id alone when unknown, a dash when there is none", () => {
    expect(nameAndId({ 7: "Asha Rao" }, "7")).toBe("Asha Rao (7)");
    expect(nameAndId({}, "7")).toBe("7");
    expect(nameAndId({}, "")).toBe("—");
  });
});

describe("waiting for the photographs", () => {
  function img(src, complete, naturalWidth = 10) {
    const node = document.createElement("img");
    if (src) node.setAttribute("src", src);
    Object.defineProperty(node, "complete", { value: complete });
    Object.defineProperty(node, "naturalWidth", { value: naturalWidth });
    return node;
  }

  it("counts a photo as done once loaded or failed, and not while it is still coming", () => {
    const box = document.createElement("div");
    box.append(
      img("a.png", true),
      img("b.png", false),
      img("", false), // a protected photo whose bytes are still on their way
      img("c.png", true, 0), // broken
    );
    const gone = document.createElement("span");
    gone.setAttribute("role", "img"); // EvidenceImage's "Photograph unavailable"
    box.append(gone);
    expect(photosLoaded(box)).toEqual({ done: 3, of: 5, failed: 2 });
  });

  it("has nothing to wait for without a copy", () => {
    expect(photosLoaded(null)).toEqual({ done: 0, of: 0, failed: 0 });
  });
});

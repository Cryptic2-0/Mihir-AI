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

import { funnelTiles, groupByEmployee } from "./listPdf.js";

describe("the PDF, grouped by field employee", () => {
  const rows = [
    { id: 1, emp: "7" }, { id: 2, emp: "8" }, { id: 3, emp: "7" },
    { id: 4, emp: "" }, { id: 5, emp: "9" }, { id: 6, emp: "9" }, { id: 7, emp: "9" },
  ];

  it("keeps the Employees view's order, then anyone it missed by size, and nobody last", () => {
    const order = [{ emp_id: "8", rows: 40 }, { emp_id: "7", rows: 30 }, { emp_id: "", rows: 1 }];
    const groups = groupByEmployee(rows, (r) => r.emp, order);
    expect(groups.map((g) => [g.emp_id, g.rows.map((r) => r.id)])).toEqual([
      ["8", [2]], ["7", [1, 3]], ["9", [5, 6, 7]], ["", [4]],
    ]);
    expect(groups[0].stats).toEqual({ emp_id: "8", rows: 40 });
    expect(groups[2].stats).toBeNull();
  });

  it("orders by how many entries each has when there is no Employees view to follow", () => {
    expect(groupByEmployee(rows, (r) => r.emp, null).map((g) => g.emp_id)).toEqual(["9", "7", "8", ""]);
  });
});

describe("the funnel, in words", () => {
  it("says what was processed and where it ended, never what it cost", () => {
    const tiles = funnelTiles({
      total: 100, rejected_local: 2, described: 3, held: 40, released: 1,
      queued_fraud: 4, in_review: 10, cleared: 15, closed: 5, staged: 20, corpus: 900,
    });
    expect(tiles).toEqual([
      { label: "Photos processed", value: 100 },
      { label: "Turned away at intake", value: 40 },
      { label: "Flagged, waiting on head office", value: 10, tone: "bad" },
      { label: "Confirmed fraud", value: 5, tone: "bad" },
      { label: "Passed the fraud check", value: 35 },
      { label: "Still being checked", value: 8 },
      { label: "Not an image", value: 2 },
    ]);
  });

  it("has nothing to say without counts", () => {
    expect(funnelTiles(null)).toEqual([]);
  });
});

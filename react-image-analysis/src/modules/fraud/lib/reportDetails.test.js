import { describe, expect, it } from "vitest";

import { DETAIL_GROUPS, STORAGE_KEY, defaultTicks, loadTicks, rowState, saveTicks } from "./reportDetails.js";

/** A stand-in for localStorage that remembers what it is given. */
function memory(initial = {}) {
  const held = { ...initial };
  return {
    held,
    getItem: (key) => (key in held ? held[key] : null),
    setItem: (key, value) => { held[key] = value; },
  };
}

const BLOCKED = {
  getItem() { throw new Error("storage is blocked"); },
  setItem() { throw new Error("storage is blocked"); },
};

describe("the report's detail ticks", () => {
  it("starts from the agreed defaults, one key per popup row", () => {
    const ticks = defaultTicks();
    expect(ticks.strength).toBe(true);
    expect(ticks.crm).toBe(true);
    expect(ticks.steel).toBe(false);
    expect(ticks.note).toBe(false);
    const keys = DETAIL_GROUPS.flatMap((group) => group.rows.map((row) => row.key));
    expect(Object.keys(ticks).sort()).toEqual([...keys].sort());
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("carries a source on every row, and only 'ours' or 'CRM'", () => {
    for (const group of DETAIL_GROUPS) {
      for (const row of group.rows) expect(["ours", "CRM"]).toContain(row.source);
    }
  });

  it("remembers what was ticked, and ignores a stored key that no longer exists", () => {
    const storage = memory({ [STORAGE_KEY]: JSON.stringify({ steel: true, strength: false, gone: true, days: "yes" }) });
    const ticks = loadTicks(storage);
    expect(ticks.steel).toBe(true);        // stored, known, a boolean
    expect(ticks.strength).toBe(false);
    expect(ticks.days).toBe(true);         // stored but not a boolean: the default stands
    expect("gone" in ticks).toBe(false);   // stored but unknown: dropped
  });

  it("falls back to the defaults when storage is blocked or holds rubbish", () => {
    expect(loadTicks(BLOCKED)).toEqual(defaultTicks());
    expect(loadTicks(memory({ [STORAGE_KEY]: "{not json" }))).toEqual(defaultTicks());
    expect(() => saveTicks({ strength: false }, BLOCKED)).not.toThrow();
  });

  it("saves and loads the same ticks", () => {
    const storage = memory();
    saveTicks({ ...defaultTicks(), steel: true }, storage);
    expect(loadTicks(storage).steel).toBe(true);
  });
});

describe("rowState", () => {
  const coverage = { crm: { have: 35, of: 35 }, differs: { have: 0, of: 35 }, strength: { have: 12, of: 35 } };

  it("greys a CRM row when the CRM could not be read", () => {
    const state = rowState("crm", coverage, false);
    expect(state.empty).toBe(true);
    expect(state.reason).toMatch(/CRM/);
    expect(rowState("crm", coverage, true).empty).toBe(false);
  });

  it("greys a row nothing is on file for, and says how many have it otherwise", () => {
    expect(rowState("differs", coverage, true)).toMatchObject({ have: 0, of: 35, empty: true });
    expect(rowState("strength", coverage, true)).toMatchObject({ have: 12, of: 35, empty: false });
  });

  it("treats a key the coverage does not mention as nothing on file", () => {
    expect(rowState("copy", coverage, true).empty).toBe(true);
  });
});

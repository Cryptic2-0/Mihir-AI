import { describe, expect, it } from "vitest";

import { fillYear, groupByMonth, monthWord, yearMonths } from "./months.js";

const NOV_2026 = new Date(2026, 10, 6);

describe("the month graph's window", () => {
  it("is April 2026 to March 2027, twelve months, across the new year", () => {
    const months = yearMonths();
    expect(months).toHaveLength(12);
    expect(months[0]).toBe("2026-04");
    expect(months[8]).toBe("2026-12");
    expect(months[9]).toBe("2027-01");
    expect(months[11]).toBe("2027-03");
  });

  it("always has twelve slots, even with nothing filed", () => {
    for (const none of [undefined, null, []]) {
      const { slots, outside } = fillYear(none, { today: NOV_2026 });
      expect(slots).toHaveLength(12);
      expect(slots.every((slot) => slot.visits === 0)).toBe(true);
      expect(outside).toBe(0);
    }
  });

  it("puts each month the server sent in its own slot and leaves the gaps at zero", () => {
    const { slots } = fillYear(
      [
        { month: "2026-04", visits: 10, examined: 4, refused: 1, flagged: 0 },
        { month: "2026-05", visits: 0, examined: 0, refused: 0, flagged: 0 },
        { month: "2026-07", visits: 7, examined: 2, refused: 0, flagged: 1 },
      ],
      { today: NOV_2026 },
    );
    expect(slots[0]).toMatchObject({ month: "2026-04", visits: 10, examined: 4, refused: 1 });
    expect(slots[1]).toMatchObject({ month: "2026-05", visits: 0 });
    expect(slots[2]).toMatchObject({ month: "2026-06", visits: 0 });
    expect(slots[3]).toMatchObject({ month: "2026-07", visits: 7, flagged: 1 });
  });

  it("marks the months after this one as still to come, and this one as not", () => {
    const { slots } = fillYear([], { today: NOV_2026 });
    const by = Object.fromEntries(slots.map((slot) => [slot.month, slot.future]));
    expect(by["2026-10"]).toBe(false);
    expect(by["2026-11"]).toBe(false);
    expect(by["2026-12"]).toBe(true);
    expect(by["2027-03"]).toBe(true);
  });

  it("counts, and does not draw, visits that fall outside the twelve months", () => {
    const { slots, outside } = fillYear(
      [
        { month: "2026-03", visits: 5 },
        { month: "2026-04", visits: 3 },
        { month: "2027-04", visits: 2 },
      ],
      { today: NOV_2026 },
    );
    expect(slots[0].visits).toBe(3);
    expect(slots.reduce((sum, slot) => sum + slot.visits, 0)).toBe(3);
    expect(outside).toBe(7);
  });
});

describe("groupByMonth", () => {
  it("groups neighbouring rows by the month they were filed, keeping their order", () => {
    const rows = [
      { id: 1, visit_date: "2026-10-30" },
      { id: 2, visit_date: "2026-10-02" },
      { id: 3, visit_date: "2026-09-28" },
      { id: 4, visit_date: "2026-10-01" },
    ];
    const groups = groupByMonth(rows);
    expect(groups.map((group) => group.month)).toEqual(["2026-10", "2026-09", "2026-10"]);
    expect(groups[0].rows.map((row) => row.id)).toEqual([1, 2]);
  });

  it("falls back to the time the visit was entered, and files a row with no date apart", () => {
    const groups = groupByMonth([
      { id: 1, entry_timestamp: "2026-08-14 10:00:00" },
      { id: 2 },
    ]);
    expect(groups.map((group) => group.month)).toEqual(["2026-08", ""]);
  });

  it("is empty for no rows", () => {
    expect(groupByMonth([])).toEqual([]);
  });
});

describe("monthWord", () => {
  it("spells a stamp short or long, and survives rubbish", () => {
    expect(monthWord("2026-04")).toBe("Apr");
    expect(monthWord("2027-01", true)).toBe("Jan 2027");
    expect(monthWord("nonsense")).toBe("nonsense");
    expect(monthWord("")).toBe("—");
  });
});

import { describe, expect, it } from "vitest";

import { NONE, decoyVisitFields, employeeLabel, ihbLabel } from "./decoyForm.js";

const ihbs = [
  { id: 3, dealer_id: "233154296", name: "Vijay Ji", latitude: 22.5726, longitude: 88.3639, location: "Salt Lake" },
  { id: 7, dealer_id: "233119732", name: "", latitude: 22.5958, longitude: 88.2636, location: "" },
];
const employees = [
  { id: 1, post_user: "4049", name: "Sachin Kumar" },
  { id: 2, post_user: "2659", name: "" },
];

describe("decoy form", () => {
  it("sends nothing of its own when no employee or IHB is chosen", () => {
    expect(decoyVisitFields({ ihbId: NONE, employeeId: NONE, ihbs, employees })).toEqual({});
  });

  it("files under the chosen IHB, at its place, by the chosen employee", () => {
    expect(decoyVisitFields({ ihbId: "3", employeeId: "1", ihbs, employees })).toEqual({
      dealer_id: "233154296",
      latitude: 22.5726,
      longitude: 88.3639,
      location: "Salt Lake",
      post_user: "4049",
    });
  });

  it("leaves out an IHB's blank address, so it is not blanked on the visit", () => {
    expect(decoyVisitFields({ ihbId: "7", employeeId: NONE, ihbs, employees })).toEqual({
      dealer_id: "233119732",
      latitude: 22.5958,
      longitude: 88.2636,
    });
  });

  it("sends a backdated visit date, and none when left blank", () => {
    expect(decoyVisitFields({ employeeId: "2", ihbs, employees, visitDate: "2026-09-12" })).toEqual({
      post_user: "2659",
      visit_date: "2026-09-12",
    });
    expect(decoyVisitFields({ employeeId: "2", ihbs, employees, visitDate: " " })).toEqual({ post_user: "2659" });
  });

  it("ignores a choice that has since been removed", () => {
    expect(decoyVisitFields({ ihbId: "99", employeeId: "99", ihbs, employees })).toEqual({});
  });

  it("labels each choice with what tells it apart", () => {
    expect(ihbLabel(ihbs[0])).toBe("233154296 · Vijay Ji · Salt Lake");
    expect(ihbLabel(ihbs[1])).toBe("233119732 · 22.5958, 88.2636");
    expect(employeeLabel(employees[0])).toBe("4049 · Sachin Kumar");
    expect(employeeLabel(employees[1])).toBe("2659");
  });
});

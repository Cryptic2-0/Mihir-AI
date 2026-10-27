import { describe, expect, it } from "vitest";

import { WHERE_LOOKUP, WHERE_TYPED, decoyVisitFields, siteLabel, siteValue } from "./decoyForm.js";

const sites = [
  { site_id: 3, name: "Salt Lake", latitude: 22.5726, longitude: 88.3639 },
  { site_id: 7, name: "Howrah", latitude: 22.5958, longitude: 88.2636 },
];

describe("decoy form", () => {
  it("sends no place when the link's visit or the home site decides it", () => {
    expect(decoyVisitFields({ where: WHERE_LOOKUP, sites })).toEqual({});
  });

  it("sends a saved place's coordinates as the upload's own", () => {
    expect(decoyVisitFields({ where: siteValue(sites[1]), sites })).toEqual({
      latitude: 22.5958,
      longitude: 88.2636,
    });
  });

  it("sends typed coordinates only when both are given", () => {
    expect(decoyVisitFields({ where: WHERE_TYPED, sites, latitude: " 22.6 ", longitude: "88.4" }))
      .toEqual({ latitude: "22.6", longitude: "88.4" });
    expect(decoyVisitFields({ where: WHERE_TYPED, sites, latitude: "22.6", longitude: "" })).toEqual({});
  });

  it("sends the visit fields that were filled in, and none that were left blank", () => {
    expect(decoyVisitFields({
      where: WHERE_LOOKUP, sites, dealerId: " 233154296 ", postUser: "4049",
      visitDate: "2026-09-12", location: "  ",
    })).toEqual({ dealer_id: "233154296", post_user: "4049", visit_date: "2026-09-12" });
  });

  it("ignores a saved place that has since been removed", () => {
    expect(decoyVisitFields({ where: "site:99", sites })).toEqual({});
  });

  it("labels a saved place with its coordinates", () => {
    expect(siteLabel(sites[0])).toBe("Salt Lake · 22.5726, 88.3639");
  });
});

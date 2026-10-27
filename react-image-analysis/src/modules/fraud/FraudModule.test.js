import { describe, expect, it } from "vitest";

import { routeFor, screenFromLocation } from "./routes.js";

describe("fraud module routes", () => {
  it.each([
    ["/fraud/rules", "rules"],
    ["/fraud/report/pipeline", "pipeline"],
    ["/fraud/report/pipeline/records", "pipeline-records"],
    ["/fraud/report/pipeline/intake", "intake-queue"],
    ["/fraud/report/verdict", "verdict"],
    ["/fraud/report/stage", "stage"],
    ["/fraud/report/intake", "intake"],
    // The Detection tab itself, which opens on the first of its two halves.
    ["/fraud/report/detection", "verdict"],
    // A report route nobody serves falls back rather than blanking the screen.
    ["/fraud/report/review", "pipeline"],
    ["/fraud/history", "history"],
    ["/fraud/workflow/image-123", "workflow"],
    ["/fraud/decoy", "decoy"],
  ])("maps %s to %s", (path, screen) => {
    expect(screenFromLocation(path)).toBe(screen);
  });

  it("keeps workflow image identity in the URL", () => {
    expect(routeFor("workflow", { subject: { image_id: "image/123" } })).toBe(
      "/fraud/workflow/image%2F123",
    );
  });

  it("keeps report navigation inside the report route", () => {
    expect(routeFor("intake")).toBe("/fraud/report/intake");
  });

  it("keeps drilldown filters in shareable URLs", () => {
    expect(routeFor("pipeline-records", { filters: { state: "held", dealer_id: "a/b" } })).toBe(
      "/fraud/report/pipeline/records?state=held&dealer_id=a%2Fb",
    );
    expect(routeFor("intake-queue", { filters: { state: "active" } })).toBe(
      "/fraud/report/pipeline/intake?state=active",
    );
  });
});

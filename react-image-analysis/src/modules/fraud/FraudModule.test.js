import { describe, expect, it } from "vitest";

import { routeFor, screenFromLocation } from "./routes.js";

describe("fraud module routes", () => {
  it.each([
    ["/fraud/rules", "rules"],
    ["/fraud/watch", "watch"],
    ["/fraud/report/pipeline", "pipeline"],
    ["/fraud/report/verdict", "verdict"],
    ["/fraud/report/review", "review"],
    ["/fraud/report/stage", "stage"],
    ["/fraud/report/intake", "intake"],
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
    expect(routeFor("review")).toBe("/fraud/report/review");
  });
});

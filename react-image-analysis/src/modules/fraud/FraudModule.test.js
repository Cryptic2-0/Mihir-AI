import { describe, expect, it } from "vitest";

import { canonicalLocation, pipelineDestination, routeFor, screenFromLocation } from "./routes.js";

describe("fraud module routes", () => {
  it.each([
    ["/rules", "rules"],
    ["/report/pipeline", "pipeline"],
    ["/report/verdict", "verdict"],
    ["/report/stage", "stage"],
    ["/report/intake", "intake"],
    // The Detection tab itself, which opens on the first of its two halves.
    ["/report/detection", "verdict"],
    // A report route nobody serves falls back rather than blanking the screen.
    ["/report/review", "pipeline"],
    ["/history", "history"],
    ["/workflow/image-123", "workflow"],
    ["/decoy", "decoy"],
  ])("maps %s to %s", (path, screen) => {
    expect(screenFromLocation(path)).toBe(screen);
  });

  it("keeps workflow image identity in the URL", () => {
    expect(routeFor("workflow", { subject: { image_id: "image/123" } })).toBe(
      "/workflow/image%2F123",
    );
  });

  it("keeps report navigation inside the report route", () => {
    expect(routeFor("intake")).toBe("/report/intake");
  });

  it("keeps drilldown filters in shareable URLs", () => {
    expect(routeFor("intake", { filters: { pipeline_state: "held", dealer_id: "a/b" } })).toBe(
      "/report/intake?pipeline_state=held&dealer_id=a%2Fb",
    );
  });

  it.each([
    ["held", "/report/intake?pipeline_state=held"],
    ["released", "/report/intake?pipeline_state=released"],
    ["in_review", "/report/verdict?pipeline_state=in_review&show=all"],
    ["cleared", "/report/verdict?pipeline_state=cleared&show=all"],
    ["closed", "/report/verdict?pipeline_state=closed&show=all"],
    ["staged", "/report/stage"],
    ["described", "/report/pipeline?state=described#photographs"],
    ["rejected_local", "/report/pipeline?state=rejected_local#photographs"],
    ["queued_fraud", "/report/pipeline?state=queued_fraud#photographs"],
    ["corpus", "/report/pipeline?state=corpus#photographs"],
    ["waiting", "/report/pipeline?queue=intake#queues"],
  ])("opens %s in an existing screen", (state, target) => {
    expect(pipelineDestination(state)).toBe(target);
  });

  it.each([
    [{ pathname: "/fraud/report/pipeline", search: "?state=corpus", hash: "#photographs" }, "/report/pipeline?state=corpus#photographs"],
    [{ pathname: "/fraud/workflow/image%2F123", search: "?source_url=photo" }, "/workflow/image%2F123?source_url=photo"],
    [{ pathname: "/fraud/report/pipeline/records", search: "?state=held&dealer_id=42" }, "/report/intake?pipeline_state=held&dealer_id=42"],
    [{ pathname: "/report/pipeline/records", search: "?state=staged" }, "/report/stage"],
    [{ pathname: "/fraud/report/pipeline/intake", search: "?state=waiting&offset=50" }, "/report/pipeline?queue=intake&queue_state=waiting&queue_offset=50#queues"],
    [{ pathname: "/report/pipeline" }, null],
  ])("redirects old links without adding screens", (location, target) => {
    expect(canonicalLocation(location)).toBe(target);
  });
});

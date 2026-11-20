import { describe, expect, it, vi } from "vitest";

import {
  canonicalLocation,
  historySubject,
  pipelineDestination,
  routeFor,
  safeDecode,
  screenFromLocation,
  workflowSubject,
} from "./routes.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

describe("fraud module routes", () => {
  it.each([
    ["/rules", "rules"],
    ["/report/pipeline", "pipeline"],
    ["/report/verdict", "verdict"],
    ["/report/stage", "stage"],
    ["/report/intake", "intake"],
    ["/report/challenged", "challenged"],
    // The Detection tab itself, which opens on the first of its two halves.
    ["/report/detection", "verdict"],
    // A report route nobody serves falls back rather than blanking the screen.
    ["/report/review", "pipeline"],
    ["/history", "history"],
    ["/workflow/image-123", "workflow"],
    // Decoy upload is gone: its old address is no screen, so Stage rules.
    ["/decoy", "rules"],
    ["/dealer-run", "dealer"],
    ["/dealer-run/233100001", "dealer"],
  ])("maps %s to %s", (path, screen) => {
    expect(screenFromLocation(path)).toBe(screen);
  });

  it("gives the Challenged view its own report route", () => {
    expect(routeFor("challenged")).toBe("/report/challenged");
    expect(routeFor("challenged", { filters: { verdict: "reupload", offset: 0 } })).toBe("/report/challenged");
  });

  it("keeps the History subject in the URL", () => {
    expect(routeFor("history", { subject: { kind: "user", id: "4666", label: "Ruhul" } })).toBe("/history/user/4666");
    expect(routeFor("history", { subject: { kind: "dealer", id: "233114087" } })).toBe("/history/dealer/233114087");
    expect(routeFor("history")).toBe("/history");
    expect(screenFromLocation("/history/user/4666")).toBe("history");
    expect(historySubject("/history/dealer/233114087")).toEqual({ kind: "dealer", id: "233114087", label: "" });
    expect(historySubject("/history/user/4666", { subject: { kind: "user", id: "4666", label: "Ruhul" } }).label).toBe("Ruhul");
    expect(historySubject("/history/user/4666", { subject: { kind: "dealer", id: "4666", label: "Other" } }).label).toBe("");
    expect(historySubject("/history")).toBeNull();
    expect(historySubject("/history/robot/1")).toBeNull();
    // A broken escape is no subject, not a crash of the whole module.
    expect(historySubject("/history/user/%E0")).toBeNull();
  });

  it("keeps the dealer of a dealer run in the URL, so a demo link can be shared", () => {
    expect(routeFor("dealer")).toBe("/dealer-run");
    expect(routeFor("dealer", { dealerId: "233100001" })).toBe("/dealer-run/233100001");
    expect(routeFor("dealer", { dealerId: "4666", kind: "user" })).toBe("/dealer-run/user/4666");
    expect(screenFromLocation("/dealer-run/user/4666")).toBe("dealer");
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
    ["in_review", "/report/verdict?pipeline_state=in_review"],
    ["cleared", "/report/verdict?pipeline_state=cleared"],
    ["closed", "/report/verdict?pipeline_state=closed"],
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
    [{ pathname: "/report/verdict", search: "?pipeline_state=in_review&show=all" }, "/report/verdict?pipeline_state=in_review"],
    [{ pathname: "/report/verdict", search: "?pipeline_state=closed&show=all&offset=0" }, "/report/verdict?pipeline_state=closed"],
    [{ pathname: "/fraud/report/pipeline/records", search: "?state=cleared&show=all" }, "/report/verdict?pipeline_state=cleared"],
    [{ pathname: "/report/pipeline", search: "?queue=intake&queue_state=active&queue_offset=0" }, "/report/pipeline?queue=intake"],
    [{ pathname: "/report/intake", search: "?verdict=reupload&dealer_id=&reason=&offset=0" }, "/report/intake"],
    [{ pathname: "/report/verdict", search: "?show=all" }, null],
    [{ pathname: "/report/verdict", search: "?pipeline_state=closed&show=flagged" }, null],
    [{ pathname: "/report/intake", search: "?verdict=" }, null],
  ])("redirects old links without adding screens", (location, target) => {
    expect(canonicalLocation(location)).toBe(target);
  });

  it("omits implied redirect defaults while preserving actual filter choices", () => {
    expect(routeFor("verdict", { filters: { pipeline_state: "cleared", show: "all", offset: 0 } })).toBe(
      "/report/verdict?pipeline_state=cleared",
    );
    expect(routeFor("verdict", { filters: { pipeline_state: "cleared", show: "flagged", dealer_id: "42", offset: 50 } })).toBe(
      "/report/verdict?pipeline_state=cleared&show=flagged&dealer_id=42&offset=50",
    );
  });
});

describe("safeDecode", () => {
  it("decodes an escape and gives null for a broken one", () => {
    expect(safeDecode("a%20b")).toBe("a b");
    expect(safeDecode("%E0")).toBeNull();
  });
});

describe("workflowSubject", () => {
  it("a broken escape in /workflow/%E0 names no subject and does not throw", () => {
    expect(workflowSubject({ pathname: "/workflow/%E0", search: "", state: null })).toBeNull();
    expect(workflowSubject({ pathname: "/workflow/a%20b", search: "", state: null })).toEqual({ image_id: "a b", label: "a b" });
  });
});

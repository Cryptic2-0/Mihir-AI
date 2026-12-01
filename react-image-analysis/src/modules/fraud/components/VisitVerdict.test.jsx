// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { decideReview, getReviewItem, getVerdict } from "../api.js";
import VisitVerdict, { opensAsVerdict } from "./VisitVerdict.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  getVerdict: vi.fn(),
  decideReview: vi.fn(),
  getReviewItem: vi.fn(async () => ({ rules: [], judge_reason: "" })),
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const VISIT = {
  dh_id: 7, stage: "flagged", comparison_id: "c1", source_url: "https://example.invalid/a.png",
  visit_date: "2026-10-01", dealer_name: "Ramesh Builder",
};

describe("which History visits open in the Verdict window", () => {
  it("a flagged visit, or any visit under the Flagged or Fraud tab, with a comparison", () => {
    expect(opensAsVerdict(VISIT, "all")).toBe(true);
    expect(opensAsVerdict({ ...VISIT, stage: "examined" }, "fraud")).toBe(true);
    expect(opensAsVerdict({ ...VISIT, stage: "examined" }, "flagged")).toBe(true);
    expect(opensAsVerdict({ ...VISIT, stage: "refused" }, "refused")).toBe(false);
    expect(opensAsVerdict({ ...VISIT, comparison_id: null }, "fraud")).toBe(false);
    expect(opensAsVerdict(null, "fraud")).toBe(false);
  });
});

describe("a flagged visit, opened", () => {
  it("reads its comparison and draws the Verdict screen's window", async () => {
    getVerdict.mockResolvedValue({
      comparison_id: "c1",
      left_url: "https://example.invalid/a.png",
      right_url: "https://example.invalid/b.png",
      left_visit_date: "2026-10-01",
      right_visit_date: "2026-09-16",
      flags: [{ key: "same_photo", label: "Same photograph", detail: "The same wall, re-photographed." }],
      rules: [{ id: "r1", name: "Shared between accounts", outcome: "fraud" }],
      judgement: { fraud: "fraud" },
      review_state: "upheld",
      review_decided_by: "soumya",
      compared_at: "2026-11-19 12:28:09",
    });
    render(<VisitVerdict row={VISIT} baseUrl="/api" onClose={() => {}} />);

    await waitFor(() => expect(screen.getByText("Rules that fired")).toBeTruthy());
    expect(getVerdict.mock.calls[0].slice(0, 2)).toEqual(["/api", "c1"]);
    expect(screen.getByRole("heading", { name: "Same photograph" })).toBeTruthy();
    expect(screen.getByText("The same wall, re-photographed.")).toBeTruthy();
    expect(screen.getAllByText("Flag upheld").length).toBeGreaterThan(0);
  });

  it("falls back to the visit window when the comparison cannot be read", async () => {
    getVerdict.mockRejectedValue(new Error("gone"));
    render(<VisitVerdict row={VISIT} baseUrl="/api" onClose={() => {}} />);

    await waitFor(() => expect(screen.getByText("What happened to it")).toBeTruthy());
  });

  it("says so when a ruling cannot be saved, instead of resetting quietly", async () => {
    getVerdict.mockResolvedValue({
      comparison_id: "c1",
      left_url: "https://example.invalid/a.png",
      right_url: "https://example.invalid/b.png",
      judgement: { fraud: "suspected" },
      review_state: "awaiting",
      review_image_id: "img-1",
      review_subject: "dh:7",
    });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    decideReview.mockRejectedValue(new Error("The service is unreachable."));
    const onChanged = vi.fn();
    render(<VisitVerdict row={VISIT} baseUrl="/api" onClose={() => {}} onChanged={onChanged} />);

    fireEvent.click(await screen.findByRole("button", { name: "Fraud" }));

    expect((await screen.findByRole("alert")).textContent).toContain("The service is unreachable.");
    expect(decideReview.mock.calls[0][1]).toBe("img-1");
    expect(onChanged).not.toHaveBeenCalled();
  });
});

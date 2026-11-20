// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";

import { IntakePdfEntry, VerdictPdfEntry, intakePdfNames, verdictPdfNames } from "./ListPdfEntries.jsx";
import { resolveNames } from "../api.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({ ...await importOriginal(), resolveNames: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const NAMES = {
  users: { 4447: "Asha Rao", 5555: "Ravi Das" },
  dealers: { 233071935: "Gupta Builders" },
};

const PAIR = {
  comparison_id: "c1",
  compared_at: "2026-11-19T12:28:09",
  left_url: "https://example.invalid/a.png",
  right_url: "https://example.invalid/b.png",
  left_visit_date: "2026-10-01",
  right_visit_date: "2026-09-16",
  left_dealer_id: "233188159",
  right_dealer_id: "233071935",
  dealer_name: "Ramesh Builder",
  left_post_user: "4447",
  right_post_user: "5555",
  same_dealer: false,
  same_user: false,
  similarity_pct: 93,
  days_apart: 15,
  distance_m: 3524.7,
  flags: [{ key: "same_photo", label: "Same photograph", detail: "The same wall, re-photographed." }],
  rules: [{ id: "r1", name: "Shared between accounts", outcome: "fraud" }],
  judgement: { fraud: "fraud", fraud_confidence: 0.9, pair_reason: "Same wall and gate." },
  review_state: "upheld",
  review_decided_by: "soumya",
  review_decided_at: "2026-10-30T10:00:00",
  review_note: "Confirmed with the area manager",
  challenged: true,
  challenger: "4447",
  challenge_reason: "It is a different site",
};

describe("a verdict row in the PDF", () => {
  it("draws both photographs with who filed them and where, and the whole finding", () => {
    const { container } = render(<VerdictPdfEntry row={PAIR} names={NAMES} index={3} />);
    const text = container.textContent;
    expect(container.querySelector(".pdf-entry")).toBeTruthy();
    expect(container.querySelectorAll("img")).toHaveLength(2);
    expect(text).toContain("3. Same photograph");
    expect(text).toContain("Ramesh Builder (233188159)");
    expect(text).toContain("Gupta Builders (233071935)");
    expect(text).toContain("Asha Rao (4447)");
    expect(text).toContain("Ravi Das (5555)");
    expect(text).toContain("93%");
    expect(text).toContain("15 days");
    expect(text).toContain("3.5 km");
    expect(text).toContain("The same wall, re-photographed.");
    expect(text).toContain("Shared between accounts");
    expect(text).toContain("Same wall and gate.");
    expect(text).toContain("Fraud, 90% sure");
    expect(text).toContain("It is a different site");
    expect(text).toContain("Flag upheld");
    expect(text).toContain("soumya");
    expect(text).toContain("Confirmed with the area manager");
  });

  it("names a row only a rule raised by its rule, and draws the upload alone when nothing is flagged", () => {
    const ruled = render(<VerdictPdfEntry row={{ ...PAIR, flags: [] }} names={NAMES} index={1} />);
    expect(ruled.container.textContent).toContain("1. Shared between accounts");
    cleanup();
    const clean = render(
      <VerdictPdfEntry row={{ ...PAIR, flags: [], rules: [], review_state: null }} names={{}} index={1} />,
    );
    expect(clean.container.textContent).toContain("1. Nothing flagged");
    expect(clean.container.querySelectorAll("img")).toHaveLength(1);
  });

  it("looks up both employees and the matched IHB", async () => {
    resolveNames.mockResolvedValue({ users: { 4447: "Asha Rao" }, dealers: {} });
    const names = await verdictPdfNames("/api")([PAIR], undefined);
    expect(resolveNames.mock.calls[0].slice(1, 3)).toEqual([["4447", "5555"], ["233071935"]]);
    expect(names.users).toEqual({ 4447: "Asha Rao" });
  });
});

const CHECK = {
  intake_id: "i9",
  has_photo: true,
  source_url: "https://example.invalid/c.png",
  verdict: "reupload",
  primary_reason: "selfie_dominant",
  reasons: ["selfie_dominant", "building_incomplete"],
  visit_date: "2026-10-12",
  checked_at: "2026-10-13T08:00:00",
  dealer_id: "233188159",
  dealer_name: "Ramesh Builder",
  post_user: "4447",
  dh_id: 14128793,
  intake_note: "A face fills most of the frame.",
  challenged: true,
  challenger: "4447",
  challenge_reason: "The site is behind me",
  released: true,
  review_state: "awaiting",
};

describe("a turned-away row in the PDF", () => {
  it("draws the kept photograph and everything the screen says about the refusal", () => {
    const { container } = render(<IntakePdfEntry row={CHECK} names={NAMES} baseUrl="/api" index={2} />);
    const text = container.textContent;
    expect(container.querySelector(".pdf-entry")).toBeTruthy();
    // The kept thumbnail is behind sign-in, so it is the photo or its placeholder.
    expect(container.querySelectorAll('img, [role="img"]')).toHaveLength(1);
    expect(text).toContain("2. Turned away — Selfie dominant");
    expect(text).toContain("Building incomplete");
    expect(text).toContain("2026-10-12");
    expect(text).toContain("Ramesh Builder (233188159)");
    expect(text).toContain("Asha Rao (4447)");
    expect(text).toContain("14128793");
    expect(text).toContain("A face fills most of the frame.");
    expect(text).toContain("The site is behind me");
    expect(text).toContain("Awaiting approval");
  });

  it("says when no photo was kept", () => {
    const { container } = render(
      <IntakePdfEntry row={{ ...CHECK, has_photo: false, source_url: "" }} names={{}} baseUrl="/api" index={1} />,
    );
    expect(container.querySelectorAll('img, [role="img"]')).toHaveLength(0);
    expect(container.textContent).toContain("No photo kept");
  });

  it("looks up the employee", async () => {
    resolveNames.mockResolvedValue({ users: {}, dealers: {} });
    await intakePdfNames("/api")([CHECK], undefined);
    expect(resolveNames.mock.calls[0].slice(1, 3)).toEqual([["4447"], []]);
  });
});

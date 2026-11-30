// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { getIntakeChecks } from "../api.js";
import IntakeLogPage from "./IntakeLogPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getIntakeChecks: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

function mount() {
  getIntakeChecks.mockResolvedValue({
    checks: [],
    total: 0,
    verdict_mix: [{ verdict: "reupload", checks: 4 }],
    reason_mix: [{ reason: "not_a_site", checks: 4 }],
    state_mix: [{ state_id: 1, label: "Odisha", dealers: 2 }],
  });
  render(
    <MemoryRouter initialEntries={["/report/intake"]}>
      <IntakeLogPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
    </MemoryRouter>,
  );
}

describe("Turned away", () => {
  it("keeps pipeline status and state in the Filters menu", async () => {
    mount();
    await screen.findByRole("button", { name: "Filters" });
    expect(screen.queryByText("All pipeline statuses")).toBeNull();
    expect(screen.queryByText("All states")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    expect(screen.getByText("All pipeline statuses")).toBeTruthy();
    expect(screen.getByText("All states")).toBeTruthy();
  });

  it("puts the reason buttons inside the one card", async () => {
    mount();
    const pick = await screen.findByRole("button", { name: /Not a site · 4/i });
    expect(pick.closest("section")).toBe(screen.getByText("Every check").closest("section"));
  });

  it("offers no CSV or PDF of the list (CTO, 2026-11-30: data breach risk)", async () => {
    mount();
    await screen.findByRole("button", { name: "Filters" });
    expect(screen.queryByRole("button", { name: /csv|pdf|export|download/i })).toBeNull();
  });
});

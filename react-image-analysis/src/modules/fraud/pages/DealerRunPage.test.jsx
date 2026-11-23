// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { findDealersForHistory, findFieldUsers, getDealerRun } from "../api.js";
import DealerRunPage from "./DealerRunPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), findFieldUsers: vi.fn(), findDealersForHistory: vi.fn(), getDealerRun: vi.fn(),
}));

function mount(url, onNavigate = vi.fn()) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <DealerRunPage baseUrl="/api" live onNavigate={onNavigate} />
    </MemoryRouter>,
  );
  return onNavigate;
}

beforeEach(() => {
  findFieldUsers.mockResolvedValue({ users: [{ emp_id: 4666, code: "", label: "Ruhul Amin Sheikh" }] });
  findDealersForHistory.mockResolvedValue({ users: [{ emp_id: 0, code: "233154296", label: "HEERA LAL" }] });
  getDealerRun.mockResolvedValue({ kind: "user", dealer_id: "4666", visits: 0, rows: [], steps: {} });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("the Dealer run search", () => {
  it("finds an IHB by name, as the other screens do", async () => {
    const onNavigate = mount("/dealer-run");
    fireEvent.change(screen.getByPlaceholderText("IHB name or number"), { target: { value: "heera" } });
    fireEvent.click(await screen.findByRole("button", { name: /HEERA LAL/ }));
    expect(onNavigate).toHaveBeenCalledWith("dealer", { dealerId: "233154296", kind: "dealer" });
  });

  it("finds a field employee too, and runs their visits", async () => {
    const onNavigate = mount("/dealer-run");
    fireEvent.click(screen.getByRole("button", { name: "Field employee" }));
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: /Ruhul Amin Sheikh/ }));
    expect(onNavigate).toHaveBeenCalledWith("dealer", { dealerId: "4666", kind: "user" });
  });

  it("runs every visit between two dates", async () => {
    const onNavigate = mount("/dealer-run");
    fireEvent.click(screen.getByRole("button", { name: "Between dates" }));
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-10-31" } });
    fireEvent.click(screen.getByRole("button", { name: "Show visits" }));
    expect(onNavigate).toHaveBeenCalledWith("dealer", { dealerId: "2026-10-01..2026-10-31", kind: "dates" });
  });

  it("reads a date window's run from the URL", async () => {
    mount("/dealer-run/dates/2026-10-01..2026-10-31");
    await waitFor(() => expect(getDealerRun).toHaveBeenCalled());
    expect(getDealerRun.mock.calls.at(-1)).toEqual(["/api", "2026-10-01..2026-10-31", expect.anything(), "dates"]);
  });

  it("reads an employee's run from the URL", async () => {
    mount("/dealer-run/user/4666");
    await waitFor(() => expect(getDealerRun).toHaveBeenCalled());
    expect(getDealerRun.mock.calls.at(-1)).toEqual(["/api", "4666", expect.anything(), "user"]);
  });
});

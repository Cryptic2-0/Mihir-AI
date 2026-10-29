// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import { findFieldUsers, getFraudEmployees, getHistory, getHistoryBreakdown } from "../api.js";
import { historySubject, routeFor, screenFromLocation } from "../routes.js";
import HistoryPage from "./HistoryPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  findFieldUsers: vi.fn(), findDealersForHistory: vi.fn(), getHistory: vi.fn(), getHistoryBreakdown: vi.fn(),
  getFraudEmployees: vi.fn(),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: () => null, ProjectName: () => null, UserName: () => null,
}));

const NAME = "Ruhul Amin Sheikh";
const PERSON = { emp_id: 4666, name: NAME, label: NAME, code: "EMP4666" };
const visit = (dh_id) => ({ dh_id, visit_date: "2026-10-01", entry_timestamp: "2026-10-01 10:00:00" });

function Harness() {
  const location = useLocation();
  const navigate = useNavigate();
  const onNavigate = (screen, options = {}) =>
    navigate(routeFor(screen, options), { state: { subject: options.subject || null } });
  return (
    <>
      <output aria-label="Current URL">{location.pathname}{location.search}</output>
      <button onClick={() => navigate("/workflow/x")}>Go elsewhere</button>
      <button onClick={() => navigate("/history/dealer/99")}>Go to IHB 99</button>
      <button onClick={() => navigate(-1)}>Browser back</button>
      {screenFromLocation(location.pathname) === "history" && (
        <HistoryPage
          baseUrl="/api"
          live
          revision={0}
          onNavigate={onNavigate}
          subject={historySubject(location.pathname, location.state)}
        />
      )}
    </>
  );
}

function open(url = "/history") {
  return render(<MemoryRouter initialEntries={[url]}><Harness /></MemoryRouter>);
}

const url = () => screen.getByLabelText("Current URL").textContent;

beforeEach(() => {
  findFieldUsers.mockResolvedValue({ users: [PERSON] });
  getHistory.mockImplementation(async (_base, kind, id) => {
    if (String(id) === "999999") throw new Error("No such field employee");
    if (kind === "dealer") {
      return { kind: "dealer", dealer: { dealer_id: "99", code: "99", label: "An IHB" },
        visits: [visit(7)], total: 1, coverage: { known: true, visits: 1, flagged: 0 } };
    }
    return {
      kind: "user", user: PERSON, visits: [visit(1), visit(2)], total: 60,
      coverage: { known: true, visits: 60, flagged: 0 },
    };
  });
  getHistoryBreakdown.mockResolvedValue({ counterparts: [], months: [], counterpart_total: 0 });
  getFraudEmployees.mockResolvedValue({ employees: [
    { emp_id: "3453", name: "Ekramul Haque", frauds: 23, refusals_upheld: 0, items: [] },
  ], untied: 0, excluded_reviewers: [] });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("History keeps its place", () => {
  it("brings the employee back after leaving the page and pressing Back", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await waitFor(() => expect(url()).toBe("/history/user/4666"));
    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();

    fireEvent.click(screen.getByText("Go elsewhere"));
    fireEvent.click(screen.getByText("Browser back"));

    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();
    expect(screen.queryByText("Nobody chosen yet")).toBeNull();
  });

  it("opens a link to a person with no label in hand, and names them from the answer", async () => {
    open("/history/user/4666");
    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();
    expect(getHistory.mock.calls[0][2]).toBe(4666);
  });

  it("shows the error for a person who does not exist", async () => {
    open("/history/user/999999");
    expect(await screen.findByText(/No such field employee/)).toBeTruthy();
  });

  it("keeps the visit page and the open visit across Back", async () => {
    open("/history/user/4666?offset=50&visit=2");
    await waitFor(() => expect(getHistory).toHaveBeenCalled());
    expect(getHistory.mock.calls.at(-1)[3]).toMatchObject({ offset: 50 });
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("keeps the person when a visit is opened after choosing them", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await screen.findByRole("heading", { name: NAME });
    fireEvent.click(document.querySelector("[data-visit='1']") || screen.getAllByRole("button", { name: /2026-10-01/ })[0]);
    await waitFor(() => expect(url()).toMatch(/^\/history\/user\/4666\?visit=/));
    expect(screen.queryByText("Nobody chosen yet")).toBeNull();
  });

  it("keeps the open visit when Back returns from another person", async () => {
    open("/history/user/4666?visit=1");
    expect(await screen.findByRole("dialog")).toBeTruthy();
    fireEvent.click(screen.getByText("Go to IHB 99"));
    await screen.findByRole("heading", { name: "An IHB" });
    fireEvent.click(screen.getByText("Browser back"));
    await screen.findByRole("heading", { name: NAME });
    expect(url()).toBe("/history/user/4666?visit=1");
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("reads the history once when a visit is opened", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await screen.findByRole("heading", { name: NAME });
    await waitFor(() => expect(getHistoryBreakdown).toHaveBeenCalled());
    const before = getHistory.mock.calls.length;
    fireEvent.click(screen.getAllByRole("button", { name: /2026-10-01/ })[0]);
    await screen.findByRole("dialog");
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(getHistory.mock.calls.length).toBe(before);
  });

  it("never asks for employee 0 on an IHB link", async () => {
    open("/history/dealer/99");
    await screen.findByRole("heading", { name: "An IHB" });
    expect(getHistoryBreakdown.mock.calls.every((call) => call[1] === "dealer")).toBe(true);
    expect(getHistory.mock.calls.every((call) => call[1] === "dealer")).toBe(true);
  });

  it("shows the fraud employees while nobody is chosen", async () => {
    open("/history");
    expect(await screen.findByRole("heading", { name: "Fraud employees" })).toBeTruthy();
    expect(await screen.findByText("Ekramul Haque")).toBeTruthy();
  });

  it("does not show them with somebody open", async () => {
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    expect(screen.queryByRole("heading", { name: "Fraud employees" })).toBeNull();
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";

import EmployeesPage from "./EmployeesPage.jsx";
import { getFraudEmployees, getIntakeEmployees, getVerdictEmployees } from "../api.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../components/Subject.jsx", () => ({ UserName: ({ id }) => <span>user {id}</span> }));
vi.mock("../api.js", async (importOriginal) => ({
  ...(await importOriginal()),
  getVerdictEmployees: vi.fn(async () => ({
    total_employees: 1, total_rows: 3,
    employees: [{ emp_id: "2624", rows: 3, photos: 2, ihbs: 2 }],
  })),
  getIntakeEmployees: vi.fn(async () => ({
    total_employees: 1, total_rows: 5,
    employees: [{ emp_id: "4145", rows: 5, refused: 5, accepted: 0, objected: 1, ihbs: 4 }],
  })),
  getFraudEmployees: vi.fn(async () => ({
    untied: 0,
    employees: [{ emp_id: "3726", name: "Ekramul Haque", frauds: 2, refusals_upheld: 1, last_ruling_at: null }],
  })),
  getFraudEmployee: vi.fn(async () => ({})),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function Address() {
  const { search } = useLocation();
  return <output data-testid="search">{search}</output>;
}

function open(url = "/employees") {
  render(
    <MemoryRouter initialEntries={[url]}>
      <EmployeesPage baseUrl="/api" live revision={0} />
      <Address />
    </MemoryRouter>,
  );
}

describe("the Employees screen", () => {
  it("has three buttons and opens on detected fraud, over every flagged pair", async () => {
    open();
    for (const name of ["Detected fraud", "Turned away", "Confirmed fraud"]) {
      expect(screen.getByRole("button", { name })).toBeTruthy();
    }
    expect(await screen.findByText("user 2624")).toBeTruthy();
    expect(getVerdictEmployees.mock.calls[0][1]).toEqual({ flagged: true });
    // One section at a time: the others are not read until chosen.
    expect(getIntakeEmployees).not.toHaveBeenCalled();
    expect(getFraudEmployees).not.toHaveBeenCalled();
  });

  it("switches to turned away and to confirmed fraud, and keeps the choice in the address", async () => {
    open();
    fireEvent.click(screen.getByRole("button", { name: "Turned away" }));
    expect(await screen.findByText("user 4145")).toBeTruthy();
    expect(getIntakeEmployees.mock.calls[0][1]).toEqual({ verdict: "reupload" });
    expect(screen.getByTestId("search").textContent).toBe("?show=turned_away");

    fireEvent.click(screen.getByRole("button", { name: "Confirmed fraud" }));
    expect(await screen.findByText("Ekramul Haque")).toBeTruthy();
    expect(screen.queryByText("user 4145")).toBeNull();
    expect(screen.getByTestId("search").textContent).toBe("?show=confirmed");
  });

  it("opens on the section a link names, and on detected fraud for one it does not know", async () => {
    open("/employees?show=confirmed");
    expect(await screen.findByText("Ekramul Haque")).toBeTruthy();
    cleanup();
    open("/employees?show=nonsense");
    expect(await screen.findByText("user 2624")).toBeTruthy();
  });
});

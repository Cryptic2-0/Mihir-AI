// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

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

afterEach(cleanup);

describe("the Employees screen", () => {
  it("shows detected fraud, turned away and confirmed fraud, each per employee", async () => {
    render(<EmployeesPage baseUrl="/api" live revision={0} />);
    for (const name of ["Detected fraud", "Turned away", "Confirmed fraud"]) {
      expect(screen.getByRole("heading", { name })).toBeTruthy();
    }
    expect(await screen.findByText("user 2624")).toBeTruthy();
    expect(await screen.findByText("user 4145")).toBeTruthy();
    expect(await screen.findByText("Ekramul Haque")).toBeTruthy();
    // Over everything: the flagged pairs and the refusals, no screen's filters.
    await waitFor(() => expect(getVerdictEmployees).toHaveBeenCalled());
    expect(getVerdictEmployees.mock.calls[0][1]).toEqual({ flagged: true });
    expect(getIntakeEmployees.mock.calls[0][1]).toEqual({ verdict: "reupload" });
    expect(getFraudEmployees).toHaveBeenCalled();
  });
});

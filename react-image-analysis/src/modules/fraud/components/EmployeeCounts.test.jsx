// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import EmployeeCounts, { employeesCsv } from "./EmployeeCounts.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("./Subject.jsx", () => ({ UserName: ({ id }) => <span>user {id}</span> }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const BODY = {
  total_employees: 2,
  total_rows: 4,
  employees: [
    { emp_id: "4447", rows: 3, refused: 2, accepted: 1, objected: 0, ihbs: 2,
      first_visit: "2026-10-01", last_visit: "2026-10-03", last_checked: "2026-11-19 12:00:00" },
    { emp_id: "2950", rows: 1, refused: 1, accepted: 0, objected: 1, ihbs: 1,
      first_visit: "2026-10-06", last_visit: "2026-10-06", last_checked: "2026-11-19 14:00:00" },
  ],
};

describe("the Employees view", () => {
  it("says how many employees and how many times each, with the screen's filters", async () => {
    const fetch = vi.fn(async () => BODY);
    render(<EmployeeCounts baseUrl="/api" fetch={fetch} params={{ verdict: "reupload" }} kind="intake" />);
    await waitFor(() => expect(screen.getByRole("status").textContent).toMatch(/2 employees · 4 checks/));
    expect(fetch.mock.calls[0][1]).toEqual({ verdict: "reupload" });
    expect(screen.getByText("user 4447")).toBeTruthy();
    expect(screen.getByText("Refused")).toBeTruthy();
  });

  it("narrows by a date window on the visit or the check", async () => {
    const fetch = vi.fn(async () => BODY);
    render(<EmployeeCounts baseUrl="/api" fetch={fetch} params={{}} />);
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Checked date" }));
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-10-01" } });
    await waitFor(() => expect(fetch.mock.calls.at(-1)[1])
      .toEqual({ date_from: "2026-10-01", date_to: undefined, date_on: "checked" }));
  });

  it("writes the summary as CSV, one line per employee", () => {
    const [header, first] = employeesCsv("intake", BODY.employees).slice(1).trimEnd().split("\r\n");
    expect(header).toBe("emp_id,rows,refused,accepted,objected,ihbs,first_visit,last_visit,last_checked");
    expect(first).toBe("4447,3,2,1,0,2,2026-10-01,2026-10-03,2026-11-19 12:00:00");
    expect(employeesCsv("verdict", []).slice(1).trimEnd())
      .toBe("emp_id,rows,photos,ihbs,first_visit,last_visit,last_checked");
  });
});

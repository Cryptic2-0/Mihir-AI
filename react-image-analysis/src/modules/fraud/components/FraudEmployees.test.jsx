// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { getFraudEmployee, getFraudEmployees } from "../api.js";
import { DETAIL_GROUPS } from "../lib/reportDetails.js";
import FraudEmployees from "./FraudEmployees.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getFraudEmployees: vi.fn(), getFraudEmployee: vi.fn(),
}));

const FRAUDSTER = {
  emp_id: "3453", name: "Ekramul Haque", frauds: 1, refusals_upheld: 1, last_ruling_at: "2026-10-29 14:23:28",
  items: [
    { kind: "fraud", visit_date: "2026-04-24", dh_id: 1, ihb_id: "233120949", ihb_name: "ADEEB ANJUM",
      photo_url: "https://x/a.png", matched_url: "https://x/b.png", matched_ihb_name: "TAUSIK PAK ISMAIL",
      finding: "Same photograph", detail: "Candidate 6 is this same photograph.", note: "Fraud",
      reviewer: "soumya", decided_at: "2026-10-29 14:23:28" },
    { kind: "refusal", visit_date: "2026-05-01", dh_id: 2, ihb_name: "ADEEB ANJUM",
      why_refused: "The building is not in the frame", note: "Only the gate", reviewer: "soumya",
      decided_at: "2026-10-28 10:00:00" },
  ],
};
const REUPLOADER = {
  emp_id: "4112", name: "Pritam Dev", frauds: 0, refusals_upheld: 2, last_ruling_at: "2026-10-27 09:00:00",
  items: [],
};

const HEADLINE = "A photo of the same place was filed for two different IHBs";
const REASON = "It lines up with a photo of the same view filed on another account.";

const KEYS = DETAIL_GROUPS.flatMap((group) => group.rows.map((row) => row.key));
const coverage = (over = {}) => ({
  ...Object.fromEntries(KEYS.map((key) => [key, { have: 1, of: 1 }])), ...over,
});

const CASE = {
  dh_id: 1, comparison_id: "c1", headline: HEADLINE,
  filed: { url: "https://x/a.png", turn: 90, date: "2026-04-24", ihb_id: "233120949", ihb_name: "ADEEB ANJUM",
           area: "Kalyani", pin_no: "741235", visit_time: "11:42" },
  matched: { url: "https://x/b.png", turn: null, date: "2026-04-03", ihb_id: "233120950",
             ihb_name: "TAUSIK PAK ISMAIL", area: null, pin_no: null, employee_id: "3453",
             employee_name: "Ekramul Haque" },
  same_employee: true, same_ihb: false, similarity_pct: 97, days_apart: 12, distance_m: 14000,
  file_check: "new_photograph", reason: REASON, differs: "Lighting condition", shows: "A slab being shuttered.",
  steel: { projects: 1, required_kg: 40000 },
  crm_review: { status: 2, words: "Rejected in the CRM", by: "Rahul Das", on: "2026-04-26", remark: "Not a site photo" },
  remarks: "Discussion: follow up",
  ruling: { reviewer: "soumya", decided_at: "2026-10-29 14:23:28", note: "Fraud", note_is_default: true },
  objection: null,
};
const DETAIL = {
  emp_id: "3453", name: "Ekramul Haque",
  employee: { code: "EKR-3453", active: true, state: "West Bengal", manager: "R. Sen", joined: "2021-06-01" },
  activity: { photos_checked: 92, photos_flagged: 71, visits_filed: 233 },
  summary: { frauds: 1, different_ihb: 1, same_ihb: 0, first_filed: "2026-04-24", last_filed: "2026-04-24",
             first_ruled: "2026-10-29", last_ruled: "2026-10-29" },
  frauds: [CASE],
  refusals: FRAUDSTER.items.filter((one) => one.kind === "refusal"),
  coverage: coverage(),
  sources: { crm: "ok" },
};

async function openReport(name = "Ekramul Haque") {
  fireEvent.click(await screen.findByText(name));
  return screen.getByRole("dialog");
}

beforeEach(() => {
  window.localStorage.clear();
  getFraudEmployees.mockResolvedValue({ employees: [FRAUDSTER, REUPLOADER], untied: 0, excluded_reviewers: [] });
  getFraudEmployee.mockResolvedValue(DETAIL);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Fraud employees", () => {
  it("lists each employee with their confirmed frauds and refusals upheld", async () => {
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const row = (await screen.findByText("Ekramul Haque")).closest("tr");
    expect(within(row).getAllByRole("cell").slice(1, 3).map((cell) => cell.textContent)).toEqual(["1", "1"]);
    expect(screen.getByText("Pritam Dev")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Hide refusal-only" }));
    expect(screen.queryByText("Pritam Dev")).toBeNull();
    expect(screen.getByText("Ekramul Haque")).toBeTruthy();
  });

  it("opens an employee's report with each fraud as a case, and prints it as a PDF", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();

    expect(await within(report).findByText(HEADLINE)).toBeTruthy();
    expect(within(report).getByText("Confirmed frauds (1)")).toBeTruthy();
    expect(within(report).getByText(REASON)).toBeTruthy();
    expect(within(report).getByText("Rejected in the CRM")).toBeTruthy();
    expect(within(report).getByText("97%")).toBeTruthy();
    expect(within(report).getByText("Refusals upheld (1)")).toBeTruthy();
    expect(within(report).getByText("The building is not in the frame")).toBeTruthy();
    expect(getFraudEmployee).toHaveBeenCalledWith("/api", "3453", expect.anything());

    fireEvent.click(within(report).getByRole("button", { name: "Download PDF" }));
    expect(print).toHaveBeenCalled();
  });

  it("keeps Download PDF off until the report has loaded, since the print copy is built from it", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    let release;
    getFraudEmployee.mockReturnValueOnce(new Promise((resolve) => { release = resolve; }));
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    const download = () => within(report).getByRole("button", { name: "Download PDF" });

    expect(within(report).getByText("Loading the report…")).toBeTruthy();
    expect(download().disabled).toBe(true);
    fireEvent.click(download());
    expect(print).not.toHaveBeenCalled();

    release(DETAIL);
    await within(report).findByText(HEADLINE);
    await waitFor(() => expect(download().disabled).toBe(false));
    fireEvent.click(download());
    expect(print).toHaveBeenCalledTimes(1);
  });

  it("says what the different-IHB count means without assuming which photo came first", async () => {
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    await within(report).findByText(HEADLINE);

    expect(within(report).getByText("Matched a photo filed for a different IHB")).toBeTruthy();
    expect(within(report).queryByText(/first came from/)).toBeNull();
  });

  it("sets out who the employee is as labelled fields, not one run-on line", async () => {
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    await within(report).findByText(HEADLINE);

    const field = (label) => within(report).getByText(label).closest("[data-field]").querySelector("dd").textContent;
    expect(field("Employee ID")).toBe("3453");
    expect(field("Employee code")).toBe("EKR-3453");
    expect(field("Status")).toBe("Active");
    expect(report.querySelector("[data-report-header]").textContent).not.toContain("·");
  });

  it("shows a date range in its tile without breaking a date across lines", async () => {
    getFraudEmployee.mockResolvedValue({ ...DETAIL, summary: { ...DETAIL.summary,
      first_filed: "2026-04-15", last_filed: "2026-09-24", first_ruled: "2025-12-30", last_ruled: "2026-01-02" } });
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    await within(report).findByText(HEADLINE);

    const tile = (label) => within(report).getByText(label).closest("[data-stat]").querySelector("[data-stat-value]");
    const filed = tile("Visits filed");
    expect(filed.textContent).toBe("15 Apr – 24 Sep 2026");
    const ruled = tile("Ruled by head office");
    expect(ruled.textContent).toBe("30 Dec 2025 – 2 Jan 2026");
    for (const tile of [filed, ruled]) {
      const dates = tile.querySelectorAll(".whitespace-nowrap");
      expect(dates).toHaveLength(2);
    }
  });

  it("lets the Details popup change what each case shows, and remembers it", async () => {
    const view = render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    await within(report).findByText(HEADLINE);
    expect(within(report).queryByText(/Lighting condition/)).toBeNull();      // off by default

    fireEvent.click(within(report).getByRole("button", { name: /Details/ }));
    fireEvent.click(screen.getByLabelText(/What differs between the photos/));
    expect(within(report).getByText(/Lighting condition/)).toBeTruthy();

    fireEvent.click(screen.getByLabelText(/How closely the photos match/));
    expect(within(report).queryByText("97%")).toBeNull();

    view.unmount();
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const again = await openReport();
    await within(again).findByText(HEADLINE);
    expect(within(again).getByText(/Lighting condition/)).toBeTruthy();       // remembered
    expect(within(again).queryByText("97%")).toBeNull();
  });

  it("will not offer what is not on file, or the CRM when it could not be read", async () => {
    getFraudEmployee.mockResolvedValue({
      ...DETAIL, coverage: coverage({ differs: { have: 0, of: 1 } }), sources: { crm: "unavailable" },
      frauds: [{ ...CASE, crm_review: null, differs: null }],
    });
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport();
    await within(report).findByText(HEADLINE);

    expect(within(report).queryByText("Rejected in the CRM")).toBeNull();
    expect(within(report).getByText(REASON)).toBeTruthy();                    // what Postgres holds is still there
    fireEvent.click(within(report).getByRole("button", { name: /Details/ }));
    expect(screen.getByLabelText(/What differs between the photos/).disabled).toBe(true);
    expect(screen.getByLabelText(/CRM's own photo review/).disabled).toBe(true);
    expect(screen.getByLabelText(/How closely the photos match/).disabled).toBe(false);
  });

  it("says so when an employee has only refusals, and when the report cannot be loaded", async () => {
    getFraudEmployee.mockResolvedValueOnce({
      ...DETAIL, emp_id: "4112", name: "Pritam Dev", frauds: [], summary: { ...DETAIL.summary, frauds: 0 },
      coverage: coverage(Object.fromEntries(KEYS.map((key) => [key, { have: 0, of: 0 }]))),
    });
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const report = await openReport("Pritam Dev");
    expect(await within(report).findByText("Confirmed frauds (0)")).toBeTruthy();
    expect(within(report).getByText("None.")).toBeTruthy();
    cleanup();

    getFraudEmployee.mockRejectedValueOnce(new Error("The report could not be read"));
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    const failed = await openReport();
    expect(await within(failed).findByText("The report could not be read")).toBeTruthy();
    expect(within(failed).getByRole("button", { name: "Download PDF" }).disabled).toBe(true);   // nothing to print
  });

  it("exports the list as shown to a CSV", async () => {
    let saved = null;
    URL.createObjectURL = vi.fn((blob) => { saved = blob; return "blob:fraud"; });
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    await screen.findByText("Ekramul Haque");

    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(saved).not.toBeNull());
    const text = await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.readAsText(saved);
    });
    expect(text).toContain("3453,Ekramul Haque,1,1,confirmed fraud");
    expect(text).toContain("refusal upheld");
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { getFraudEmployees } from "../api.js";
import FraudEmployees from "./FraudEmployees.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({ ...await importOriginal(), getFraudEmployees: vi.fn() }));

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

beforeEach(() => {
  getFraudEmployees.mockResolvedValue({ employees: [FRAUDSTER, REUPLOADER], untied: 0, excluded_reviewers: [] });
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

  it("opens an employee's report, and prints it as a PDF", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    render(<FraudEmployees baseUrl="/api" live revision={0} />);
    fireEvent.click(await screen.findByText("Ekramul Haque"));

    const report = screen.getByRole("dialog");
    expect(within(report).getByText("Confirmed frauds (1)")).toBeTruthy();
    expect(within(report).getByText("Refusals upheld (1)")).toBeTruthy();
    expect(within(report).getByText("Candidate 6 is this same photograph.")).toBeTruthy();
    expect(within(report).getByText("The building is not in the frame")).toBeTruthy();

    fireEvent.click(within(report).getByRole("button", { name: "Download PDF" }));
    expect(print).toHaveBeenCalled();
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

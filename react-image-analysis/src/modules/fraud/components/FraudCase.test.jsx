// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import { defaultTicks } from "../lib/reportDetails.js";
import FraudCase from "./FraudCase.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

const CASE = {
  dh_id: 1, comparison_id: "c1", fraud_kind: "reused_photograph",
  headline: "A photo of the same place was filed for two different IHBs",
  filed: { url: "https://x/a.png", turn: 90, date: "2026-04-24", ihb_id: "233120949", ihb_name: "ADEEB ANJUM",
           area: "Kalyani", pin_no: "741235", visit_time: "11:42" },
  matched: { url: "https://x/b.png", turn: null, date: "2026-04-03", ihb_id: "233120950",
             ihb_name: "TAUSIK PAK ISMAIL", area: null, pin_no: null, employee_id: "3453",
             employee_name: "Ekramul Haque" },
  same_employee: true, same_ihb: false, similarity_pct: 97, days_apart: 12, distance_m: 14000,
  file_check: "new_photograph", reason: "It lines up with a photo of the same view.", differs: null, shows: null,
  steel: null,
  crm_review: { status: 2, words: "Rejected in the CRM", by: "Rahul Das", on: "2026-04-26", remark: "Not a site photo" },
  remarks: null,
  ruling: { reviewer: "soumya", decided_at: "2026-10-29 14:23:28", note: "Fraud", note_is_default: true },
  objection: null,
};

const NO_PAIR = {
  url: null, turn: null, date: null, ihb_id: null, ihb_name: null, area: null, pin_no: null,
  employee_id: null, employee_name: null,
};

const mount = (item) => render(<FraudCase item={item} ticks={defaultTicks()} />);

afterEach(cleanup);

describe("FraudCase", () => {
  it("draws a plain note, not a person silhouette, when the matched photo is no longer on file", () => {
    mount({ ...CASE, matched: NO_PAIR, same_ihb: null, similarity_pct: null, file_check: null });

    expect(screen.getByText("The matched photo is no longer on file")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "matched photograph" })).toBeNull();   // the silhouette
    expect(screen.queryByText(/undated/)).toBeNull();                                // "Filed undated"
    expect(screen.queryByText("—")).toBeNull();                                      // "IHB —"
    // The filed side is untouched.
    expect(screen.getByText("Filed 2026-04-24")).toBeTruthy();
    expect(screen.getByText("ADEEB ANJUM")).toBeTruthy();
  });

  it("draws the matched photograph and its caption when it is on file", () => {
    mount(CASE);

    expect(screen.queryByText("The matched photo is no longer on file")).toBeNull();
    expect(screen.getByText(/Filed 2026-04-03/)).toBeTruthy();
    expect(screen.getByText("TAUSIK PAK ISMAIL")).toBeTruthy();
  });

  it("prints the CRM review's date as a day, like the other dates on the card", () => {
    mount({ ...CASE, crm_review: { ...CASE.crm_review, on: "2026-04-26 10:11:12" } });

    const review = screen.getByText("Rejected in the CRM").closest("div");
    expect(review.textContent).toContain("Rahul Das, 2026-04-26");
    expect(review.textContent).not.toContain("10:11");
  });

  it("leaves the date out of the CRM review when there is none", () => {
    mount({ ...CASE, crm_review: { ...CASE.crm_review, on: null } });

    const review = screen.getByText("Rejected in the CRM").closest("div");
    expect(review.textContent).toContain("Rahul Das");
    expect(review.textContent).not.toMatch(/Rahul Das, /);
  });
});

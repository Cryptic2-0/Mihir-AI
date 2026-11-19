// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { getVerdicts } from "../api.js";
import VerdictExport from "./VerdictExport.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({ ...await importOriginal(), getVerdicts: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

function open(params = { needs_person: true, flag: "same_photo" }) {
  global.URL.createObjectURL = vi.fn(() => "blob:x");
  global.URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(<VerdictExport baseUrl="/api" params={params} />);
  fireEvent.click(screen.getByRole("button", { name: /Export CSV/ }));
}

describe("Export CSV on the Verdict screen", () => {
  it("asks for every page with the screen's filters and the chosen dates, then saves", async () => {
    getVerdicts
      .mockResolvedValueOnce({ verdicts: [{ comparison_id: "a" }, { comparison_id: "b" }], total: 2 });
    open();
    fireEvent.click(screen.getByRole("button", { name: "Checked date" }));
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-10-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-10-31" } });
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText("Saved 2 rows.")).toBeTruthy());
    expect(getVerdicts.mock.calls[0][1]).toMatchObject({
      needs_person: true, flag: "same_photo", offset: 0, limit: 200,
      date_from: "2026-10-01", date_to: "2026-10-31", date_on: "checked",
    });
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
  });

  it("sends no window when no date is set, and says so when nothing matches", async () => {
    getVerdicts.mockResolvedValueOnce({ verdicts: [], total: 0 });
    open({ pipeline_state: "in_review" });
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText(/No rows match/)).toBeTruthy());
    const sent = getVerdicts.mock.calls[0][1];
    expect(sent.pipeline_state).toBe("in_review");
    expect(sent.date_from).toBeUndefined();
    expect(sent.date_on).toBeUndefined();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
});

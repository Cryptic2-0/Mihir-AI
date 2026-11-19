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
  it("asks for every page with the screen's filters, then saves", async () => {
    getVerdicts
      .mockResolvedValueOnce({ verdicts: [{ comparison_id: "a" }, { comparison_id: "b" }], total: 2 });
    open();
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText("Saved 2 rows.")).toBeTruthy());
    expect(getVerdicts.mock.calls[0][1]).toEqual({
      needs_person: true, flag: "same_photo", offset: 0, limit: 200,
    });
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
  });

  it("says so when nothing matches, and saves nothing", async () => {
    getVerdicts.mockResolvedValueOnce({ verdicts: [], total: 0 });
    open({ pipeline_state: "in_review" });
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText(/No rows match/)).toBeTruthy());
    expect(getVerdicts.mock.calls[0][1].pipeline_state).toBe("in_review");
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
});

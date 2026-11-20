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

  it("names the employees through the given lookup before saving", async () => {
    getVerdicts.mockResolvedValueOnce({
      verdicts: [{ comparison_id: "a", left_post_user: "4447", right_post_user: "5555" }], total: 1,
    });
    const names = vi.fn(async (rows) => rows.map((r) => ({ ...r, left_post_user_name: "Asha Rao" })));
    let saved = "";
    global.URL.createObjectURL = vi.fn(() => "blob:x");
    global.URL.revokeObjectURL = vi.fn();
    const RealBlob = global.Blob;
    global.Blob = class extends RealBlob {
      constructor(parts, options) { super(parts, options); saved = parts.join(""); }
    };
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    render(<VerdictExport baseUrl="/api" params={{}} names={names} />);
    fireEvent.click(screen.getByRole("button", { name: /Export CSV/ }));
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText("Saved 1 row.")).toBeTruthy());
    global.Blob = RealBlob;
    expect(names).toHaveBeenCalledTimes(1);
    expect(saved).toContain("4447,Asha Rao");
  });

  it("still saves, without names, when the lookup fails", async () => {
    getVerdicts.mockResolvedValueOnce({ verdicts: [{ comparison_id: "a", left_post_user: "1" }], total: 1 });
    global.URL.createObjectURL = vi.fn(() => "blob:x");
    global.URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const names = vi.fn(async () => { throw new Error("directory down"); });
    render(<VerdictExport baseUrl="/api" params={{}} names={names} />);
    fireEvent.click(screen.getByRole("button", { name: /Export CSV/ }));
    fireEvent.click(screen.getByRole("button", { name: /Download CSV/ }));

    await waitFor(() => expect(screen.getByText(/Saved 1 row\. Employee names could not be read/)).toBeTruthy());
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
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

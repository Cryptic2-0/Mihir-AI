// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import ListPdf from "./ListPdf.jsx";
import { getPipeline, getPipelineEmployees } from "../api.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  getPipeline: vi.fn(async () => ({ counts: { total: 7800, held: 3011, in_review: 694, closed: 105 } })),
  getPipelineEmployees: vi.fn(async (base, users) => ({
    employees: Object.fromEntries(users.map((id) => [id, { total: Number(id) * 10, closed: 1 }])),
  })),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Entry({ row, names, index }) {
  return <p data-entry>{index}. {row.id} {names.users[row.user] || ""}</p>;
}

function setup({ pages, names = null, print = vi.fn(), employees = null }) {
  const fetchPage = vi.fn(async (base, params) => pages[params.offset] || { rows: [], total: 0 });
  render(
    <ListPdf
      baseUrl="/api"
      params={{ flag: "same_photo" }}
      fetchPage={fetchPage}
      rowsKey="rows"
      title="Verdict — Needs a look"
      subtitle="Reason: Same photograph"
      tag="verdicts-flagged"
      names={names}
      Entry={Entry}
      print={print}
      {...(employees || {})}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /Download PDF/ }));
  return { fetchPage, print };
}

describe("Download PDF on a list screen", () => {
  it("prints every page of the list as one document, then takes the copy away", async () => {
    let printed = null;
    const print = vi.fn(() => {
      printed = {
        entries: [...document.querySelectorAll(".list-pdf-print [data-entry]")].map((one) => one.textContent),
        title: document.title,
        heading: document.querySelector(".list-pdf-print h2")?.textContent,
      };
    });
    document.title = "Console";
    const { fetchPage } = setup({
      pages: {
        0: { rows: Array.from({ length: 200 }, (_, at) => ({ id: `r${at}` })), total: 201 },
        200: { rows: [{ id: "r200" }], total: 201 },
      },
      print,
    });

    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(fetchPage.mock.calls.map(([, p]) => [p.offset, p.limit, p.flag])).toEqual([
      [0, 200, "same_photo"], [200, 200, "same_photo"],
    ]);
    expect(printed.entries).toHaveLength(201);
    expect(printed.entries[0]).toBe("1. r0 ");
    expect(printed.heading).toBe("Verdict — Needs a look");
    expect(printed.title).toMatch(/^verdicts-flagged-\d{4}-\d{2}-\d{2}$/);
    await waitFor(() => expect(screen.getByText(/201 entries/)).toBeTruthy());
    expect(document.querySelector(".list-pdf-print")).toBeNull();
    expect(document.title).toBe("Console");
  });

  it("writes the entries with the names it looked up", async () => {
    let printed = [];
    const print = vi.fn(() => {
      printed = [...document.querySelectorAll(".list-pdf-print [data-entry]")].map((one) => one.textContent);
    });
    const names = vi.fn(async () => ({ users: { 7: "Asha Rao" }, dealers: {} }));
    setup({ pages: { 0: { rows: [{ id: "a", user: "7" }], total: 1 } }, names, print });

    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(names).toHaveBeenCalledTimes(1);
    expect(printed).toEqual(["1. a Asha Rao"]);
  });

  it("still prints, without names, when the lookup fails, and says so", async () => {
    const names = vi.fn(async () => { throw new Error("directory down"); });
    const { print } = setup({ pages: { 0: { rows: [{ id: "a", user: "7" }], total: 1 } }, names });

    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByText(/names could not be read/)).toBeTruthy());
  });

  it("prints nothing when no row matches", async () => {
    const { print } = setup({ pages: { 0: { rows: [], total: 0 } } });

    await waitFor(() => expect(screen.getByText(/No rows match/)).toBeTruthy());
    expect(print).not.toHaveBeenCalled();
  });

  it("opens on the whole pipeline's figures, never money", async () => {
    let overview = "";
    const print = vi.fn(() => { overview = document.querySelector(".list-pdf-print [data-overview]")?.textContent || ""; });
    setup({ pages: { 0: { rows: [{ id: "a" }], total: 1 } }, print });

    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(overview).toContain("Photos processed");
    expect(overview).toContain("7,800");
    expect(overview).toContain("Confirmed fraud");
    expect(overview).toContain("105");
    expect(overview).not.toMatch(/₹|Rs|spent|cost/i);
  });

  it("groups the entries by field employee, biggest first, each under its own figures", async () => {
    let groups = [];
    const print = vi.fn(() => {
      groups = [...document.querySelectorAll(".list-pdf-print [data-employee]")].map((one) => ({
        head: one.querySelector("h3").textContent,
        text: one.textContent,
        entries: [...one.querySelectorAll("[data-entry]")].map((e) => e.textContent),
      }));
    });
    const fetchEmployees = vi.fn(async () => ({
      employees: [
        { emp_id: "8", rows: 2, ihbs: 2, first_visit: "2026-10-01", last_visit: "2026-10-14" },
        { emp_id: "7", rows: 1, ihbs: 1, first_visit: "2026-10-03", last_visit: "2026-10-03" },
      ],
    }));
    setup({
      pages: { 0: { rows: [{ id: "a", user: "7" }, { id: "b", user: "8" }, { id: "c", user: "8" }], total: 3 } },
      names: async () => ({ users: { 7: "Asha Rao", 8: "Ravi Das" }, dealers: {} }),
      print,
      employees: { employeeOf: (row) => row.user, fetchEmployees },
    });

    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(fetchEmployees.mock.calls[0][1]).toEqual({ flag: "same_photo" });
    expect(getPipelineEmployees.mock.calls[0][1]).toEqual(["8", "7"]);
    expect(groups.map((g) => g.head)).toEqual(["Ravi Das (8)", "Asha Rao (7)"]);
    expect(groups[0].entries).toEqual(["1. b Ravi Das", "2. c Ravi Das"]);
    expect(groups[0].text).toContain("On this list");
    expect(groups[0].text).toContain("Photos processed");
    expect(groups[0].text).toContain("80");
    expect(groups[0].text).toContain("Confirmed fraud");
  });
});


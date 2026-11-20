// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import ListPdf from "./ListPdf.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Entry({ row, names, index }) {
  return <p data-entry>{index}. {row.id} {names.users[row.user] || ""}</p>;
}

function setup({ pages, names = null, print = vi.fn() }) {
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
});

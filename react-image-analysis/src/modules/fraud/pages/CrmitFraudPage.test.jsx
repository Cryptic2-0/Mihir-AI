// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";

import { getLookalike, getLookalikes } from "../api.js";
import CrmitFraudPage, { percent, relation } from "./CrmitFraudPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getLookalikes: vi.fn(), getLookalike: vi.fn(),
}));
vi.mock("../components/EvidenceImage.jsx", () => ({
  default: ({ src }) => <img alt="" data-src={src} />,
}));

const found = (stage, detail = "") => ({ stage, detail, fraud: null, verdict: null, state: null });
const side = (image_id, dealer, user, extra = {}) => ({
  image_id, dh_id: 1, dealer_id: dealer, post_user: user, visit_date: "2026-10-01",
  url: `https://x/${image_id}.png`, dealer_name: `IHB ${dealer} name`, user_name: `Person ${user}`,
  findings: found("examined", "Compared against the corpus; nothing was flagged."), ...extra,
});
const PAIR = {
  similarity: 0.9612, a: side("img-a", "233", "4666"),
  b: side("img-b", "234", "4666", { findings: found("not_examined") }),
  same_ihb: false, same_employee: true,
};
const dup = (image_id, dealer, similarity) => ({ ...side(image_id, dealer, "4666"), similarity });
const PICTURE = {
  image: side("img-a", "233", "4666"), count: 7, closest: 0.9812, ihbs: 3, employees: 1,
  duplicates: [dup("img-b", "234", 0.9812), dup("img-c", "235", 0.97), dup("img-d", "233", 0.96),
    dup("img-e", "233", 0.96), dup("img-f", "233", 0.955), dup("img-g", "233", 0.951)],
};
const SECOND = { image: side("img-x", "300", "9"), count: 1, closest: 0.96, ihbs: 1, employees: 1,
  duplicates: [dup("img-y", "300", 0.96)] };
const PAGE = {
  pictures: [PICTURE, SECOND], total: 2,
  counts: { pictures: 120, photos: 300, different_ihbs: 7, same_ihb: 113, same_employee: 90, different_employees: 30 },
  run: { min_similarity: 0.95, photos: 123035, pairs: 120, finished_at: "2026-11-06 18:00:00" },
};

function Where() {
  const location = useLocation();
  return <output aria-label="URL">{location.search}</output>;
}

function open(url = "/crmit-fraud") {
  const onNavigate = vi.fn();
  render(
    <MemoryRouter initialEntries={[url]}>
      <Where />
      <CrmitFraudPage baseUrl="/api" live revision={0} onNavigate={onNavigate} />
    </MemoryRouter>,
  );
  return onNavigate;
}

const url = () => screen.getByLabelText("URL").textContent;

beforeEach(() => {
  getLookalikes.mockResolvedValue(PAGE);
  getLookalike.mockResolvedValue({
    image: { image_id: "img-a", url: "https://x/img-a.png", findings: found("flagged", "The comparison came back fraud.") },
    filings: [side("img-a", "233", "4666"), { ...side("img-a", "235", "4666"), dh_id: 2 }],
    lookalikes: [{ ...PAIR.b, similarity: 0.9612, same_ihb: false, same_employee: true }],
    min_similarity: 0.9,
  });
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("CRMIT Fraud panel", () => {
  it("lists one row per picture, most duplicates first, with its duplicates as thumbnails", async () => {
    open();
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row").slice(1);

    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("7")).toBeTruthy();                    // duplicates found
    expect(within(rows[0]).getByText("IHB 233 name")).toBeTruthy();
    expect(within(rows[0]).getByText("Looked at")).toBeTruthy();
    expect(within(rows[0]).getByText("3 IHBs")).toBeTruthy();
    expect(within(rows[0]).getByText("98%")).toBeTruthy();                  // the closest
    // Five duplicates drawn, the other two counted.
    expect(rows[0].querySelectorAll("img")).toHaveLength(1 + 5);
    expect(within(rows[0]).getByText("+2")).toBeTruthy();
    expect(within(rows[1]).getByText("1 IHB")).toBeTruthy();
    expect(screen.getByText(/Searched 123,035 photographs at 95%/)).toBeTruthy();
    expect(getLookalikes).toHaveBeenCalledWith("/api",
      expect.objectContaining({ min_similarity: "0.95", offset: 0 }), expect.anything());
  });

  it("filters by IHB and by employee together, and keeps both in the address", async () => {
    open();
    await screen.findByRole("table");

    // Both live in the one Filters menu now.
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(within(screen.getByRole("group", { name: "IHB" })).getByRole("button", { name: "Different" }));
    await waitFor(() => expect(url()).toContain("ihbs=different"));
    fireEvent.click(within(screen.getByRole("group", { name: "Employee" })).getByRole("button", { name: "Same" }));
    await waitFor(() => expect(url()).toContain("employees=same"));

    expect(url()).toContain("ihbs=different");
    expect(getLookalikes).toHaveBeenLastCalledWith("/api",
      expect.objectContaining({ ihbs: "different", employees: "same" }), expect.anything());
  });

  it("narrows from a Summary line, and the line says which filter is on", async () => {
    open();
    await screen.findByRole("table");
    // The counts were a row of tiles; they are the Summary menu, as on every report.
    expect(screen.queryByRole("button", { name: /Same employee.*90/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Summary" }));

    const tile = screen.getByRole("button", { name: /Same employee.*90/ });
    fireEvent.click(tile);

    await waitFor(() => expect(url()).toContain("employees=same"));
    expect(screen.getByRole("button", { name: /Same employee.*90/ }).getAttribute("aria-pressed")).toBe("true");
    expect(getLookalikes).toHaveBeenLastCalledWith("/api",
      expect.objectContaining({ ihbs: "", employees: "same" }), expect.anything());
  });

  it("ignores a filter value it does not know", async () => {
    open("/crmit-fraud?ihbs=nonsense");
    await screen.findByRole("table");
    expect(getLookalikes).toHaveBeenCalledWith("/api", expect.objectContaining({ ihbs: "" }), expect.anything());
  });

  it("opens a photograph with every visit that filed it and every look-alike's findings", async () => {
    const onNavigate = open();
    const table = await screen.findByRole("table");

    fireEvent.click(within(table).getAllByRole("row")[1]);
    await waitFor(() => expect(url()).toContain("open=img-a"));
    const dialog = await screen.findByRole("dialog");

    expect(await within(dialog).findByText("The comparison came back fraud.")).toBeTruthy();
    expect(within(dialog).getByText("Filed 2 times")).toBeTruthy();
    expect(within(dialog).getByText(/filed on more than one visit/)).toBeTruthy();
    expect(within(dialog).getByText("1 duplicate, closest first")).toBeTruthy();
    expect(within(dialog).getByText("Not looked at")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Workflow" }));
    expect(onNavigate).toHaveBeenCalledWith("workflow", { subject: { image_id: "img-b" } });

    fireEvent.click(within(dialog).getByRole("button", { name: "Its duplicates" }));
    await waitFor(() => expect(url()).toContain("open=img-b"));
  });

  it("says when the search has never been run, rather than showing an empty list as clean", async () => {
    getLookalikes.mockResolvedValue({ pictures: [], total: 0, counts: { pictures: 0, photos: 0, different_ihbs: 0, same_ihb: 0, same_employee: 0, different_employees: 0 }, run: null });
    open();

    // In the card's line and in the empty table both.
    await waitFor(() =>
      expect(screen.getAllByText("The duplicate search has not been run yet.")).toHaveLength(2));
  });
});

describe("the words", () => {
  it("floors the percentage, so 94.99% never reads as 95%", () => {
    expect(percent(0.9499)).toBe("94%");
    expect(percent(0.96)).toBe("96%");
  });

  it("names the link between two filings", () => {
    expect(relation({ a: { dealer_id: "1" }, b: { dealer_id: "2" }, same_employee: false })).toBe("Different IHB");
    expect(relation({ a: { dealer_id: "1" }, b: { dealer_id: "1" }, same_ihb: true, same_employee: true }))
      .toBe("Same IHB, same employee");
    expect(relation({ a: { dealer_id: "" }, b: { dealer_id: "" } })).toBe("Not on the visit index");
  });
});

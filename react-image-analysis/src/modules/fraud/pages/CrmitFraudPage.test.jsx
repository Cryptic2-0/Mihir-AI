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
const PAGE = {
  pairs: [PAIR], total: 1,
  counts: { pairs: 120, photos: 180, different_ihb: 7, same_ihb: 100 },
  run: { min_similarity: 0.9, photos: 123035, pairs: 120, finished_at: "2026-11-06 18:00:00" },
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
  it("lists each pair with both filings, what was found, and how they are linked", async () => {
    open();
    const table = await screen.findByRole("table");

    expect(within(table).getByText("96%")).toBeTruthy();
    expect(within(table).getByText("IHB 233 name")).toBeTruthy();
    expect(within(table).getByText("IHB 234 name")).toBeTruthy();
    expect(within(table).getByText("Looked at")).toBeTruthy();
    expect(within(table).getByText("Not looked at")).toBeTruthy();
    expect(within(table).getByText("Different IHB, same employee")).toBeTruthy();
    expect(screen.getByText(/Searched 123,035 photographs at 90%/)).toBeTruthy();
    expect(getLookalikes).toHaveBeenCalledWith("/api",
      expect.objectContaining({ min_similarity: "0.9", scope: "all", offset: 0 }), expect.anything());
  });

  it("narrows to different IHBs from the tile, and keeps it in the address", async () => {
    open();
    await screen.findByRole("table");

    fireEvent.click(screen.getByRole("button", { name: /Different IHB\s*7/ }));

    await waitFor(() => expect(url()).toContain("scope=different_ihb"));
    expect(getLookalikes).toHaveBeenLastCalledWith("/api",
      expect.objectContaining({ scope: "different_ihb" }), expect.anything());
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
    expect(within(dialog).getByText("1 look-alike, closest first")).toBeTruthy();
    expect(within(dialog).getByText("Not looked at")).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: "Workflow" }));
    expect(onNavigate).toHaveBeenCalledWith("workflow", { subject: { image_id: "img-b" } });

    fireEvent.click(within(dialog).getByRole("button", { name: "Its look-alikes" }));
    await waitFor(() => expect(url()).toContain("open=img-b"));
  });

  it("says when the search has never been run, rather than showing an empty list as clean", async () => {
    getLookalikes.mockResolvedValue({ pairs: [], total: 0, counts: { pairs: 0, photos: 0, different_ihb: 0, same_ihb: 0 }, run: null });
    open();

    // In the card's line and in the empty table both.
    await waitFor(() =>
      expect(screen.getAllByText("The look-alike search has not been run yet.")).toHaveLength(2));
  });
});

describe("the words", () => {
  it("floors the percentage, so 89.99% never reads as 90%", () => {
    expect(percent(0.8999)).toBe("89%");
    expect(percent(0.96)).toBe("96%");
  });

  it("names the link between two filings", () => {
    expect(relation({ a: { dealer_id: "1" }, b: { dealer_id: "2" }, same_employee: false })).toBe("Different IHB");
    expect(relation({ a: { dealer_id: "1" }, b: { dealer_id: "1" }, same_ihb: true, same_employee: true }))
      .toBe("Same IHB, same employee");
    expect(relation({ a: { dealer_id: "" }, b: { dealer_id: "" } })).toBe("Not on the visit index");
  });
});

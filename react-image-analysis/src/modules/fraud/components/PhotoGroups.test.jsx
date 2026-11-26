// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

import PhotoGroups from "./PhotoGroups.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(cleanup);

const GROUPS = [
  {
    own: 2, ihbs: 2, first_visit: "2026-05-14", last_visit: "2026-06-05",
    photos: [
      { url: "https://example.invalid/a.png", own: true, comparison_id: "c1", dealer_name: "Tausik Pak",
        dealer_id: "D1", user_name: "Ekramul Haque", post_user: "3453", visit_date: "2026-05-14" },
      { url: "https://example.invalid/b.png", own: true, comparison_id: "c2", dealer_name: "Tausik Pak",
        dealer_id: "D1", user_name: "Ekramul Haque", post_user: "3453", visit_date: "2026-06-05" },
      { url: "https://example.invalid/x.png", own: false, comparison_id: "c1", dealer_name: "Rinku",
        dealer_id: "D9", user_name: "Ravi Das", post_user: "8", visit_date: "2026-05-20" },
    ],
  },
  {
    own: 1, ihbs: 1, first_visit: "2026-07-01", last_visit: "2026-07-01",
    photos: [{ url: "https://example.invalid/c.png", own: true, comparison_id: null, dealer_name: null,
      dealer_id: "D2", user_name: null, post_user: "3453", visit_date: "2026-07-01" }],
  },
];

describe("the Groups view", () => {
  it("draws one card per group, biggest first, saying what is in it", () => {
    render(<PhotoGroups groups={GROUPS} onOpen={() => {}} />);
    const cards = screen.getAllByRole("group");
    expect(cards).toHaveLength(2);
    const first = within(cards[0]);
    expect(first.getByText(/2 of theirs · 1 matched elsewhere · 2 IHBs · 2026-05-14 – 2026-06-05/)).toBeTruthy();
    expect(first.getAllByText("Theirs")).toHaveLength(2);
    expect(first.getByText("Matched")).toBeTruthy();
    expect(first.getByText("Rinku")).toBeTruthy();
    expect(first.getByText("by Ravi Das")).toBeTruthy();
  });

  it("opens a photo that has a comparison, and not one that has none", () => {
    const onOpen = vi.fn();
    render(<PhotoGroups groups={GROUPS} onOpen={onOpen} />);
    fireEvent.click(screen.getByRole("button", { name: /Rinku/ }));
    expect(onOpen).toHaveBeenCalledWith(GROUPS[0].photos[2]);
    const lone = within(screen.getAllByRole("group")[1]);
    expect(lone.queryByRole("button")).toBeNull();
  });

  it("says why it is empty, and when it is loading", () => {
    const { rerender } = render(<PhotoGroups groups={[]} onOpen={() => {}} emptyMessage="Nothing flagged." />);
    expect(screen.getByText("Nothing flagged.")).toBeTruthy();
    rerender(<PhotoGroups groups={null} loading onOpen={() => {}} />);
    expect(screen.getByText(/Grouping the photos/)).toBeTruthy();
  });
});

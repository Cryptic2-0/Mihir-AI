// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import SeeAllModal from "./SeeAllModal.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(cleanup);

describe("the See all template", () => {
  it("draws the title, the count line, the toolbar, the body and the footer", () => {
    render(
      <SeeAllModal
        title="All IHBs"
        subtitle="1,034 IHBs, most visits first"
        toolbar={<input aria-label="find" />}
        note="Only the first 200 can be searched."
        range="1–25 of 1,034"
        pager={<nav aria-label="Pages" />}
        onClose={() => {}}
      >
        <p>the rows</p>
      </SeeAllModal>,
    );

    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "All IHBs" })).toBeTruthy();
    expect(screen.getByText("1,034 IHBs, most visits first")).toBeTruthy();
    expect(screen.getByLabelText("find")).toBeTruthy();
    expect(screen.getByText("the rows")).toBeTruthy();
    expect(screen.getByText("Only the first 200 can be searched.")).toBeTruthy();
    expect(screen.getByText("1–25 of 1,034")).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Pages" })).toBeTruthy();
  });

  it("closes on Escape and on the close button", () => {
    const onClose = vi.fn();
    render(<SeeAllModal title="x" onClose={onClose}>body</SeeAllModal>);

    fireEvent.keyDown(window, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("leaves Escape to the window above it while covered", () => {
    const onClose = vi.fn();
    render(<SeeAllModal title="x" covered onClose={onClose}>body</SeeAllModal>);

    fireEvent.keyDown(window, { key: "Escape" });

    expect(onClose).not.toHaveBeenCalled();
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { ReportFrame, ViewSwitch } from "./ReportFrame.jsx";
import { Section } from "./ui.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(cleanup);

const before = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

describe("ReportFrame", () => {
  it("draws the toolbar in order", () => {
    render(
      <ReportFrame
        title="Rows"
        tabs={<b>T</b>}
        search={<b>S</b>}
        filters={<b>F</b>}
        actions={<b>A</b>}
        exportCsv={<b>E</b>}
        views={<b>V</b>}
      />,
    );
    const order = [
      screen.getByText("T"),
      screen.getByText("S"),
      screen.getByRole("button", { name: "Filters" }),
      screen.getByText("A"),
      screen.getByText("E"),
      screen.getByText("V"),
    ];
    for (let at = 1; at < order.length; at += 1) expect(before(order[at - 1], order[at])).toBe(true);
  });

  it("counts active filters on the button", () => {
    const { rerender } = render(<ReportFrame title="Rows" filters={<b>F</b>} filterCount={2} />);
    expect(screen.getByRole("button", { name: "Filters (2)" })).toBeTruthy();
    rerender(<ReportFrame title="Rows" filters={<b>F</b>} filterCount={0} />);
    expect(screen.getByRole("button", { name: "Filters" })).toBeTruthy();
  });

  it("offers Clear filters only when filtered", () => {
    const clear = vi.fn();
    const { rerender } = render(
      <ReportFrame title="Rows" filters={<b>F</b>} filtered onClearFilters={clear} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(clear).toHaveBeenCalledTimes(1);
    rerender(<ReportFrame title="Rows" filters={<b>F</b>} filtered={false} onClearFilters={clear} />);
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
  });

  it("tints Summary when a line is danger", () => {
    render(<ReportFrame title="Rows" summary={[{ label: "Needs a look", value: "3", danger: true }]} />);
    expect(screen.getByRole("button", { name: "Summary" }).className).toContain("text-destructive");
  });

  it("shows the range and pager", () => {
    render(<ReportFrame title="Rows" total={60} limit={25} offset={25} onOffset={() => {}} />);
    expect(screen.getByText("26–50 of 60")).toBeTruthy();
  });

  it("shows no range when nothing is listed", () => {
    const { rerender } = render(<ReportFrame title="Rows" total={0} limit={25} offset={0} onOffset={() => {}} />);
    expect(screen.queryByText(/of 0/)).toBeNull();
    rerender(<ReportFrame title="Rows" hint="nothing" />);
    expect(screen.getByText("nothing")).toBeTruthy();
  });

  it("hides the footer in the employees view", () => {
    render(<ReportFrame title="Rows" hint="h" hideFooter total={10} limit={25} offset={0} onOffset={() => {}} />);
    expect(screen.queryByText("h")).toBeNull();
    expect(screen.queryByText("1–10 of 10")).toBeNull();
  });
});

describe("ViewSwitch", () => {
  it("offers employees when asked", () => {
    const onChange = vi.fn();
    render(<ViewSwitch value="list" onChange={onChange} views={["list", "grid", "employees"]} />);
    expect(screen.getByRole("button", { name: "List" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Employees" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Grid" }));
    expect(onChange).toHaveBeenCalledWith("grid");
  });
});

describe("Section", () => {
  it("shows a subtitle", () => {
    render(<Section title="X" subtitle="sub">body</Section>);
    expect(screen.getByText("sub")).toBeTruthy();
  });
});

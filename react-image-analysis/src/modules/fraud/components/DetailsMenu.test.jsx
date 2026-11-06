// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import DetailsMenu from "./DetailsMenu.jsx";
import { DETAIL_GROUPS, defaultTicks } from "../lib/reportDetails.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

const KEYS = DETAIL_GROUPS.flatMap((group) => group.rows.map((row) => row.key));
const FULL = Object.fromEntries(KEYS.map((key) => [key, { have: 35, of: 35 }]));

function mount(over = {}) {
  const props = {
    ticks: defaultTicks(), coverage: FULL, crmOk: true,
    onChange: vi.fn(), onReset: vi.fn(), onAll: vi.fn(), ...over,
  };
  render(<DetailsMenu {...props} />);
  return props;
}

const open = () => fireEvent.click(screen.getByRole("button", { name: /Details/ }));

afterEach(cleanup);

describe("DetailsMenu", () => {
  it("shows how many rows are ticked on its button, and nothing else until opened", () => {
    mount();
    const ticked = Object.values(defaultTicks()).filter(Boolean).length;
    expect(screen.getByRole("button", { name: /Details/ }).textContent).toContain(String(ticked));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens a popup of the groups, each row with its source and how many have it", () => {
    mount();
    open();
    const popup = screen.getByRole("dialog", { name: "Report details" });
    expect(popup.textContent).toContain("The pair");
    expect(popup.textContent).toContain("Head office");
    expect(screen.getByLabelText(/How closely the photos match/).closest("label").textContent).toMatch(/ours.*35\/35/);
  });

  it("reports a tick and an untick", () => {
    const props = mount();
    open();
    fireEvent.click(screen.getByLabelText(/What differs between the photos/));
    expect(props.onChange).toHaveBeenCalledWith("differs", true);
    fireEvent.click(screen.getByLabelText(/How closely the photos match/));
    expect(props.onChange).toHaveBeenCalledWith("strength", false);
  });

  it("will not let a row be ticked when nothing is on file for it", () => {
    mount({ coverage: { ...FULL, differs: { have: 0, of: 35 } } });
    open();
    const row = screen.getByLabelText(/What differs between the photos/);
    expect(row.disabled).toBe(true);
    expect(row.checked).toBe(false);
  });

  it("greys every CRM row when the CRM could not be read, and only those", () => {
    mount({ crmOk: false });
    open();
    expect(screen.getByLabelText(/CRM's own photo review/).disabled).toBe(true);
    expect(screen.getByLabelText(/Area and pin code/).disabled).toBe(true);
    expect(screen.getByLabelText(/How closely the photos match/).disabled).toBe(false);
  });

  it("counts only the rows that are both ticked and available", () => {
    mount({ crmOk: false });
    const ticked = KEYS.filter((key) => defaultTicks()[key]);
    const crm = DETAIL_GROUPS.flatMap((group) => group.rows).filter((row) => row.source === "CRM" && row.on);
    expect(screen.getByRole("button", { name: /Details/ }).textContent).toContain(String(ticked.length - crm.length));
  });

  it("resets to the defaults and ticks all", () => {
    const props = mount();
    open();
    fireEvent.click(screen.getByText("Reset to default"));
    fireEvent.click(screen.getByText("Tick all"));
    expect(props.onReset).toHaveBeenCalledTimes(1);
    expect(props.onAll).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape and on a click outside, without leaving the report", () => {
    mount();
    open();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    open();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

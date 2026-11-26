// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { OutcomeTabs } from "./VisitWall.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

afterEach(cleanup);

describe("the History outcome tabs", () => {
  it("offers Fraud beside Flagged: the photographs head office ruled fraud", () => {
    const onChange = vi.fn();
    render(<OutcomeTabs value="all" onChange={onChange}
      coverage={{ visits: 1510, refused: 61, flagged: 60, fraud: 9 }} />);
    const labels = screen.getAllByRole("button").map((one) => one.textContent);
    expect(labels).toEqual(["All 1,510", "Turned away 61", "Flagged 60", "Fraud 9"]);
    fireEvent.click(screen.getByRole("button", { name: "Fraud 9" }));
    expect(onChange).toHaveBeenCalledWith("fraud");
  });

  it("says a dash, not zero, when the record is unreadable", () => {
    render(<OutcomeTabs value="all" onChange={() => {}} coverage={{ visits: 5, known: false }} />);
    expect(screen.getByRole("button", { name: "Fraud —" })).toBeTruthy();
  });
});

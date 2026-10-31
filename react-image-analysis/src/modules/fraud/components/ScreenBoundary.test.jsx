// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import ScreenBoundary from "./ScreenBoundary.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
afterEach(cleanup);

const Boom = () => {
  throw new Error("watcher is not defined");
};

describe("ScreenBoundary", () => {
  it("shows the fallback instead of blanking", () => {
    // React logs a caught render error; keep the test output clean.
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<ScreenBoundary resetKey="/a"><Boom /></ScreenBoundary>);
    expect(screen.getByText("This screen hit an error")).toBeTruthy();
    spy.mockRestore();
  });

  it("renders the next screen after navigating away", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { rerender } = render(<ScreenBoundary resetKey="/a"><Boom /></ScreenBoundary>);
    rerender(<ScreenBoundary resetKey="/b"><p>fine</p></ScreenBoundary>);
    expect(screen.getByText("fine")).toBeTruthy();
    spy.mockRestore();
  });
});

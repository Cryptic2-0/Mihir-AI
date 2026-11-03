// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import ScreenBoundary from "./ScreenBoundary.jsx";

const fallbackRenders = vi.hoisted(() => ({ count: 0 }));
vi.mock("./ui.jsx", async (importOriginal) => {
  const real = await importOriginal();
  return {
    ...real,
    PageState: (props) => {
      fallbackRenders.count += 1;
      return real.PageState(props);
    },
  };
});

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

  it("the first render after navigating away is the new screen, never the fallback", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const log = [];
    fallbackRenders.count = 0;
    const Tracked = ({ name }) => { log.push(name); return <p>{name}</p>; };
    const { rerender } = render(<ScreenBoundary resetKey="/a"><Boom /></ScreenBoundary>);
    const before = fallbackRenders.count;
    rerender(<ScreenBoundary resetKey="/b"><Tracked name="new" /></ScreenBoundary>);
    expect(log).toEqual(["new"]);
    // The fallback is not drawn again on the way to the new screen.
    expect(fallbackRenders.count).toBe(before);
    spy.mockRestore();
  });

  it("the same key keeps the fallback", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { rerender } = render(<ScreenBoundary resetKey="/a"><Boom /></ScreenBoundary>);
    rerender(<ScreenBoundary resetKey="/a"><p>fine</p></ScreenBoundary>);
    expect(screen.getByText("This screen hit an error")).toBeTruthy();
    expect(screen.queryByText("fine")).toBeNull();
    spy.mockRestore();
  });

  it("says what its owner told it to, and the screen's own words otherwise", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <ScreenBoundary resetKey="/a" title="The console hit an error" detail="Reload the page.">
        <Boom />
      </ScreenBoundary>,
    );
    expect(screen.getByText("The console hit an error")).toBeTruthy();
    expect(screen.getByText("Reload the page.")).toBeTruthy();
    expect(screen.queryByText("This screen hit an error")).toBeNull();
    spy.mockRestore();
  });

  it("Retry re-renders the same screen", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    let broken = true;
    const Flaky = () => {
      if (broken) throw new Error("once");
      return <p>recovered</p>;
    };
    render(<ScreenBoundary resetKey="/a"><Flaky /></ScreenBoundary>);
    broken = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByText("recovered")).toBeTruthy();
    spy.mockRestore();
  });
});

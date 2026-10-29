// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import { useDropMissingOpen, useOpenParam } from "./useOpenParam.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

function Harness({ ids = ["c1", "c2"], ready = true }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useOpenParam();
  useDropMissingOpen(open, ids, ready, setOpen);
  return (
    <>
      <output aria-label="Current URL">{location.pathname}{location.search}</output>
      <output aria-label="Open">{open}</output>
      <button onClick={() => setOpen("c7")}>Open c7</button>
      <button onClick={() => setOpen("")}>Close</button>
      <button onClick={() => navigate(-1)}>Browser back</button>
    </>
  );
}

function mount(url, props) {
  return render(
    <MemoryRouter initialEntries={["/report/pipeline", url]} initialIndex={1}>
      <Harness {...props} />
    </MemoryRouter>,
  );
}

const url = () => screen.getByLabelText("Current URL").textContent;

afterEach(cleanup);

describe("the open row in the URL", () => {
  it("writes the open row with replace, keeping the other params", () => {
    mount("/report/verdict?reason=too_similar", { ids: ["c7"] });
    fireEvent.click(screen.getByText("Open c7"));
    expect(url()).toBe("/report/verdict?reason=too_similar&open=c7");
    expect(screen.getByLabelText("Open").textContent).toBe("c7");
    // Replaced, not pushed: one Back leaves the screen.
    fireEvent.click(screen.getByText("Browser back"));
    expect(url()).toBe("/report/pipeline");
  });

  it("removes the param for an empty id", () => {
    mount("/report/verdict?reason=too_similar&open=c1");
    fireEvent.click(screen.getByText("Close"));
    expect(url()).toBe("/report/verdict?reason=too_similar");
  });

  it("drops an open id that is not on the loaded page", () => {
    mount("/report/verdict?open=gone");
    expect(url()).toBe("/report/verdict");
  });

  it("leaves it alone until the page has loaded", () => {
    mount("/report/verdict?open=gone", { ready: false });
    expect(url()).toBe("/report/verdict?open=gone");
  });
});

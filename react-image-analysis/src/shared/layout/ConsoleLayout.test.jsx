// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import ConsoleLayout from "./ConsoleLayout";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("@/context/AuthContext", () => ({
  useAuth: () => ({ user: { name: "soumya" }, signOut: () => {} }),
}));
vi.mock("@/context/ThemeContext", () => ({
  useTheme: () => ({ theme: { accentLight: "#eee", primary: "#000" } }),
}));
vi.mock("./ConsoleTopHeader", () => ({ default: () => null }));
vi.mock("./ThemePalette", () => ({ default: () => null }));
vi.mock("@/shared/layout/ThemePalette", () => ({ default: () => null }));
vi.mock("@/modules/org/components/OrgHierarchyModal", () => ({ default: () => null }));
vi.mock("@/modules/fraud/components/WatcherLight.jsx", () => ({ default: () => null }));

afterEach(cleanup);

const Boom = () => {
  throw new Error("module shell crashed");
};

/** The nav's links as [label, href], and the labels of the ones lit, at `url`. */
function navAt(url) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route element={<ConsoleLayout />}>
          <Route path="*" element={null} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
  const links = [...document.querySelectorAll("nav a")];
  return {
    links: links.map((link) => [link.textContent, link.getAttribute("href")]),
    lit: links.filter((link) => link.style.fontWeight === "600").map((link) => link.textContent),
  };
}

describe("ConsoleLayout", () => {
  it("a crash in the shell's outlet shows the fallback, not a blank page", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <MemoryRouter initialEntries={["/rules"]}>
        <Routes>
          <Route element={<ConsoleLayout />}>
            <Route path="rules" element={<Boom />} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText("This screen hit an error")).toBeTruthy();
    // The rail is still there.
    expect(screen.getByText("Sign out")).toBeTruthy();
    spy.mockRestore();
  });

  it("the fallback is left behind when only the query string changes", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    // A screen that breaks on one query and draws fine on another, at one path.
    const Picky = () => {
      if (new URLSearchParams(useLocation().search).get("x") === "1") throw new Error("bad query");
      return <p>fine</p>;
    };
    render(
      <MemoryRouter initialEntries={["/rules?x=1"]}>
        <Routes>
          <Route element={<ConsoleLayout />}>
            <Route path="rules" element={<Picky />} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText("This screen hit an error")).toBeTruthy();
    // The nav's "Stage rules" is /rules: same path, no query.
    fireEvent.click(screen.getByRole("link", { name: "Stage rules" }));
    expect(screen.getByText("fine")).toBeTruthy();
    spy.mockRestore();
  });

  it("lists the same nav entries, in the same order, linking to the same screens", () => {
    expect(navAt("/rules").links).toEqual([
      ["Stage rules", "/rules"],
      ["Pipeline", "/report/pipeline"],
      ["Detection", "/report/verdict"],
      ["Employees", "/employees"],
      ["Stage detection", "/report/stage"],
      ["Dealer run", "/dealer-run"],
      ["History", "/history"],
      ["Look-alike photos", "/crmit-fraud"],
    ]);
  });

  it.each([
    ["/rules", ["Stage rules"]],
    ["/report/pipeline", ["Pipeline"]],
    ["/report/verdict", ["Detection"]],
    ["/report/detection", ["Detection"]],
    ["/report/intake", ["Detection"]],
    ["/report/stage", ["Stage detection"]],
    ["/employees", ["Employees"]],
    ["/dealer-run", ["Dealer run"]],
    ["/dealer-run/user/4666", ["Dealer run"]],
    ["/history", ["History"]],
    ["/crmit-fraud", ["Look-alike photos"]],
    ["/crmit-fraud?scope=different_ihb&open=img-1", ["Look-alike photos"]],
    // No nav entry of its own.
    ["/workflow/image-123", []],
    ["/account", []],
  ])("on %s lights %j", (url, lit) => {
    expect(navAt(url).lit).toEqual(lit);
  });

  it("lights History on one person's or IHB's history, not only on the search", () => {
    // History was an exact match on /history, so "Full history" lit nothing.
    expect(navAt("/history/user/4384").lit).toEqual(["History"]);
    cleanup();
    expect(navAt("/history/dealer/233118216").lit).toEqual(["History"]);
  });

  it("lights Detection on Challenged, the third of its views", () => {
    // Detection matched Flagged pairs and Turned away but not Challenged.
    expect(navAt("/report/challenged").lit).toEqual(["Detection"]);
  });
});

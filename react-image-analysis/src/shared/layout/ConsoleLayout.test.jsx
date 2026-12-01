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

// The signed-in employee's grants, as /authz/me would give them. Each test
// starts granted; the access tests below take it away.
const access = { ready: true, granted: true };
vi.mock("@/context/AbilityContext", () => ({
  useAbility: () => ({
    ready: access.ready,
    can: (action, subject) => access.granted && action === "VIEW" && subject === "VISIT_VERIFICATION",
  }),
}));

afterEach(() => {
  cleanup();
  access.ready = true;
  access.granted = true;
});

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

/** The console at `url` with a stand-in screen, as the employee's grants allow. */
function consoleAt(url) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route element={<ConsoleLayout />}>
          <Route path="account" element={<p>my account</p>} />
          <Route path="*" element={<p>a screen</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe("ConsoleLayout access", () => {
  it("shows the screen to an employee granted View Visit Verification", () => {
    consoleAt("/rules");
    expect(screen.getByText("a screen")).toBeTruthy();
    expect(screen.queryByText("You don't have access to this")).toBeNull();
  });

  it("shows no access, not the screen, on a typed URL without the grant", () => {
    access.granted = false;
    consoleAt("/report/verdict");
    expect(screen.getByText("You don't have access to this")).toBeTruthy();
    expect(screen.queryByText("a screen")).toBeNull();
  });

  it("hides every menu link without the grant", () => {
    access.granted = false;
    expect(navAt("/rules").links).toEqual([]);
  });

  it("draws nothing gated while the grants are still loading", () => {
    access.ready = false;
    access.granted = false;
    consoleAt("/rules");
    expect(screen.queryByText("a screen")).toBeNull();
    expect(screen.queryByText("You don't have access to this")).toBeNull();
  });

  it("still opens the employee's own account page without the grant", () => {
    access.granted = false;
    consoleAt("/account");
    expect(screen.getByText("my account")).toBeTruthy();
  });
});

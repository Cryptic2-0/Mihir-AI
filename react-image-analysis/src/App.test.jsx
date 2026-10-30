// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Outlet, useLocation } from "react-router-dom";

import { ConsoleRoutes } from "./App.tsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("@/context/AuthContext", () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => ({ user: { name: "soumya" } }),
}));
vi.mock("@/context/AbilityContext", () => ({ AbilityProvider: ({ children }) => children }));
vi.mock("@/shared/layout/ConsoleLayout", () => ({ default: () => <Outlet /> }));
vi.mock("@/modules/auth/pages/Login", () => ({ default: () => null }));
vi.mock("@/modules/auth/pages/ResetPassword", () => ({ default: () => null }));
vi.mock("@/modules/auth/pages/Signup", () => ({ default: () => null }));
vi.mock("@/modules/account/pages/Account", () => ({ default: () => null }));
vi.mock("@/modules/fraud/FraudModule", () => ({
  ModuleRoute: () => <p data-testid="module">{useLocation().pathname}</p>,
}));

function mount(url) {
  cleanup();
  render(
    <MemoryRouter initialEntries={[url]}>
      <ConsoleRoutes />
    </MemoryRouter>,
  );
  return screen.getByTestId("module").textContent;
}

afterEach(cleanup);

describe("console routes", () => {
  it("opens one person's history rather than redirecting to Stage rules", () => {
    // "Full history" on a name's overlay goes here; the catch-all sent it to /rules.
    expect(mount("/history/user/4384")).toBe("/history/user/4384");
    expect(mount("/history/dealer/233118216")).toBe("/history/dealer/233118216");
  });

  it("still opens the History search", () => {
    expect(mount("/history")).toBe("/history");
  });
});

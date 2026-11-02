// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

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
});

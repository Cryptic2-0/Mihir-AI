// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { BreadcrumbProvider, useBreadcrumbs } from "@/context/BreadcrumbContext";
import FraudModule from "./FraudModule.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
// The checks never answer, and every screen is a stub: only the module's own
// chrome -- the strip and the breadcrumb it publishes -- is under test.
vi.mock("./api.js", async (importOriginal) => ({
  ...await importOriginal(), DEFAULT_BASE: "/api",
  getStats: () => new Promise(() => {}), getHealth: () => new Promise(() => {}),
}));
vi.mock("@/context/AbilityContext", () => ({ useAbility: () => ({ can: () => true, ready: true }) }));
// Hoisted, so the module imports the stubs and never loads a real screen.
vi.mock("./pages/CrmitFraudPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/DealerRunPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/DecoyPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/HistoryPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/IntakeLogPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/PipelinePage.jsx", () => ({ default: () => null }));
vi.mock("./pages/RulesPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/StageDetectionPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/VerdictPage.jsx", () => ({ default: () => null }));
vi.mock("./pages/WorkflowPage.jsx", () => ({ default: () => null }));

function Trail() {
  const { crumbs } = useBreadcrumbs();
  return <output aria-label="Trail">{crumbs.map((crumb) => crumb.label).join(" > ")}</output>;
}

afterEach(cleanup);

describe("the module's titles", () => {
  it.each([
    ["/report/verdict", "Detection"],
    ["/report/intake", "Detection"],
    ["/report/challenged", "Detection"],
    ["/report/stage", "Stage detection"],
    ["/report/pipeline", "Pipeline"],
    ["/crmit-fraud", "Look-alike photos"],
  ])("titles %s by its nav name, %s", (path, title) => {
    render(
      <MemoryRouter initialEntries={[path]}>
        <BreadcrumbProvider>
          <Trail />
          <FraudModule />
        </BreadcrumbProvider>
      </MemoryRouter>,
    );
    expect(screen.getByLabelText("Trail").textContent).toBe(`Fraud detection > ${title}`);
    // The console header already prints the title; the strip does not repeat it.
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });
});

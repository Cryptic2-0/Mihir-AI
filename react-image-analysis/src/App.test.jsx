// @vitest-environment jsdom
import React, { useEffect } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import { ConsoleRoutes } from "./App.tsx";
import * as routes from "@/modules/fraud/routes.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
// Which piece of the shell's chrome throws, and how many times each has mounted.
// Both are the pieces that sit outside the screen's own boundary.
const chrome = vi.hoisted(() => ({ broken: null, mounts: { header: 0, watcher: 0 } }));
vi.mock("@/context/AuthContext", () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => ({ user: { name: "soumya" }, signOut: () => {} }),
}));
vi.mock("@/context/AbilityContext", () => ({
  AbilityProvider: ({ children }) => children,
  useAbility: () => ({ can: () => true, ready: true }),
}));
vi.mock("@/context/ThemeContext", () => ({
  useTheme: () => ({ theme: { accentLight: "#eee", primary: "#000" } }),
}));
vi.mock("@/shared/layout/ConsoleTopHeader", () => ({
  default: function Header() {
    useEffect(() => { chrome.mounts.header += 1; }, []);
    if (chrome.broken === "header") throw new Error("header crashed");
    return null;
  },
}));
vi.mock("@/shared/layout/ThemePalette", () => ({ default: () => null }));
vi.mock("@/modules/org/components/OrgHierarchyModal", () => ({ default: () => null }));
vi.mock("@/modules/fraud/components/WatcherLight.jsx", () => ({
  default: function Light() {
    useEffect(() => { chrome.mounts.watcher += 1; }, []);
    if (chrome.broken === "watcher") throw new Error("watcher is not defined");
    return null;
  },
}));
vi.mock("@/modules/fraud/components/Subject.jsx", () => ({ SubjectProvider: ({ children }) => children }));
// The health checks never answer, so the module shows its screen and nothing else.
vi.mock("@/modules/fraud/api.js", () => ({
  DEFAULT_BASE: "/api",
  getStats: () => new Promise(() => {}),
  getHealth: () => new Promise(() => {}),
}));
// Every screen is a stub that names itself and what it was asked to show: the
// dispatch is what is under test, not the pages.
vi.mock("@/modules/auth/pages/Login", () => ({ default: () => <Screen name="login" /> }));
vi.mock("@/modules/auth/pages/ResetPassword", () => ({ default: () => <Screen name="reset-password" /> }));
vi.mock("@/modules/auth/pages/Signup", () => ({ default: () => <Screen name="signup" /> }));
vi.mock("@/modules/account/pages/Account", () => ({ default: () => <Screen name="account" /> }));
vi.mock("@/modules/fraud/pages/RulesPage.jsx", () => ({ default: () => <Screen name="rules" /> }));
vi.mock("@/modules/fraud/pages/PipelinePage.jsx", () => ({ default: () => <Screen name="pipeline" /> }));
vi.mock("@/modules/fraud/pages/VerdictPage.jsx", () => ({ default: () => <Screen name="verdict" /> }));
vi.mock("@/modules/fraud/pages/IntakeLogPage.jsx", () => ({
  default: ({ challengedOnly }) => <Screen name={challengedOnly ? "challenged" : "intake"} />,
}));
vi.mock("@/modules/fraud/pages/StageDetectionPage.jsx", () => ({ default: () => <Screen name="stage" /> }));
vi.mock("@/modules/fraud/pages/CrmitFraudPage.jsx", () => ({ default: () => <Screen name="crmit" /> }));
vi.mock("@/modules/fraud/pages/EmployeesPage.jsx", () => ({ default: () => <Screen name="employees" /> }));
// The real page reads its subject off the path itself; the stub does the same.
vi.mock("@/modules/fraud/pages/DealerRunPage.jsx", async () => {
  const { runSubjectFromPath } = await import("@/modules/fraud/lib/dealerRun.js");
  return {
    default: function DealerRun() {
      const { kind, id } = runSubjectFromPath(useLocation().pathname);
      return <Screen name="dealer" detail={id ? kind + ":" + id : ""} />;
    },
  };
});
vi.mock("@/modules/fraud/pages/HistoryPage.jsx", () => ({
  default: ({ subject }) => <Screen name="history" detail={subject ? subject.kind + ":" + subject.id : ""} />,
}));
vi.mock("@/modules/fraud/pages/WorkflowPage.jsx", () => ({
  default: ({ subject }) => <Screen name="workflow" detail={subject ? subject.image_id ?? subject.source_url : ""} />,
}));

function Screen({ name, detail = "" }) {
  const { pathname, search, hash } = useLocation();
  return <p data-testid="screen" data-url={pathname + search + hash} data-detail={detail}>{name}</p>;
}

/**
 * Where a URL ends up through the real routes, layout and module: the address
 * after every redirect, the screen, the nav entry that is lit, and the subject
 * the screen was handed.
 */
function visit(url) {
  cleanup();
  render(
    <MemoryRouter initialEntries={[url]}>
      <ConsoleRoutes />
    </MemoryRouter>,
  );
  const shown = screen.getByTestId("screen");
  const lit = [...document.querySelectorAll("nav a")]
    .filter((link) => link.style.fontWeight === "600")
    .map((link) => link.textContent);
  return {
    url: shown.dataset.url,
    screen: shown.textContent,
    nav: lit.join(",") || null,
    detail: shown.dataset.detail,
  };
}

afterEach(cleanup);

// [visited, address it ends on, screen, lit nav entry, subject the screen got].
// Captured from the console as it stood on 2026-11-02 (20bd699), before one
// route table replaced the five places that each read paths their own way:
// App.tsx's prefixes, routes.js, the nav's match rules, workflowSubject and the
// dealer-run parsers. Every screen is unchanged. A trailing comment marks a row
// the table changed on purpose: the nav now lights whatever screen is showing
// (History on one person, Detection on Challenged, and stray slashes); a path no
// screen serves is sent to /rules rather than showing Stage rules at its own
// address; and a trailing slash reads the same for every screen's params.
const ROUTES = [
  // Each screen at its own address, and the variants a link or a hand can make.
  ["/", "/rules", "rules", "Stage rules", ""],
  ["/rules", "/rules", "rules", "Stage rules", ""],
  ["/rules/", "/rules/", "rules", "Stage rules", ""], // nav was null
  ["/rules?tab=x#top", "/rules?tab=x#top", "rules", "Stage rules", ""],
  ["/rules/x", "/rules", "rules", "Stage rules", ""],
  ["/report", "/rules", "rules", "Stage rules", ""], // stayed on /report before, nav unlit
  ["/report/", "/rules", "rules", "Stage rules", ""], // stayed on /report/ before, nav unlit
  ["/report/pipeline", "/report/pipeline", "pipeline", "Pipeline", ""],
  ["/report/pipeline/", "/report/pipeline/", "pipeline", "Pipeline", ""], // nav was null
  ["/report/pipeline?state=corpus#photographs", "/report/pipeline?state=corpus#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline?queue=intake#queues", "/report/pipeline?queue=intake#queues", "pipeline", "Pipeline", ""],
  ["/report/pipeline/xyz", "/report/pipeline/xyz", "pipeline", "Pipeline", ""], // nav was null
  ["/report/verdict", "/report/verdict", "verdict", "Detection", ""],
  ["/report/verdict?pipeline_state=in_review", "/report/verdict?pipeline_state=in_review", "verdict", "Detection", ""],
  ["/report/verdict?show=all", "/report/verdict?show=all", "verdict", "Detection", ""],
  ["/report/verdict?pipeline_state=closed&show=flagged", "/report/verdict?pipeline_state=closed&show=flagged", "verdict", "Detection", ""],
  ["/report/verdictx", "/report/verdictx", "pipeline", "Pipeline", ""], // nav was Detection
  ["/report/detection", "/report/detection", "verdict", "Detection", ""],
  ["/report/intake", "/report/intake", "intake", "Detection", ""],
  ["/report/intake?pipeline_state=held", "/report/intake?pipeline_state=held", "intake", "Detection", ""],
  ["/report/intake?verdict=", "/report/intake?verdict=", "intake", "Detection", ""],
  ["/report/challenged", "/report/challenged", "challenged", "Detection", ""], // nav was null
  ["/report/stage", "/report/stage", "stage", "Stage detection", ""],
  ["/report/review", "/report/review", "pipeline", "Pipeline", ""], // nav was null
  ["/workflow", "/workflow", "workflow", null, ""],
  ["/workflow/image-123", "/workflow/image-123", "workflow", null, "image-123"],
  ["/workflow/image%2F123", "/workflow/image%2F123", "workflow", null, "image/123"],
  ["/workflow/image-123/", "/workflow/image-123/", "workflow", null, "image-123"], // named no image before
  ["/workflow/a/b", "/workflow/a/b", "workflow", null, ""],
  ["/workflow/%E0", "/workflow/%E0", "workflow", null, ""],
  ["/workflow?source_url=https%3A%2F%2Fphotos.invalid%2Fa.jpg", "/workflow?source_url=https%3A%2F%2Fphotos.invalid%2Fa.jpg", "workflow", null, "https://photos.invalid/a.jpg"],
  ["/history", "/history", "history", "History", ""],
  ["/history/", "/history/", "history", "History", ""], // nav was null
  ["/history/user/4384", "/history/user/4384", "history", "History", "user:4384"], // nav was null
  ["/history/dealer/233118216", "/history/dealer/233118216", "history", "History", "dealer:233118216"], // nav was null
  ["/history/user/4384/", "/history/user/4384/", "history", "History", "user:4384"], // nav was null
  ["/history/robot/1", "/history/robot/1", "history", "History", ""], // nav was null
  ["/history/user/%E0", "/history/user/%E0", "history", "History", ""], // nav was null
  // Decoy upload is gone (2026-11-20): its old address lands on Stage rules.
  ["/decoy", "/rules", "rules", "Stage rules", ""],
  ["/decoy/", "/rules", "rules", "Stage rules", ""],
  ["/decoy/x", "/rules", "rules", "Stage rules", ""],
  ["/dealer-run", "/dealer-run", "dealer", "Dealer run", ""],
  ["/dealer-run/233100001", "/dealer-run/233100001", "dealer", "Dealer run", "dealer:233100001"],
  ["/dealer-run/user/4666", "/dealer-run/user/4666", "dealer", "Dealer run", "user:4666"],
  ["/dealer-run/a/b", "/dealer-run/a/b", "dealer", "Dealer run", ""],
  ["/dealer-run/user", "/dealer-run/user", "dealer", "Dealer run", "dealer:user"],
  ["/dealer-run/user/%E0", "/dealer-run/user/%E0", "dealer", "Dealer run", ""],
  ["/dealer-run/233100001/", "/dealer-run/233100001/", "dealer", "Dealer run", "dealer:233100001"],
  ["/dealer-run/%E0", "/dealer-run/%E0", "dealer", "Dealer run", ""],
  // The routes outside the module.
  ["/account", "/account", "account", null, ""],
  ["/account/x", "/rules", "rules", "Stage rules", ""],
  ["/login", "/login", "login", null, ""],
  ["/signup", "/signup", "signup", null, ""],
  ["/reset-password", "/reset-password", "reset-password", null, ""],
  // Paths nobody serves.
  ["/nowhere", "/rules", "rules", "Stage rules", ""],
  ["/nowhere/deep?x=1", "/rules", "rules", "Stage rules", ""],
  ["/fraudulent", "/rules", "rules", "Stage rules", ""],
  ["/Rules", "/rules", "rules", "Stage rules", ""], // stayed on /Rules before, nav unlit
  ["/Decoy", "/rules", "rules", "Stage rules", ""], // stayed on /Decoy before, nav unlit
  ["/History/user/1", "/rules", "rules", "Stage rules", ""], // stayed on /History/user/1 before, nav unlit
  ["/REPORT/pipeline", "/rules", "rules", "Stage rules", ""], // stayed on /REPORT/pipeline before, nav unlit
  // Old bookmarks under the retired /fraud prefix.
  ["/fraud", "/rules", "rules", "Stage rules", ""],
  ["/fraud/", "/rules", "rules", "Stage rules", ""],
  ["/fraud/rules", "/rules", "rules", "Stage rules", ""],
  ["/fraud/report/pipeline?state=corpus#photographs", "/report/pipeline?state=corpus#photographs", "pipeline", "Pipeline", ""],
  ["/fraud/report/verdict", "/report/verdict", "verdict", "Detection", ""],
  ["/fraud/report/detection", "/report/detection", "verdict", "Detection", ""],
  ["/fraud/report/challenged", "/report/challenged", "challenged", "Detection", ""], // nav was null
  ["/fraud/report", "/rules", "rules", "Stage rules", ""], // ended on /report before, nav unlit
  ["/fraud/workflow/image%2F123?source_url=photo", "/workflow/image%2F123?source_url=photo", "workflow", null, "image/123"],
  ["/fraud/history/user/4384", "/history/user/4384", "history", "History", "user:4384"], // nav was null
  ["/fraud/decoy", "/rules", "rules", "Stage rules", ""],
  ["/fraud/decoy/x", "/rules", "rules", "Stage rules", ""],
  ["/fraud/dealer-run/233100001", "/dealer-run/233100001", "dealer", "Dealer run", "dealer:233100001"],
  ["/fraud/dealer-run/user/4666", "/dealer-run/user/4666", "dealer", "Dealer run", "user:4666"],
  ["/fraud/nowhere", "/rules", "rules", "Stage rules", ""],
  ["/Fraud/report/pipeline", "/rules", "rules", "Stage rules", ""], // stayed on /Fraud/report/pipeline before, nav unlit
  ["/fraud/report/stage", "/report/stage", "stage", "Stage detection", ""],
  ["/fraud/report/intake?verdict=reupload", "/report/intake", "intake", "Detection", ""],
  ["/fraud/history", "/history", "history", "History", ""],
  ["/fraud/workflow", "/workflow", "workflow", null, ""],
  ["/fraud/dealer-run", "/dealer-run", "dealer", "Dealer run", ""],
  // Old bookmarks of the retired records and intake pages.
  ["/fraud/report/pipeline/records?state=held&dealer_id=42", "/report/intake?pipeline_state=held&dealer_id=42", "intake", "Detection", ""],
  ["/report/pipeline/records?state=staged", "/report/stage", "stage", "Stage detection", ""],
  ["/report/pipeline/records?state=cleared&show=all", "/report/verdict?pipeline_state=cleared", "verdict", "Detection", ""],
  ["/report/pipeline/records?state=described", "/report/pipeline?state=described#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline/records?state=released", "/report/intake?pipeline_state=released", "intake", "Detection", ""],
  ["/report/pipeline/records?state=closed&offset=0", "/report/verdict?pipeline_state=closed", "verdict", "Detection", ""],
  ["/report/pipeline/records", "/report/pipeline#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline/records?state=in_review", "/report/verdict?pipeline_state=in_review", "verdict", "Detection", ""],
  ["/report/pipeline/records?state=rejected_local", "/report/pipeline?state=rejected_local#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline/records?state=queued_fraud", "/report/pipeline?state=queued_fraud#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline/records?state=corpus", "/report/pipeline?state=corpus#photographs", "pipeline", "Pipeline", ""],
  ["/report/pipeline/records?state=waiting", "/report/pipeline?queue=intake#queues", "pipeline", "Pipeline", ""],
  ["/fraud/report/pipeline/intake?state=waiting&offset=50", "/report/pipeline?queue=intake&queue_state=waiting&queue_offset=50#queues", "pipeline", "Pipeline", ""],
  ["/report/pipeline/intake", "/report/pipeline?queue=intake#queues", "pipeline", "Pipeline", ""],
  ["/report/pipeline/intake?state=active&offset=0", "/report/pipeline?queue=intake#queues", "pipeline", "Pipeline", ""],
  // Report filters that only restate a default are dropped from the address.
  ["/report/verdict?pipeline_state=in_review&show=all", "/report/verdict?pipeline_state=in_review", "verdict", "Detection", ""],
  ["/report/verdict?pipeline_state=closed&show=all&offset=0", "/report/verdict?pipeline_state=closed", "verdict", "Detection", ""],
  ["/report/verdict?reason=x&show=flagged", "/report/verdict?reason=x", "verdict", "Detection", ""],
  ["/report/verdict?dealer_id=&rule=&offset=0", "/report/verdict", "verdict", "Detection", ""],
  ["/report/pipeline?queue=intake&queue_state=active&queue_offset=0", "/report/pipeline?queue=intake", "pipeline", "Pipeline", ""],
  ["/report/pipeline?state=", "/report/pipeline", "pipeline", "Pipeline", ""],
  ["/report/intake?verdict=reupload&dealer_id=&reason=&offset=0", "/report/intake", "intake", "Detection", ""],
  ["/report/challenged?verdict=reupload", "/report/challenged", "challenged", "Detection", ""], // nav was null
  ["/report/stage?offset=0&dealer_id=", "/report/stage", "stage", "Stage detection", ""],
  ["/report/detection?offset=0", "/report/detection?offset=0", "verdict", "Detection", ""],
];

describe("console routes", () => {
  it("opens one person's history rather than redirecting to Stage rules", () => {
    // "Full history" on a name's overlay goes here; the catch-all sent it to /rules.
    expect(visit("/history/user/4384")).toMatchObject({ url: "/history/user/4384", screen: "history" });
    expect(visit("/history/dealer/233118216")).toMatchObject({ url: "/history/dealer/233118216", screen: "history" });
  });

  it("still opens the History search", () => {
    expect(visit("/history")).toMatchObject({ url: "/history", screen: "history" });
  });

  it.each(ROUTES)("%s ends on %s, showing %s, with %s lit", (url, address, shown, nav, detail) => {
    expect(visit(url)).toEqual({ url: address, screen: shown, nav, detail });
  });
});

describe("the route table", () => {
  it("is what the console routes by", () => {
    expect(routes.SCREENS?.length).toBeGreaterThan(0);
  });

  // Each row at its own address, and each of its patterns with a sample in
  // every `:param` and below every `*`: all reach the row's screen, and the nav
  // lights the row's entry.
  const samples = (routes.SCREENS || []).flatMap((row) => [
    ...(row.path ? [[row.path, row]] : []),
    ...(row.match || []).map((pattern) => [pattern.replace(/:\w+/g, "4384").replace(/\*$/, "sub"), row]),
  ]);

  it.each(samples)("%s shows its row's screen", (url, row) => {
    const lit = (routes.SCREENS || []).find((other) => other.screen === row.screen && other.nav)?.nav.label ?? null;
    expect(visit(url)).toMatchObject({ url, screen: row.screen, nav: lit });
  });

  it("links every row with an address to that address", () => {
    for (const row of (routes.SCREENS || []).filter((each) => each.path)) {
      expect(routes.routeFor(row.screen)).toBe(row.path);
    }
  });
});

describe("the shell's chrome", () => {
  afterEach(() => {
    chrome.broken = null;
    chrome.mounts.header = 0;
    chrome.mounts.watcher = 0;
  });

  // The screen's own boundary only covers the slot a screen draws in. The
  // header and the watcher light sit outside it, so before the root boundary a
  // crash in either one blanked the whole page.
  it.each([
    ["header", "header"],
    ["watcher light", "watcher"],
  ])("a crash in the %s shows the error panel, and Try again mounts the shell afresh", (_name, piece) => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    chrome.broken = piece;
    render(
      <MemoryRouter initialEntries={["/rules"]}>
        <ConsoleRoutes />
      </MemoryRouter>,
    );
    expect(screen.getByText("The console hit an error")).toBeTruthy();
    expect(screen.queryByTestId("screen")).toBeNull();

    chrome.broken = null;
    chrome.mounts.header = 0;
    chrome.mounts.watcher = 0;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(screen.queryByText("The console hit an error")).toBeNull();
    // Mounted again, not just drawn again: the piece that crashed has a new instance.
    expect(chrome.mounts[piece]).toBeGreaterThan(0);
    expect(screen.getByTestId("screen").textContent).toBe("rules");
    spy.mockRestore();
  });

  it("leaves the panel behind when the address changes, even only in the query string", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    let go;
    function Handle() {
      go = useNavigate();
      return null;
    }
    chrome.broken = "header";
    render(
      <MemoryRouter initialEntries={["/report/verdict?x=1"]}>
        <Handle />
        <ConsoleRoutes />
      </MemoryRouter>,
    );
    expect(screen.getByText("The console hit an error")).toBeTruthy();

    chrome.broken = null;
    act(() => go("/report/verdict?x=2"));

    expect(screen.queryByText("The console hit an error")).toBeNull();
    expect(screen.getByTestId("screen").textContent).toBe("verdict");
    spy.mockRestore();
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Outlet, useLocation, useNavigate } from "react-router-dom";

import { ConsoleRoutes } from "@/App.tsx";
import { getIntakeChecks, getPipeline, getQueueJobs, getVerdicts } from "../api.js";
import { pipelineDestination } from "../routes.js";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
// The health checks never answer: the module shows its screen and nothing else.
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), DEFAULT_BASE: "/api",
  getPipeline: vi.fn(), getQueueJobs: vi.fn(), getIntakeChecks: vi.fn(), getVerdicts: vi.fn(),
  getStats: () => new Promise(() => {}), getHealth: () => new Promise(() => {}),
}));
vi.mock("@/context/AuthContext", () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => ({ user: { name: "soumya" } }),
}));
vi.mock("@/context/AbilityContext", () => ({
  AbilityProvider: ({ children }) => children,
  useAbility: () => ({ can: () => true, ready: true }),
}));
// The real routes and module pick the screen; the shell around them is only the
// address bar and the browser's Back button.
vi.mock("@/shared/layout/ConsoleLayout", () => ({ default: Shell }));
vi.mock("../components/QueuesPanel.jsx", async (importOriginal) => ({
  ...await importOriginal(),
  useQueues: () => ({ data: { queues: { intake: {
    waiting: 2, running: 1, failed: 0, switch: { enabled: true, source: "config-manager" }, worker: {},
  } } } }),
}));
vi.mock("../components/Subject.jsx", () => ({
  SubjectProvider: ({ children }) => children, DealerName: () => null, ProjectName: () => null, UserName: () => null,
}));

const STATES = ["rejected_local", "described", "held", "released", "queued_fraud", "in_review", "cleared", "closed", "staged"];
const counts = { ...Object.fromEntries(STATES.map((state) => [state, state === "described" ? 6 : 0])), total: 6, corpus: 111672 };

function Shell() {
  const location = useLocation();
  const navigate = useNavigate();
  return <>
    <output aria-label="Current URL">{location.pathname}{location.search}{location.hash}</output>
    <button onClick={() => navigate(-1)}>Browser back</button>
    <Outlet />
  </>;
}
function open(url = "/report/pipeline") {
  return render(<MemoryRouter initialEntries={[url]}><ConsoleRoutes /></MemoryRouter>);
}
beforeEach(() => {
  vi.resetAllMocks();
  getPipeline.mockImplementation(async (_base, { state }) => ({
    counts, total: state ? 1 : 6,
    items: state ? [{ image_id: state, state, source_url: `https://photos.invalid/image/${state}.jpg` }] : [],
  }));
  getIntakeChecks.mockResolvedValue({ checks: [], total: 0 });
  getVerdicts.mockResolvedValue({ verdicts: [], total: 0 });
  getQueueJobs.mockResolvedValue({ jobs: [
    { job_id: 1, state: "running", source_url: "https://photos.invalid/image/running.jpg" },
    { job_id: 2, state: "waiting", source_url: "https://photos.invalid/image/waiting.jpg" },
  ] });
});
afterEach(cleanup);

describe("Every photograph's toolbar", () => {
  it("keeps the status in its Filters menu, counted on the button", async () => {
    open("/report/pipeline?state=described");
    const card = (await screen.findByText("Every photograph, and where it got to")).closest("section");
    expect(within(card).queryByText("All pipeline statuses")).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: "Filters (1)" }));
    expect(within(card).getByRole("button", { name: /Clear filters/ })).toBeTruthy();
  });

  it("shows the status a funnel link picked, outside the closed menu, with a way off", async () => {
    open("/report/pipeline?state=described");
    const card = (await screen.findByText("Every photograph, and where it got to")).closest("section");
    expect(within(card).getByText("Status: Described")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Remove Status: Described" }));
    await waitFor(() => expect(screen.getByLabelText("Current URL").textContent).toBe("/report/pipeline"));
  });
});

describe("pipeline links reuse existing screens", () => {
  it("links every status, including empty ones, without adding any pages", async () => {
    open();
    await screen.findByRole("link", { name: /Waiting for intake/ });
    for (const state of [...STATES, "corpus"]) {
      expect(document.querySelector(`a[href="${pipelineDestination(state)}"]`)).not.toBeNull();
    }
    expect(document.querySelector('a[href*="/records"]')).toBeNull();
    expect(document.querySelector('a[href^="/fraud/"]')).toBeNull();
  });

  it("keeps pipeline-only statuses and corpus in the existing table", async () => {
    open();
    fireEvent.click(await screen.findByRole("link", { name: /Described/ }));
    await screen.findByText("…/image/described.jpg");
    expect(screen.getByText("The funnel, gate by gate")).toBeTruthy();
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/pipeline?state=described#photographs");
    fireEvent.click(screen.getByRole("link", { name: /Corpus/ }));
    await screen.findByText("…/image/corpus.jpg");
  });

  it("opens held photos in Turned away with a visible filter, and allows changing or clearing it", async () => {
    open("/fraud/report/pipeline/records?state=held");
    // In sight without opening anything: a chip, and the count on the menu.
    expect(await screen.findByText("Status: Held")).toBeTruthy();
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/intake?pipeline_state=held");
    expect(getIntakeChecks).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "held", offset: 0 }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
    fireEvent.click(screen.getByRole("button", { name: "Held" }));
    fireEvent.click(screen.getByRole("option", { name: "Released" }));
    await waitFor(() => expect(getIntakeChecks).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "released", offset: 0 }), expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    await waitFor(() => expect(getIntakeChecks).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "held" }), expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(getIntakeChecks).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: undefined }), expect.any(AbortSignal)));
  });

  it("opens review states in Detection without the default worklist hiding completed rows", async () => {
    open();
    fireEvent.click(await screen.findByRole("link", { name: /In review/ }));
    // The status the link carried shows as a chip -- the only place it appears.
    expect(await screen.findByText("Status: In review")).toBeTruthy();
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/verdict?pipeline_state=in_review");
    expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "in_review", needs_person: undefined }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    expect(screen.queryByText("All statuses")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove Status: In review" }));
    await waitFor(() => expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: undefined }), expect.any(AbortSignal)));
    expect(screen.queryByText("Status: In review")).toBeNull();
  });

  it.each(["in_review", "cleared", "closed"])("infers All for bookmarked %s links without adding show=all", async (state) => {
    open("/report/verdict?pipeline_state=" + state + "&show=all");
    await screen.findByRole("button", { name: "All" });
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/verdict?pipeline_state=" + state);
    expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: state, needs_person: undefined }), expect.any(AbortSignal));
  });

  it("preserves an explicitly narrower view and restores implicit defaults on back and clear", async () => {
    open("/report/verdict?pipeline_state=cleared");
    await screen.findByRole("button", { name: "All" });
    fireEvent.click(screen.getByRole("button", { name: "Needs a look" }));
    await waitFor(() => expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "cleared", needs_person: true }), expect.any(AbortSignal)));
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/verdict?show=flagged&pipeline_state=cleared");
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    await waitFor(() => expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: "cleared", needs_person: undefined }), expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ pipeline_state: undefined, needs_person: true }), expect.any(AbortSignal)));
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/verdict");
  });

  it("retains All as an explicit choice when no pipeline status implies it", async () => {
    open("/report/verdict");
    await screen.findByRole("button", { name: "All" });
    expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ needs_person: true }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(getVerdicts).toHaveBeenLastCalledWith("/api", expect.objectContaining({ needs_person: undefined }), expect.any(AbortSignal)));
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/verdict?show=all");
  });

  it("asks only for challenged photos on the Challenged view", async () => {
    open("/report/challenged");
    await waitFor(() => expect(getIntakeChecks).toHaveBeenCalled());
    expect(getIntakeChecks.mock.calls.at(-1)[1]).toMatchObject({ challenged: true });
  });

  it("keeps the open Turned away row in the URL", async () => {
    getIntakeChecks.mockResolvedValue({ checks: [{
      intake_id: "i1", verdict: "reupload", source_url: "https://photos.invalid/image/i1.jpg",
      checked_at: "2026-10-28 10:00:00", reasons: [],
    }], total: 1 });
    open("/report/intake");
    const rows = await screen.findAllByRole("row");
    fireEvent.click(rows[1]);
    await waitFor(() => expect(screen.getByLabelText("Current URL").textContent).toContain("open=i1"));
  });

  it("expands intake jobs in the existing queue panel and previews the photo", async () => {
    open();
    fireEvent.click(await screen.findByRole("link", { name: /Waiting for intake/ }));
    await screen.findByText("…/image/running.jpg");
    expect(screen.getByText("The funnel, gate by gate")).toBeTruthy();
    expect(screen.getByLabelText("Current URL").textContent).toBe("/report/pipeline?queue=intake#queues");
    expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", { state: "active", offset: 0, limit: 51 }, expect.any(AbortSignal));
    fireEvent.click(screen.getAllByRole("button", { name: "View photo" })[0]);
    expect(screen.getByRole("img", { name: "Intake photograph" }).getAttribute("src")).toBe("https://photos.invalid/image/running.jpg");
  });

  it("paginates queue jobs without overwriting the pipeline table filter", async () => {
    getQueueJobs.mockResolvedValue({ jobs: Array.from({ length: 51 }, (_, index) => ({ job_id: index, state: "waiting" })) });
    open("/report/pipeline?state=corpus&queue=intake&queue_state=waiting");
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" }).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", expect.objectContaining({ state: "waiting", offset: 50 }), expect.any(AbortSignal)));
    expect(screen.getByLabelText("Current URL").textContent).toContain("state=corpus");
    fireEvent.click(screen.getByRole("button", { name: "Waiting" }));
    fireEvent.click(screen.getByRole("option", { name: "Running" }));
    await waitFor(() => expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", expect.objectContaining({ state: "running", offset: 0 }), expect.any(AbortSignal)));
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import { getPipeline, getQueueJobs } from "../api.js";
import { screenFromLocation } from "../routes.js";
import PipelinePage from "./PipelinePage.jsx";
import QueueJobsPage from "./QueueJobsPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });

vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getPipeline: vi.fn(), getQueueJobs: vi.fn(),
}));
vi.mock("../components/QueuesPanel.jsx", () => ({
  default: () => null,
  useQueues: () => ({ data: { queues: { intake: { waiting: 2, running: 1 } } } }),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: () => null, ProjectName: () => null, UserName: () => null,
}));

const STATES = ["rejected_local", "described", "held", "released", "queued_fraud", "in_review", "cleared", "closed", "staged"];
const counts = { ...Object.fromEntries(STATES.map((state) => [state, state === "described" ? 6 : 0])), total: 6, corpus: 111672 };

function Harness() {
  const location = useLocation();
  const navigate = useNavigate();
  const page = screenFromLocation(location.pathname);
  return <>
    <output aria-label="Current URL">{location.pathname}{location.search}</output>
    <button onClick={() => navigate(-1)}>Browser back</button>
    {page === "intake-queue" ? <QueueJobsPage baseUrl="/api" live /> : (
      <PipelinePage key={page} baseUrl="/api" live recordsOnly={page === "pipeline-records"} />
    )}
  </>;
}

function open(url = "/fraud/report/pipeline") {
  return render(<MemoryRouter initialEntries={[url]}><Harness /></MemoryRouter>);
}

beforeEach(() => {
  vi.resetAllMocks();
  getPipeline.mockImplementation(async (_base, { state }) => ({
    counts, total: state ? 1 : 6,
    items: state ? [{ image_id: state, state, source_url: `https://photos.invalid/image/${state}.jpg` }] : [],
  }));
  getQueueJobs.mockResolvedValue({ jobs: [
    { job_id: 1, state: "running", source_url: "https://photos.invalid/image/running.jpg" },
    { job_id: 2, state: "waiting", source_url: "https://photos.invalid/image/waiting.jpg" },
  ] });
});
afterEach(cleanup);

describe("pipeline drilldowns", () => {
  it("links every status, including empty statuses, to its own filtered records URL", async () => {
    open();
    await screen.findByRole("link", { name: /Waiting for intake/ });
    for (const state of STATES) {
      expect(document.querySelector(`a[href="/fraud/report/pipeline/records?state=${state}"]`)).not.toBeNull();
    }
    expect(screen.getByRole("link", { name: /Corpus/ }).getAttribute("href")).toBe(
      "/fraud/report/pipeline/records?state=corpus",
    );
  });

  it("navigates to matching photographs and browser back returns to the report", async () => {
    open();
    fireEvent.click(await screen.findByRole("link", { name: /Described/ }));
    await screen.findByText("…/image/described.jpg");
    expect(screen.getByLabelText("Current URL").textContent).toBe("/fraud/report/pipeline/records?state=described");
    expect(screen.queryByText("The funnel, gate by gate")).toBeNull();
    expect(screen.getByRole("button", { name: "Described" })).toBeTruthy();
    expect(getPipeline).toHaveBeenLastCalledWith("/api", expect.objectContaining({ state: "described", offset: 0 }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    await screen.findByText("The funnel, gate by gate");
  });

  it("loads a bookmarked corpus filter and lets the status filter be changed or cleared", async () => {
    open("/fraud/report/pipeline/records?state=corpus&offset=50");
    await screen.findByText("…/image/corpus.jpg");
    expect(getPipeline).toHaveBeenLastCalledWith("/api", expect.objectContaining({ state: "corpus", offset: 50 }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Corpus" }));
    fireEvent.click(screen.getByRole("option", { name: "Held" }));
    await screen.findByText("…/image/held.jpg");
    expect(getPipeline).toHaveBeenLastCalledWith("/api", expect.objectContaining({ state: "held", offset: 0 }), expect.any(AbortSignal));
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(getPipeline).toHaveBeenLastCalledWith("/api", expect.objectContaining({ state: undefined, offset: 0 }), expect.any(AbortSignal)));
    expect(screen.getByLabelText("Current URL").textContent).toBe("/fraud/report/pipeline/records");
  });

  it("opens the active intake jobs behind the waiting count", async () => {
    open();
    fireEvent.click(await screen.findByRole("link", { name: /Waiting for intake/ }));
    await screen.findByText("…/image/running.jpg");
    expect(screen.getByText("…/image/waiting.jpg")).toBeTruthy();
    expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", { state: "active", offset: 0, limit: 51 }, expect.any(AbortSignal));
    fireEvent.click(screen.getAllByRole("button", { name: "View photo" })[0]);
    expect(screen.getByRole("img", { name: "Intake photograph" }).getAttribute("src")).toBe("https://photos.invalid/image/running.jpg");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByRole("button", { name: "Waiting and running" }));
    fireEvent.click(screen.getByRole("option", { name: "Waiting" }));
    await waitFor(() => expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", expect.objectContaining({ state: "waiting", offset: 0 }), expect.any(AbortSignal)));
  });

  it("keeps the queue filter while paging and starts at page one when it changes", async () => {
    getQueueJobs.mockResolvedValue({ jobs: Array.from({ length: 51 }, (_, index) => ({ job_id: index, state: "waiting" })) });
    open("/fraud/report/pipeline/intake?state=waiting");
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" }).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", expect.objectContaining({ state: "waiting", offset: 50 }), expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole("button", { name: "Waiting" }));
    fireEvent.click(screen.getByRole("option", { name: "Running" }));
    await waitFor(() => expect(getQueueJobs).toHaveBeenLastCalledWith("/api", "intake", expect.objectContaining({ state: "running", offset: 0 }), expect.any(AbortSignal)));
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { getLookalikeFill, startLookalikeFill } from "../api.js";
import LookalikeFill from "./LookalikeFill.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getLookalikeFill: vi.fn(), startLookalikeFill: vi.fn(),
}));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

const IDLE = {
  running: false, photos: 0, pairs: 0, error: "", by: "", started_at: null, finished_at: null,
  waiting: 22527,
  last_run: { scanned_to: "2026-11-07T10:20:45", finished_at: "2026-11-07T05:13:52", photos: 123031 },
};

describe("Find look-alikes on the Pipeline page", () => {
  it("says how many photos no run has read, and starts one on a press", async () => {
    getLookalikeFill.mockResolvedValue(IDLE);
    startLookalikeFill.mockResolvedValue({ ...IDLE, running: true, by: "soumya" });
    render(<LookalikeFill baseUrl="/api" poll={10} />);

    expect(await screen.findByText(/22,527 photos/)).toBeTruthy();
    expect(screen.getByText(/2026-11-07/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Find look-alikes/ }));

    await waitFor(() => expect(startLookalikeFill).toHaveBeenCalledWith("/api"));
    expect(await screen.findByText(/Running/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Find look-alikes/ }).disabled).toBe(true);
  });

  it("shows progress while running and the result once done", async () => {
    getLookalikeFill
      .mockResolvedValueOnce({ ...IDLE, running: true, photos: 1500, pairs: 90, started_at: "2026-11-26 15:00:00" })
      .mockResolvedValue({ ...IDLE, running: false, photos: 22527, pairs: 1400, waiting: 0,
        finished_at: "2026-11-26 15:04:00" });
    render(<LookalikeFill baseUrl="/api" poll={10} />);

    expect(await screen.findByText(/1,500 photos read, 90 pairs found/)).toBeTruthy();
    expect(await screen.findByText(/Last run read 22,527 photos and found 1,400 pairs/)).toBeTruthy();
    expect(screen.getByText(/Every embedded photo has been read/)).toBeTruthy();
  });

  it("says why a run failed", async () => {
    getLookalikeFill.mockResolvedValue({ ...IDLE, error: "pgvector is not installed" });
    render(<LookalikeFill baseUrl="/api" poll={10} />);
    expect(await screen.findByText(/pgvector is not installed/)).toBeTruthy();
  });
});

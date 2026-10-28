// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { startFeeder, stopFeeder } from "../api.js";
import QueuesPanel from "./QueuesPanel.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), startFeeder: vi.fn(), stopFeeder: vi.fn(),
}));

const intake = {
  waiting: 0, running: 0, failed: 0, switch: { enabled: true, source: "config-manager" }, worker: {},
};

function panel(sw) {
  const reload = vi.fn();
  const data = { feeder: { crm: { position: 42 } }, feeder_switch: sw, queues: { intake } };
  render(<QueuesPanel baseUrl="/api" queues={{ data, error: "", reload }} />);
  return reload;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

describe("the feeder's Start and Stop", () => {
  it("offers both starts while stopped, and starts from now without asking", async () => {
    startFeeder.mockResolvedValue({});
    const reload = panel({ enabled: false, changed_by: "", changed_at: null });
    expect(screen.getByText("Off: it has never been started, so nothing is read from the CRM")).toBeTruthy();
    expect(screen.getByText("Feeder: stopped at visit 42 of the CRM")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Start from now" }));

    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(startFeeder).toHaveBeenCalledWith("/api", { fromNow: true });
  });

  it("asks before catching up, and starts nothing when told no", () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    panel({ enabled: false, changed_by: "ops", changed_at: "2026-10-28 09:00:00" });

    fireEvent.click(screen.getByRole("button", { name: "Catch up from visit 42" }));

    expect(confirm.mock.calls[0][0]).toContain("since visit 42");
    expect(startFeeder).not.toHaveBeenCalled();
  });

  it("shows only Stop while on", async () => {
    stopFeeder.mockResolvedValue({});
    const reload = panel({ enabled: true, changed_by: "ops", changed_at: "2026-10-28 09:00:00" });
    expect(screen.queryByRole("button", { name: "Start from now" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    await waitFor(() => expect(reload).toHaveBeenCalled());
    expect(stopFeeder).toHaveBeenCalledWith("/api");
  });
});

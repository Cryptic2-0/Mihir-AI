// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";

import { getFloorReadings, getStageLadder } from "../api.js";
import StageDetectionPage from "./StageDetectionPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getFloorReadings: vi.fn(), getStageLadder: vi.fn(),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: () => null, ProjectName: () => null, SubjectLabel: () => null,
  UserName: ({ id }) => <span>{`employee ${id}`}</span>,
}));

function Harness() {
  const location = useLocation();
  return (
    <>
      <output aria-label="Current URL">{location.pathname}{location.search}</output>
      <StageDetectionPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
    </>
  );
}

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("Stage detection's filters live in the URL", () => {
  it("reads the stage, the IHB and the page from the URL, and writes the IHB back", async () => {
    getStageLadder.mockResolvedValue({ stages: [{ stage: "plinth" }], off_ladder: [] });
    getFloorReadings.mockResolvedValue({ items: [], total: 0 });
    render(
      <MemoryRouter initialEntries={["/report/stage?stage=plinth&dealer_id=2331&offset=25"]}>
        <Harness />
      </MemoryRouter>,
    );
    await waitFor(() => expect(getFloorReadings).toHaveBeenCalled());
    expect(getFloorReadings.mock.calls.at(-1)[1]).toMatchObject({ offset: 25, dealer_id: "2331", stage: "plinth" });

    fireEvent.change(screen.getByPlaceholderText("IHB number or name"), { target: { value: "99" } });
    await waitFor(() =>
      expect(screen.getByLabelText("Current URL").textContent).toBe("/report/stage?stage=plinth&dealer_id=99"));
  });
});

describe("Stage detection's toolbar", () => {
  it("keeps the stage filter in the Filters menu", async () => {
    getStageLadder.mockResolvedValue({ stages: [{ stage: "plinth" }], off_ladder: [] });
    getFloorReadings.mockResolvedValue({ items: [], total: 0 });
    render(
      <MemoryRouter initialEntries={["/report/stage"]}>
        <Harness />
      </MemoryRouter>,
    );
    const button = await screen.findByRole("button", { name: "Filters" });
    expect(screen.queryByText("All stages")).toBeNull();
    fireEvent.click(button);
    expect(screen.getByText("All stages")).toBeTruthy();
  });
});

describe("Stage detection names who filed each visit", () => {
  it("shows the reading's employee in a User column", async () => {
    getStageLadder.mockResolvedValue({ stages: [{ stage: "plinth" }], off_ladder: [] });
    getFloorReadings.mockResolvedValue({
      items: [{ image_id: "img-1", subject: "dh:14143680", headline_stage: "plinth", dealer_id: "233039047", post_user: "1394" }],
      total: 1,
    });
    render(
      <MemoryRouter initialEntries={["/report/stage"]}>
        <Harness />
      </MemoryRouter>,
    );
    expect(await screen.findByText("employee 1394")).toBeTruthy();
    expect(screen.getByText("User")).toBeTruthy();
  });
});

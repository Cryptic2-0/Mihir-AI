// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import {
  fileDecoyUpload,
  findRealDecoyEmployees,
  findRealDecoyIhbs,
  getDecoyEmployees,
  getDecoyIhbs,
  getDecoyUploads,
} from "../api.js";
import DecoyPage from "./DecoyPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  getDecoyUploads: vi.fn(), getDecoyIhbs: vi.fn(), getDecoyEmployees: vi.fn(),
  findRealDecoyIhbs: vi.fn(), findRealDecoyEmployees: vi.fn(), fileDecoyUpload: vi.fn(),
}));
vi.mock("../components/QueuesPanel.jsx", async (importOriginal) => ({
  ...await importOriginal(), useQueues: () => ({ data: null, error: "" }),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: () => null, ProjectName: () => null, UserName: () => null,
}));

const REAL_IHB = {
  dealer_id: "233120949", name: "Adeeb Anjum", latitude: 26.0906, longitude: 87.9386, location: "Purnia", visits: 50,
};
const REAL_EMPLOYEE = { post_user: "4014", name: "Deepak Kumar Yadav", visits: 764 };

beforeEach(() => {
  vi.resetAllMocks();
  getDecoyUploads.mockResolvedValue({ uploads: [], total: 0, pending: 0, enabled: true, saving: true });
  getDecoyIhbs.mockResolvedValue({
    ihbs: [{ id: 2, dealer_id: "999000001", name: "Decoy IHB 01 Reykjavik", latitude: 64.1466,
             longitude: -21.9426, location: "Reykjavik, Iceland (decoy)" }],
    max: 10,
  });
  getDecoyEmployees.mockResolvedValue({ employees: [{ id: 1, post_user: "9900001", name: "Decoy Employee 01" }], max: 10 });
  findRealDecoyIhbs.mockResolvedValue({ ihbs: [REAL_IHB], message: "" });
  findRealDecoyEmployees.mockResolvedValue({ employees: [REAL_EMPLOYEE], message: "" });
  fileDecoyUpload.mockResolvedValue({ message: "Filed." });
});
afterEach(cleanup);

/** The <select> that offers this option. */
function selectOffering(label) {
  return screen.getByRole("option", { name: label }).closest("select");
}

describe("filing a decoy as a real IHB and a real employee", () => {
  it("searches each out, then uploads with their real fields", async () => {
    render(<DecoyPage baseUrl="/api" live />);
    await screen.findByRole("option", { name: /Decoy IHB 01 Reykjavik/ });
    fireEvent.change(screen.getByPlaceholderText("https://…/image/…"), {
      target: { value: "https://photos.invalid/image/site.jpg" },
    });
    const upload = screen.getByRole("button", { name: "Upload" });

    fireEvent.change(selectOffering("A real employee from the CRM…"), { target: { value: "real" } });
    expect(upload.disabled).toBe(true);
    expect(screen.getByText("Search for the real employee, or choose another.")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("4049, or Sachin"), { target: { value: "deepak" } });
    fireEvent.click(await screen.findByRole("button", { name: "4014 · Deepak Kumar Yadav · 764 visits" }));
    expect(findRealDecoyEmployees).toHaveBeenCalledWith("/api", "deepak", expect.anything());

    fireEvent.change(selectOffering("A real IHB from the CRM…"), { target: { value: "real" } });
    expect(upload.disabled).toBe(true);
    fireEvent.change(screen.getByPlaceholderText("233154296, or a name"), { target: { value: "2331209" } });
    fireEvent.click(await screen.findByRole("button", { name: /^233120949 · Adeeb Anjum · Purnia/ }));

    // Both chosen: each shows as picked, with a way to change it, and Upload opens.
    expect(screen.getAllByRole("button", { name: "Change" })).toHaveLength(2);
    expect(upload.disabled).toBe(false);
    fireEvent.click(upload);

    await waitFor(() => expect(fileDecoyUpload).toHaveBeenCalledTimes(1));
    expect(fileDecoyUpload.mock.calls[0][1]).toMatchObject({
      url: "https://photos.invalid/image/site.jpg",
      dealer_id: "233120949",
      latitude: 26.0906,
      longitude: 87.9386,
      location: "Purnia",
      post_user: "4014",
    });
  });

  it("still files as a decoy one when one of the ten is chosen", async () => {
    render(<DecoyPage baseUrl="/api" live />);
    await screen.findByRole("option", { name: /Decoy Employee 01/ });
    fireEvent.change(screen.getByPlaceholderText("https://…/image/…"), {
      target: { value: "https://photos.invalid/image/site.jpg" },
    });
    fireEvent.change(selectOffering("A real employee from the CRM…"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(fileDecoyUpload).toHaveBeenCalledTimes(1));
    expect(fileDecoyUpload.mock.calls[0][1]).toMatchObject({ post_user: "9900001" });
    expect(findRealDecoyEmployees).not.toHaveBeenCalled();
  });
});

// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import {
  fileDecoyIntoCrm,
  findRealDecoyEmployees,
  findRealDecoyIhbs,
  getDecoyCrmUploads,
  getDecoyEmployees,
  getDecoyIhbs,
} from "../api.js";
import DecoyPage from "./DecoyPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  getDecoyCrmUploads: vi.fn(), getDecoyIhbs: vi.fn(), getDecoyEmployees: vi.fn(),
  findRealDecoyIhbs: vi.fn(), findRealDecoyEmployees: vi.fn(), fileDecoyIntoCrm: vi.fn(),
}));
vi.mock("../components/QueuesPanel.jsx", async (importOriginal) => ({
  ...await importOriginal(), useQueues: () => ({ data: null, error: "" }),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: ({ id }) => id, ProjectName: () => null, UserName: ({ id }) => id,
}));

const REAL_IHB = {
  dealer_id: "233120949", name: "Adeeb Anjum", latitude: 26.0906, longitude: 87.9386, location: "Purnia", visits: 50,
};
const REAL_EMPLOYEE = { post_user: "4014", name: "Deepak Kumar Yadav", visits: 764 };
const PHOTO = new File([new Uint8Array([255, 216, 255])], "site.jpg", { type: "image/jpeg" });

beforeEach(() => {
  vi.resetAllMocks();
  getDecoyCrmUploads.mockResolvedValue({ uploads: [], total: 0, enabled: true });
  getDecoyIhbs.mockResolvedValue({
    ihbs: [{ id: 2, dealer_id: "233154296", name: "Vijay Sharma", latitude: 22.57, longitude: 88.36, location: "Salt Lake" }],
    max: 10,
  });
  getDecoyEmployees.mockResolvedValue({ employees: [{ id: 1, post_user: "4049", name: "Sachin Kumar" }], max: 10 });
  findRealDecoyIhbs.mockResolvedValue({ ihbs: [REAL_IHB], message: "" });
  findRealDecoyEmployees.mockResolvedValue({ employees: [REAL_EMPLOYEE], message: "" });
  fileDecoyIntoCrm.mockResolvedValue({ message: "Filed into the CRM as visit 14111209." });
});
afterEach(cleanup);

/** The <select> that offers this option. */
function selectOffering(label) {
  return screen.getByRole("option", { name: label }).closest("select");
}

function choosePhoto(container) {
  fireEvent.change(container.querySelector('input[type="file"]'), { target: { files: [PHOTO] } });
}

describe("filing a decoy into the CRM", () => {
  it("files the photo as a real IHB's visit by a real employee", async () => {
    const { container } = render(<DecoyPage baseUrl="/api" live />);
    await screen.findByRole("option", { name: /Vijay Sharma/ });
    const upload = screen.getByRole("button", { name: "Upload" });
    expect(upload.disabled).toBe(true);
    expect(screen.getByText("Choose the photo.")).toBeTruthy();

    choosePhoto(container);
    expect(screen.getByText("Choose the employee who filed it.")).toBeTruthy();

    fireEvent.change(selectOffering("A real employee from the CRM…"), { target: { value: "real" } });
    fireEvent.change(screen.getByPlaceholderText("4049, or Sachin"), { target: { value: "deepak" } });
    fireEvent.click(await screen.findByRole("button", { name: "4014 · Deepak Kumar Yadav · 764 visits" }));
    expect(findRealDecoyEmployees).toHaveBeenCalledWith("/api", "deepak", expect.anything());
    expect(upload.disabled).toBe(true);

    fireEvent.change(selectOffering("A real IHB from the CRM…"), { target: { value: "real" } });
    fireEvent.change(screen.getByPlaceholderText("233154296, or a name"), { target: { value: "2331209" } });
    fireEvent.click(await screen.findByRole("button", { name: /^233120949 · Adeeb Anjum · Purnia/ }));

    expect(screen.getAllByRole("button", { name: "Change" })).toHaveLength(2);
    expect(upload.disabled).toBe(false);
    fireEvent.click(upload);

    await waitFor(() => expect(fileDecoyIntoCrm).toHaveBeenCalledTimes(1));
    expect(fileDecoyIntoCrm.mock.calls[0][1]).toMatchObject({
      file: PHOTO,
      dealer_id: "233120949",
      latitude: 26.0906,
      longitude: 87.9386,
      location: "Purnia",
      post_user: "4014",
    });
    expect(await screen.findByText("Filed into the CRM as visit 14111209.")).toBeTruthy();
  });

  it("files under a saved IHB by a saved employee", async () => {
    const { container } = render(<DecoyPage baseUrl="/api" live />);
    await screen.findByRole("option", { name: /Sachin Kumar/ });
    choosePhoto(container);
    fireEvent.change(selectOffering("A real employee from the CRM…"), { target: { value: "1" } });
    fireEvent.change(selectOffering("A real IHB from the CRM…"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(fileDecoyIntoCrm).toHaveBeenCalledTimes(1));
    expect(fileDecoyIntoCrm.mock.calls[0][1]).toMatchObject({ post_user: "4049", dealer_id: "233154296" });
    expect(findRealDecoyEmployees).not.toHaveBeenCalled();
  });

  it("lists each filed visit with where it is in the queues", async () => {
    getDecoyCrmUploads.mockResolvedValue({
      total: 2,
      enabled: true,
      uploads: [
        { id: 2, crm_dh_id: 14111210, dealer_id: "233120949", post_user: "4014", visit_date: "2026-10-27",
          latitude: 26.09, longitude: 87.94, photo_url: "https://api.example/api/v1/decoy/crm/2/photo",
          filed_at: "2026-10-27 17:00:00", queue: null },
        { id: 1, crm_dh_id: 14111209, dealer_id: "233120949", post_user: "4014", visit_date: "2026-10-27",
          latitude: 26.09, longitude: 87.94, photo_url: "https://api.example/api/v1/decoy/crm/1/photo",
          filed_at: "2026-10-27 16:55:00", queue: { step: "intake", state: "done", outcome: "held" } },
      ],
    });
    render(<DecoyPage baseUrl="/api" live />);

    expect(await screen.findByText("waiting for the feeder")).toBeTruthy();
    expect(screen.getByText("intake: done")).toBeTruthy();
    expect(screen.getByText("refused at intake")).toBeTruthy();
  });
});

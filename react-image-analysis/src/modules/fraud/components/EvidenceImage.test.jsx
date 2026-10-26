// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { currentToken } from "@/context/AuthContext";
import EvidenceImage, { EvidenceImageProvider, isApiEvidenceUrl } from "./EvidenceImage.jsx";

vi.mock("@/context/AuthContext", () => ({ currentToken: vi.fn() }));

const NativeURL = URL;
const createObjectURL = vi.fn();
const revokeObjectURL = vi.fn();
const fetchMock = vi.fn();

beforeEach(() => {
  vi.resetAllMocks();
  currentToken.mockReturnValue("cas-token");
  createObjectURL.mockReturnValue("blob:protected-photo");
  vi.stubGlobal("URL", class extends NativeURL {
    static createObjectURL = createObjectURL;
    static revokeObjectURL = revokeObjectURL;
  });
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockResolvedValue({ ok: true, blob: async () => new Blob(["photo"], { type: "image/jpeg" }) });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("authenticated evidence", () => {
  it("loads API bytes with a bearer header and displays only the resulting blob", async () => {
    const { unmount } = render(<EvidenceImage src="/fraud-api/api/v1/intake/photo-id/photo" alt="Evidence" />);
    expect(screen.getByAltText("Evidence").hasAttribute("src")).toBe(false);
    await waitFor(() => expect(screen.getByAltText("Evidence").getAttribute("src")).toBe("blob:protected-photo"));
    expect(fetchMock).toHaveBeenCalledWith("/fraud-api/api/v1/intake/photo-id/photo", expect.objectContaining({
      headers: { Authorization: "Bearer cas-token" }, redirect: "error", credentials: "omit", cache: "no-store",
    }));
    unmount();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:protected-photo");
  });

  it("resolves decoy identifiers using the configured API base", async () => {
    render(<EvidenceImageProvider baseUrl="https://api.example.invalid/service">
      <EvidenceImage src="decoy://12" alt="Decoy" />
    </EvidenceImageProvider>);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(fetchMock.mock.calls[0][0]).toBe("https://api.example.invalid/service/api/v1/decoy/uploads/12/photo");
  });

  it.each([
    "https://photos.example.invalid/site.jpg",
    "https://evil.example.invalid/fraud-api/api/v1/intake/id/photo",
    "/fraud-api/api/v1-other/intake/id/photo",
    "blob:already-local",
  ])("keeps public/non-API source %s free of bearer requests", (src) => {
    render(<EvidenceImage src={src} alt="Public photo" />);
    expect(screen.getByAltText("Public photo").getAttribute("src")).toBe(src);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(currentToken).not.toHaveBeenCalled();
  });

  it("matches API origin and complete path boundary", () => {
    const base = "https://api.example.invalid/service";
    expect(isApiEvidenceUrl(`${base}/api/v1/intake/id/photo`, base)).toBe(true);
    expect(isApiEvidenceUrl("https://api.example.invalid.evil/service/api/v1/photo", base)).toBe(false);
    expect(isApiEvidenceUrl(`${base}/api/v10/photo`, base)).toBe(false);
    expect(isApiEvidenceUrl("https://user@api.example.invalid/service/api/v1/photo", base)).toBe(false);
  });

  it("aborts pending fetches and never creates a blob after unmount", async () => {
    let finish;
    fetchMock.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const { unmount } = render(<EvidenceImage src="/fraud-api/api/v1/decoy/uploads/1/photo" alt="Evidence" />);
    const signal = fetchMock.mock.calls[0][1].signal;
    unmount();
    expect(signal.aborted).toBe(true);
    finish({ ok: true, blob: async () => new Blob(["photo"]) });
    await Promise.resolve();
    await Promise.resolve();
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("removes the previous photo immediately when the requested evidence changes", async () => {
    const { rerender } = render(<EvidenceImage src="/fraud-api/api/v1/intake/1/photo" alt="Evidence" />);
    await waitFor(() => expect(screen.getByAltText("Evidence").getAttribute("src")).toBe("blob:protected-photo"));
    fetchMock.mockReturnValue(new Promise(() => {}));
    rerender(<EvidenceImage src="/fraud-api/api/v1/intake/2/photo" alt="Evidence" />);
    expect(screen.getByAltText("Evidence").hasAttribute("src")).toBe(false);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:protected-photo");
  });

  it("does not fall back to an unauthenticated image request on access failure", async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 401 });
    render(<EvidenceImage src="/fraud-api/api/v1/intake/1/photo" alt="Evidence" />);
    await waitFor(() => expect(screen.getByRole("img", { name: "Evidence" }).tagName).toBe("SPAN"));
    expect(createObjectURL).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not request protected bytes without a session", async () => {
    currentToken.mockReturnValue(null);
    render(<EvidenceImage src="/fraud-api/api/v1/intake/1/photo" alt="Evidence" />);
    await waitFor(() => expect(screen.getByRole("img", { name: "Evidence" }).tagName).toBe("SPAN"));
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

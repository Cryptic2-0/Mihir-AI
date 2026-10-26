import { beforeEach, describe, expect, it, vi } from "vitest";
import { decideReview, getReviewItem, getWorkflow } from "../api.js";
import { decideWorkflowPhotoReview } from "./workflowReview.js";

vi.mock("../api.js", () => ({
  decideReview: vi.fn(), getReviewItem: vi.fn(), getWorkflow: vi.fn(),
}));

const input = {
  baseUrl: "/fraud-api", imageId: "photo-id", subject: "visit:1",
  approved: true, note: "  Reviewed against the visit record.  ",
};
const row = { image_id: "photo-id", subject: "visit:1", decision: null };

beforeEach(() => {
  vi.resetAllMocks();
  getReviewItem.mockResolvedValueOnce(row).mockResolvedValue({ ...row, decision: true });
  decideReview.mockResolvedValue({ ...row, decision: true });
  getWorkflow.mockResolvedValue({ image_id: "photo-id", subject: "visit:1", reached: 3 });
});

describe("workflow photo decision", () => {
  it.each([true, false])("records decision %s and waits for authoritative review/workflow reads", async (approved) => {
    getReviewItem.mockReset().mockResolvedValueOnce(row).mockResolvedValue({ ...row, decision: approved });
    const result = await decideWorkflowPhotoReview({ ...input, approved });
    expect(decideReview).toHaveBeenCalledWith("/fraud-api", "photo-id", {
      approved, subject: "visit:1", note: "Reviewed against the visit record.",
    });
    expect(getReviewItem).toHaveBeenNthCalledWith(2, "/fraud-api", "photo-id", undefined, "visit:1");
    expect(getWorkflow).toHaveBeenCalledWith("/fraud-api", "photo-id", { refresh: true, subject: "visit:1" });
    expect(getReviewItem.mock.invocationCallOrder[1]).toBeGreaterThan(decideReview.mock.invocationCallOrder[0]);
    expect(result.review.decision).toBe(approved);
  });

  it("requires an entered explanation without any request", async () => {
    await expect(decideWorkflowPhotoReview({ ...input, note: " \n " })).rejects.toThrow("Enter a reason");
    expect(getReviewItem).not.toHaveBeenCalled();
    expect(decideReview).not.toHaveBeenCalled();
  });

  it("does not decide without a saved photo id", async () => {
    await expect(decideWorkflowPhotoReview({ ...input, imageId: "" })).rejects.toThrow("No saved photograph");
    expect(getReviewItem).not.toHaveBeenCalled();
  });

  it("does not fall back to pair approval when no review exists", async () => {
    getReviewItem.mockReset().mockRejectedValue(new Error("Review not found"));
    await expect(decideWorkflowPhotoReview(input)).rejects.toThrow("Review not found");
    expect(decideReview).not.toHaveBeenCalled();
    expect(getWorkflow).not.toHaveBeenCalled();
  });

  it.each([
    [{ ...row, image_id: "other" }, "photograph"],
    [{ ...row, subject: "visit:other" }, "visit"],
    [{ ...row, decision: false }, "already been reviewed"],
  ])("refuses a mismatched or completed review", async (saved, reason) => {
    getReviewItem.mockReset().mockResolvedValue(saved);
    await expect(decideWorkflowPhotoReview(input)).rejects.toThrow(reason);
    expect(decideReview).not.toHaveBeenCalled();
  });

  it("rejects a failed write before refreshing or advancing", async () => {
    decideReview.mockRejectedValue(new Error("Database unavailable"));
    await expect(decideWorkflowPhotoReview(input)).rejects.toThrow("Database unavailable");
    expect(getReviewItem).toHaveBeenCalledTimes(1);
    expect(getWorkflow).not.toHaveBeenCalled();
  });

  it("does not confirm a decision until the saved row agrees", async () => {
    getReviewItem.mockReset().mockResolvedValue(row);
    await expect(decideWorkflowPhotoReview(input)).rejects.toThrow("could not be confirmed");
    expect(getWorkflow).not.toHaveBeenCalled();
  });

  it("does not advance when authoritative refresh fails after a write", async () => {
    getWorkflow.mockRejectedValue(new Error("Refresh unavailable"));
    await expect(decideWorkflowPhotoReview(input)).rejects.toThrow("Refresh unavailable");
    expect(decideReview).toHaveBeenCalledTimes(1);
  });
});

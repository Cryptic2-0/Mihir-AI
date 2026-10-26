import { decideReview, getReviewItem, getWorkflow } from "../api.js";

/** Record a photo decision and read it back before the animation may continue. */
export async function decideWorkflowPhotoReview({ baseUrl, imageId, subject = "", approved, note }) {
  const explanation = String(note || "").trim();
  if (!explanation) throw new Error("Enter a reason for the review decision.");
  if (!imageId) throw new Error("No saved photograph is available for review.");

  const pending = await getReviewItem(baseUrl, imageId, undefined, subject);
  if (pending?.image_id !== imageId) throw new Error("The review does not match this photograph.");
  const reviewSubject = pending.subject ?? subject;
  if (reviewSubject !== subject) throw new Error("The review does not match this visit.");
  if (pending.decision !== null && pending.decision !== undefined) {
    throw new Error("This photograph has already been reviewed. Refresh to see the saved decision.");
  }
  await decideReview(baseUrl, imageId, { approved, note: explanation, subject: reviewSubject });
  const review = await getReviewItem(baseUrl, imageId, undefined, reviewSubject);
  if (review?.image_id !== imageId || (review.subject ?? reviewSubject) !== reviewSubject
      || review.decision !== approved) {
    throw new Error("The saved review could not be confirmed. Refresh before continuing.");
  }
  const flow = await getWorkflow(baseUrl, imageId, { refresh: true, subject: reviewSubject });
  if (flow?.image_id !== imageId) throw new Error("The refreshed workflow does not match this photograph.");
  if ((flow.subject ?? "") !== reviewSubject) throw new Error("The refreshed workflow does not match this visit.");
  return { review, flow };
}

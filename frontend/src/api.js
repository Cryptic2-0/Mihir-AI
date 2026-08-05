export const API_BASE = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000/api/v1";

/**
 * Call the image API and return the parsed JSON.
 *
 * FastAPI reports every failure as `{"detail": ...}`, so that field is what
 * gets surfaced verbatim — it is the part that tells the user *why* (wrong
 * content type, over the size or resolution cap, unsafe image_id, or a 502
 * from Gemini/Pinecone).
 */
async function send(path, init) {
  let response;
  try {
    response = await fetch(API_BASE + path, init);
  } catch {
    // fetch only rejects on transport failure, and by far the likeliest cause
    // is that nothing is listening — say so instead of "Failed to fetch".
    throw new Error(`Could not reach the API at ${API_BASE} — is the server running?`);
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null; // empty body, or an HTML error page from a proxy
  }

  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : detail
          ? JSON.stringify(detail) // 422s arrive as an array of field errors
          : `Request failed (${response.status})`
    );
  }
  return data;
}

export function postForm(path, body) {
  return send(path, { method: "POST", body });
}

export function getJson(path) {
  return send(path, { method: "GET" });
}

export function sendDelete(path) {
  return send(path, { method: "DELETE" });
}

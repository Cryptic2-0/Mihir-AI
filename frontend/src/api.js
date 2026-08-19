/**
 * The API, as this app calls it.
 *
 * The base URL is editable in the header, so it is a parameter of every call
 * rather than a module constant: a reviewer pointing the screen at a staging
 * box should not have to rebuild anything.
 */
export const DEFAULT_BASE = import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000";

/** `base` with any trailing slash and any trailing /api/v1 removed. */
export function normaliseBase(base) {
  return String(base || "")
    .trim()
    .replace(/\/+$/, "")
    .replace(/\/api\/v1$/, "");
}

function v1(base, path) {
  return `${normaliseBase(base)}/api/v1${path}`;
}

/**
 * Call the API and return the parsed JSON.
 *
 * FastAPI reports every failure as `{"detail": ...}`, so that field is what
 * gets surfaced verbatim — it is the part that tells the reviewer *why* (a
 * malformed date, a link over the size cap, no visit database configured, or a
 * 502 from Gemini/Pinecone).
 */
async function send(url, init) {
  let response;
  try {
    response = await fetch(url, init);
  } catch {
    // fetch only rejects on transport failure, and by far the likeliest cause
    // is that nothing is listening — say so instead of "Failed to fetch".
    throw new Error(`Could not reach the API at ${url} — is the server running?`);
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

function form(fields) {
  const body = new FormData();
  for (const [key, value] of Object.entries(fields)) {
    if (value === undefined || value === null) continue;
    body.append(key, typeof value === "boolean" ? String(value) : value);
  }
  return body;
}

function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === "") continue;
    search.append(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

// --- what the header's connection pill asks -----------------------------------

export function getStats(base, signal) {
  return send(v1(base, "/stats"), { method: "GET", signal });
}

// --- Ingest -------------------------------------------------------------------

/**
 * How many links match a window, and what running it would cost.
 *
 * Pass `index: true` to price a check that also writes each image into the corpus
 * — two readings per image rather than one. Priced by the server so the number
 * shown before the button and the ceiling enforced after it are the same
 * arithmetic.
 */
export function getDbLinks(base, params, signal) {
  return send(v1(base, `/main/db/links${query(params)}`), { method: "GET", signal });
}

/** Ingest straight from the visit database. `dry_run` prices it instead. */
export function runDbIngest(base, fields) {
  return send(v1(base, "/main/db/ingest"), { method: "POST", body: form(fields) });
}

/** Ingest one link, or several. */
export function runIngest(base, fields) {
  return send(v1(base, "/main/ingest"), { method: "POST", body: form(fields) });
}

export function getUrls(base, params, signal) {
  return send(v1(base, `/main/urls${query(params)}`), { method: "GET", signal });
}

// --- Match --------------------------------------------------------------------

export function runMatch(base, fields) {
  return send(v1(base, "/main/match"), { method: "POST", body: form(fields) });
}

/**
 * Check a window of visit links against the corpus. Nothing is indexed.
 *
 * The batch form of `runMatch`, and the Ingest check screen's one call. Takes the
 * same window fields as `runDbIngest` — deliberately, because the screen takes
 * the same input as Ingest — and answers with one row per link plus the
 * `match_ids` the Fraud results screen scopes itself to.
 */
export function runDbCheck(base, fields) {
  return send(v1(base, "/main/db/check"), { method: "POST", body: form(fields) });
}

export function getMatches(base, params, signal) {
  return send(v1(base, `/main/matches${query(params)}`), { method: "GET", signal });
}

// --- Corpus -------------------------------------------------------------------

export function getCorpus(base, signal) {
  return send(v1(base, "/main/corpus"), { method: "GET", signal });
}

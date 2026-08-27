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
  } catch (exc) {
    // A cancelled request is not a dead server, and telling them apart is the
    // whole reason this catch inspects what it caught.
    //
    // Every screen here cancels its own in-flight request when the inputs
    // change or the screen goes away, and every one of them guards its error
    // handler with `exc.name !== "AbortError"`. That guard could never fire
    // while this block threw a *fresh* Error for anything at all: the abort was
    // rewritten into a transport failure before the caller ever saw it, so a
    // request the screen itself had just cancelled came back as "the server is
    // not running" — on a screen whose very next poll succeeded, over a server
    // answering every other request on the page. Re-thrown as it is, so those
    // guards work as written.
    if (exc?.name === "AbortError" || init?.signal?.aborted) throw exc;
    // Otherwise fetch only rejects on transport failure, and by far the
    // likeliest cause is that nothing is listening — say so instead of
    // "Failed to fetch".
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

// --- Area search --------------------------------------------------------------

/**
 * The closest indexed selfies within a radius of one dealer.
 *
 * Takes a place rather than a photograph. Two phases, and only the second spends:
 *
 * Without `embed_missing`, every vector it compares was paid for at ingestion and
 * is read back out of the local mirror, so the call makes no request to Gemini at
 * all. What it costs is two unindexed scans of `dealerhistory`, which is what
 * `timings_ms` on the answer reports. The answer also carries `need_embed` and
 * `estimated_cost_usd` — how many links in the circle have no vector, and what
 * deriving them would cost — and sets `planned` when there are any.
 *
 * With `embed_missing: true`, it fully ingests those links first — image vector,
 * vision probe and scene record, $0.002828 each — under the `max_cost` ceiling,
 * then ranks the lot. That is the call that spends money, and it is why the count
 * comes back first: a median dealer has about 17 links inside 200 m, but the
 * busiest have thousands, which is a ten-dollar press.
 *
 * `concurrency` (1–8, default 1) is how many of them are ingested at once — the
 * one batch in this service that offers lanes, because each image is an S3
 * download before it is a model call. The ceiling is unaffected, with one caveat
 * running the other way: it has to hold every lane's worst case at the same time,
 * so a `max_cost` under `concurrency × $0.0119` finishes fewer images than one
 * lane would. The answer echoes the `concurrency` that actually ran.
 *
 * `sort_by` is `score`, `distance`, `recent` or `oldest`, and it is what decides
 * which rows `top_k` keeps rather than only how they are stacked — so a different
 * order is a different request, and the answer echoes the one it used.
 */
export function runAreaSearch(base, fields) {
  return send(v1(base, "/area/search"), { method: "POST", body: form(fields) });
}

/**
 * The dealer's own photographs, to choose which one the area is compared against.
 *
 * A lookup rather than a search: one unindexed scan of `dealerhistory` for this
 * dealer's rows, then two local queries for what the corpus holds of them. It
 * embeds nothing, ranks nothing and fetches no photograph — the links come back
 * and the browser loads them from S3, which is where they live.
 *
 * `indexed: false` on an option is a choice, not a disabled one: sending that link
 * as `reference_url` puts it at the head of what the search would ingest, priced
 * before anything is spent.
 */
export function getAreaReferences(base, dealerId, limit = 100, signal) {
  const query = new URLSearchParams({ dealer_id: dealerId, limit: String(limit) });
  return send(`${v1(base, "/area/references")}?${query}`, { signal });
}

/**
 * What a dealer can be — Dealer, Mason/Contractor, IHB Owner — commonest first.
 *
 * The first of the two dropdowns the area screen starts from: a reviewer thinks
 * "the masons round here", and a screen that only took a dealer number was the
 * answer to a question they had no way to ask.
 *
 * This is `account_type_tbl`, the dealer's *kind*, not `dealer_master.dealer_type`,
 * which holds the account's standing — Active, Dormant, Rejected. One indexed
 * join, about half a second.
 *
 * `dealers` on each type counts the whole master, not the searchable list: it is
 * always larger, usually by a lot, than what `getDealersOfType` returns for it.
 */
export function getDealerTypes(base, signal) {
  return send(v1(base, "/area/dealer-types"), { signal });
}

/**
 * The dealers of one type that have a photograph worth searching.
 *
 * The second dropdown. Only dealers `dealerhistory` holds a selfie for, at or
 * after the server's `DB_MIN_DATE`, come back — the master holds 350,000 IHB
 * Owners alone, and offering one with no visits means the screen suggests a
 * choice the search then refuses.
 *
 * That filter is an indexed lookup per candidate and `limit` is what bounds it,
 * so a narrowed list is fast and only a type whose dealers mostly have no visits
 * pays for the whole type. `q` is a prefix of the dealer number or code, or any
 * part of the name, and is what makes a type of several thousand usable.
 */
export function getDealersOfType(base, accountTypeId, q = "", limit = 200, signal) {
  const query = new URLSearchParams({
    account_type_id: String(accountTypeId),
    limit: String(limit),
  });
  if (q) query.set("q", q);
  return send(`${v1(base, "/area/dealers")}?${query}`, { signal });
}

// --- Side by side: the saved verdicts -----------------------------------------

/**
 * Judge two photographs against **each other**, and keep the answer.
 *
 * The one call in this app that compares two pictures rather than a picture
 * against a corpus. Every other number on the Side by side screen is a similarity
 * to the *reference* — and two numbers against a third picture say nothing about
 * each other, which is why that screen could not answer its own question.
 *
 * ─── Three layers, and only the third spends ─────────────────────────────────
 *
 *   1. a free local look at the two files — blur, exposure, size
 *   2. the cosine between the two stored readings, and three fixed thresholds
 *   3. one model call over both pictures and everything the first two hold: the
 *      two 55-field questionnaires, both `dealerhistory` rows including whether a
 *      CRM reviewer already rejected the selfie, the account's master row, and
 *      the nearest few other photographs the corpus holds with their own readings
 *      and their own similarity
 *
 * **The percentage is no longer the verdict.** It is one of the things the model
 * was given, and `verdict` is what the model concluded — `decided_by` says which
 * layer produced it. What the three thresholds would have said is on `band`, kept
 * on every row so the two can be set against each other.
 *
 * `judgement` is the third layer's whole answer: the quality assessment, the
 * construction stage, the floor level where the evidence supports one, the
 * confidence and the visual indicators behind it, the safety and site-activity
 * readings, and the fraud determination with its reasons. `judgement.answered`
 * false means it did not run — switched off, refused by the ceiling, or
 * unreachable — and `unavailable` says which; the comparison is still valid,
 * decided by the bars. `judgement.gaps` lists what the model could *not* see, and
 * it matters: `no_evidence` reached without the visit table is a weaker finding
 * than one reached with it.
 *
 * That call costs about $0.0025, because both photographs are re-billed as input
 * to it. Send `judge: false` to skip it for one press — the same cosine, the same
 * three bars, nothing spent.
 *
 * `not_comparable` is **not** a low score: it means one of the two has never been
 * added and there is no reading of it, and `reasons` says which.
 *
 * A pair is one row. The key hashes the two links sorted, so the same two
 * photographs in the opposite slots are the same comparison, and saving twice
 * updates rather than duplicating — and re-judges, which is worth doing when the
 * corpus around the pair has grown.
 */
export function runCompare(base, fields) {
  return send(v1(base, "/compare"), { method: "POST", body: form(fields) });
}

/**
 * The saved verdicts, newest first — what the Verdict screen reads.
 *
 * Newest first is the opposite of the other logs, and deliberate: this is a
 * worklist, so the row you want is the one you just saved. `mix` and `fraud_mix`
 * count every saved row rather than this page, so the headers do not move as you
 * page.
 *
 * Four filters and they AND together: `verdict` (is it the same photograph),
 * `fraud` (is the record dishonest — the one anybody actually opens this screen
 * for), `stage`, and `dealer_id`. A row `fraud_mix` counts under `unknown` was
 * never judged, which is not the same as `no_evidence`.
 *
 * `saving: false` means no record database is configured — comparisons still
 * work, they are simply not kept, and the screen says so rather than showing an
 * empty list that looks like "nothing found".
 */
export function getVerdicts(base, params, signal) {
  return send(v1(base, `/compare${query(params)}`), { method: "GET", signal });
}

/** Take one verdict off the list. Re-comparing a pair updates it; this removes it. */
export function deleteVerdict(base, comparisonId) {
  return send(v1(base, `/compare/${encodeURIComponent(comparisonId)}`), {
    method: "DELETE",
  });
}

/**
 * A reviewer's own tick or cross on a saved verdict.
 *
 * Kept apart from `verdict` on the same row: that is what the pipeline
 * concluded and is recomputed on every re-check, this is what a person
 * decided about it. Pressing the same side twice just re-records it with a
 * fresh `approved_at` — the server upserts on `comparison_id`.
 */
export function setApproval(base, comparisonId, approved, reviewer) {
  return send(v1(base, `/compare/${encodeURIComponent(comparisonId)}/approve`), {
    method: "POST",
    body: form({ approved, reviewer }),
  });
}

/** Take the tick or cross off a verdict, back to undecided. */
export function clearApproval(base, comparisonId) {
  return send(v1(base, `/compare/${encodeURIComponent(comparisonId)}/approve`), {
    method: "DELETE",
  });
}

// --- The auto watcher ---------------------------------------------------------
//
// The one part of this service that runs without anybody watching it. It polls
// the CRM's own table for new visit photographs and puts each one through
// exactly what Side by side does by hand — the circle around it, an ingest of
// whatever is missing from that circle, a comparison against each neighbour and
// a model verdict on each pair.
//
// Which means these four calls are the only ones here that can start something
// that keeps spending after the request returns. `getWatcherStatus` carries the
// ceilings for that reason: a screen can show what leaving it on will cost
// before anybody starts one.

/**
 * Start watching. Idempotent — starting one that is already running does nothing.
 *
 * From the moment this returns, every visit photograph filed in the CRM is
 * picked up within one poll and processed. **It spends without asking again**,
 * which is what the ceilings on the response are for: `max_cost_per_upload`
 * bounds one upload's whole pipeline and `max_neighbours` bounds how many model
 * verdicts one upload can turn into. Nothing is spent until an upload arrives.
 *
 * `from_start` walks the whole table from the beginning instead of watching from
 * now on. Think before sending it: the table holds millions of rows and each one
 * with a photograph is a circle to fill in and judge.
 */
export function startWatcher(base, fields) {
  return send(v1(base, "/auto/start"), { method: "POST", body: form(fields || {}) });
}

/**
 * Stop watching, letting the upload in flight finish first.
 *
 * Not a cancel: an upload halfway through has already paid for its embeddings,
 * and stopping between those and the verdicts would spend the money and record
 * nothing. Everything already found stays saved.
 */
export function stopWatcher(base) {
  return send(v1(base, "/auto/stop"), { method: "POST" });
}

/**
 * What the watcher is doing right now, and what it would cost to leave it on.
 *
 * Free and safe to poll — it reads process state and settings, touches no
 * database and calls nothing. `doing` is a sentence for the screen; `judging`
 * false means the fixed bars are deciding and no model is being asked.
 */
export function getWatcherStatus(base, signal) {
  return send(v1(base, "/auto/status"), { method: "GET", signal });
}

/**
 * What became of each upload the watcher picked up, newest first.
 *
 * One row per **upload**, not per verdict — the verdicts are ordinary saved
 * comparisons and `comparison_ids` is the join to them, which is what lets the
 * same finding appear on the Verdict screen beside the hand-made ones.
 *
 * `since` is how a screen scopes itself to one watching session: the watcher is
 * continuous, so "this session's results" is a time span, and the span starts at
 * the `started_at` that starting it returned.
 *
 * A `no_circle` row is neither a failure nor a finding — the visit had no GPS
 * fix, or nothing else is filed near it. It is on the list because an upload
 * that could not be checked has to be distinguishable from one never seen.
 */
export function getWatcherRuns(base, params, signal) {
  return send(v1(base, `/auto/runs${query(params)}`), { method: "GET", signal });
}

// --- Corpus -------------------------------------------------------------------

export function getCorpus(base, signal) {
  return send(v1(base, "/main/corpus"), { method: "GET", signal });
}

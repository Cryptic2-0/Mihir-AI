import { currentToken, currentUser } from "@/context/AuthContext";

/** Who is deciding: the console user signed in, so a decision says who made it. */
function signedInReviewer() {
  const user = currentUser();
  return String(user?.name || user?.username || "").trim();
}

/**
 * The API, as this app calls it.
 *
 * The base URL is editable in the header, so it is a parameter of every call
 * rather than a module constant: a reviewer pointing the screen at a staging
 * box should not have to rebuild anything.
 */
export const DEFAULT_BASE = import.meta.env.VITE_FRAUD_API_BASE_URL || "/fraud-api";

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
 * 502 from Gemini).
 */
async function send(url, init) {
  let response;
  try {
    const headers = new Headers(init?.headers);
    const token = currentToken();
    if (token) headers.set("Authorization", "Bearer " + token);
    response = await fetch(url, { ...init, headers });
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
    const error = new Error(
      typeof detail === "string"
        ? detail
        : detail
          ? JSON.stringify(detail) // 422s arrive as an array of field errors
          : `Request failed (${response.status})`
    );
    // The status and the whole body ride along, for the few answers that carry
    // more than a sentence -- a 409 on a stage name brings the free name with it.
    error.status = response.status;
    error.body = data;
    throw error;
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
    // An array is a repeated parameter — `state=5&state=3` — which is what
    // FastAPI reads a `List[int]` from. `String([5, 3])` would send `state=5,3`,
    // one value that parses as neither number and quietly matches nothing.
    if (Array.isArray(value)) {
      for (const one of value) {
        if (one === undefined || one === null || one === "") continue;
        search.append(key, String(one));
      }
      continue;
    }
    search.append(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

// --- what the header's connection pill asks -----------------------------------

/**
 * Is the service up, and can it reach its databases.
 *
 * `deep` opens one connection to each and reports which is down. Ask for it when
 * deciding WHY a screen is empty — nothing filed, our database unreachable, or
 * the CRM's — because from the browser all three are the same blank table. The
 * shallow form is what a load balancer polls and touches no database at all.
 *
 * `status` is `degraded`, not `unhealthy`, when a database is down: the service
 * still answers and still reaches a verdict, it simply keeps no record of it.
 */
export function getHealth(base, { deep = false } = {}, signal) {
  // `/health` sits at the root, not under /api/v1 — the one route in this file
  // that does, because it is what a load balancer polls.
  return send(`${normaliseBase(base)}/health${deep ? "?deep=true" : ""}`, {
    method: "GET",
    signal,
  });
}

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
/** One saved verdict by its comparison id. Exact, so no filter can miss it. */
export function getVerdict(base, comparisonId, signal) {
  return send(v1(base, `/compare/${encodeURIComponent(comparisonId)}`), {
    method: "GET",
    signal,
  });
}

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
export function setApproval(base, comparisonId, approved, reviewer = signedInReviewer()) {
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

// --- The watcher's status ------------------------------------------------------
//
// There is no start or stop any more. Three step queues (intake, verdict, stage)
// each have a switch in config-manager, and a feeder puts new visits on them; the
// console only reads, except the feeder's own Start and Stop (`startFeeder`). `GET /auto/status` still answers the old watcher shape,
// filled from the queues and never an error, so the screens that drew it keep
// working. `POST /auto/start` and `/auto/stop` answer 409 and are not called.

/**
 * The step queues in the old watcher's shape (`GET /auto/status`), for the screens
 * that still draw it — the Workflow page reads it.
 *
 * Safe to poll, and never an error: an unreadable queue answers an idle status
 * with `error` set. It is NOT free: each call reads the job counts and today's
 * spend from the record database and the three switches from config-manager
 * (cached 30 s), which is why one request is shared by everyone asking within
 * STATUS_SHARE_MS. `running` means any queue switch is on, `doing` is a sentence
 * for the screen, and `judging` false means the fixed bars are deciding and no
 * model is being asked. The per-upload `step*` fields are always empty now; for
 * the queues themselves use `getQueues`.
 */
export function getWatcherStatus(base, signal) {
  // One request for everyone who asks within STATUS_SHARE_MS. The sidebar draws
  // the light twice (rail and menu) and Stage rules and Decoy ask too, so one
  // screen open used to send three or four identical requests at once.
  const now = Date.now();
  if (!sharedStatus || sharedStatus.base !== base || now - sharedStatus.at > STATUS_SHARE_MS) {
    const promise = send(v1(base, "/auto/status"), { method: "GET" });
    sharedStatus = { base, at: now, promise };
    promise.catch(() => {
      if (sharedStatus?.promise === promise) sharedStatus = null;
    });
  }
  return abortable(sharedStatus.promise, signal);
}

const STATUS_SHARE_MS = 1000;
let sharedStatus = null;

/** A shared request seen through one caller's signal: that caller can stop
 * waiting for it without cancelling it for everyone else. */
export function abortable(promise, signal) {
  if (!signal) return promise;
  const aborted = () => new DOMException("Aborted", "AbortError");
  if (signal.aborted) return Promise.reject(aborted());
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(aborted());
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", onAbort));
  });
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

// --- The step queues ----------------------------------------------------------

/**
 * Where the three step queues and the feeder stand.
 *
 * `feeder_switch` is the feeder's own Start/Stop: `enabled`, `changed_by`,
 * `changed_at` (off when never pressed). `feeder` is `{crm, decoy}`, each with
 * `position`, `last_poll_at`, `last_added`
 * and `last_error`. `queues` is `{intake, verdict, stage}`, each with its switch
 * (`enabled`, and `source`: config-manager, stale, unset or unreachable), the daily
 * cap and today's spend in rupees (stage has no cap), the waiting, running and
 * failed counts, the oldest waiting job's time, the job in hand, and the worker's
 * own state. Free: it reads our Postgres and process state, and it never errors
 * on a worker that is down -- that shows on the row.
 */
export function getQueues(base, signal) {
  return send(v1(base, "/queues"), { method: "GET", signal });
}

/** One dealer's visits since the date floor: run, waiting, left to run, cost.
 *  See app/core/dealer_run.py. */
export function getDealerRun(base, dealerId, signal, kind = "dealer") {
  const path = kind === "user" ? "users" : "dealers";
  return send(v1(base, `/queues/${path}/${encodeURIComponent(dealerId)}`), { method: "GET", signal });
}

/** Queue the dealer's visits never run (or, with includeChecked, every one not
 *  already waiting) on the intake queue, oldest first. */
export function queueDealerRun(base, dealerId, { includeChecked = false, kind = "dealer" } = {}) {
  const path = kind === "user" ? "users" : "dealers";
  return send(
    v1(base, `/queues/${path}/${encodeURIComponent(dealerId)}${query({ include_checked: includeChecked || "" })}`),
    { method: "POST" },
  );
}

/** One queue's jobs. `state` is active (waiting or running), waiting, running, done or failed. */
export function getQueueJobs(base, step, params, signal) {
  return send(v1(base, `/queues/${encodeURIComponent(step)}/jobs${query(params)}`), {
    method: "GET",
    signal,
  });
}

/** Put a failed job back on its queue. 404 unless the job failed. */
export function requeueJob(base, jobId) {
  return send(v1(base, `/queues/jobs/${encodeURIComponent(jobId)}/requeue`), {
    method: "POST",
  });
}

/**
 * The feeder's Start: it reads the CRM again within one poll. It resumes where it
 * stopped, queueing every IHB visit filed meanwhile; `fromNow` skips those.
 * Answers `{feeder, feeder_switch}`.
 */
export function startFeeder(base, { fromNow = false } = {}, by = signedInReviewer()) {
  return send(v1(base, `/queues/feeder/start${query({ from_now: fromNow || "" })}`), {
    method: "POST",
    body: form({ by }),
  });
}

/**
 * Empty the intake or verdict queue: every waiting job is deleted, and the job in
 * hand finishes. Answers `{step, cleared}`.
 */
export function clearQueue(base, step, by = signedInReviewer()) {
  return send(v1(base, `/queues/${encodeURIComponent(step)}/clear`), {
    method: "POST",
    body: form({ by }),
  });
}

/** The feeder's Stop: it stops reading the CRM within one poll, and keeps its place. */
export function stopFeeder(base, by = signedInReviewer()) {
  return send(v1(base, "/queues/feeder/stop"), { method: "POST", body: form({ by }) });
}

// --- Intake: what never got in ------------------------------------------------

/**
 * Every photo the front door looked at, and what it decided.
 *
 * The record of what never entered the corpus. A refusal costs one small model
 * call and leaves nothing else behind — no vector, no questionnaire — so without
 * this a photo that was sent back is indistinguishable from one never submitted.
 *
 * `verdict: "reupload"` is the refusals. Accepts are on the list too, because
 * three of the five rules are policy and `reason_mix` over the refusals is only
 * half of what says whether a rule is set right.
 *
 * `saving: false` means nothing is being kept — the list is empty for that
 * reason and not because no photo was ever refused.
 */
export function getIntakeChecks(base, params, signal) {
  return send(v1(base, `/intake${query(params)}`), { method: "GET", signal });
}

/** How many employees are behind the Turned away list, and how many times each. */
export function getIntakeEmployees(base, params, signal) {
  return send(v1(base, `/intake/employees${query(params)}`), { method: "GET", signal });
}

/** How many employees are behind the Verdict list, and how many times each. */
export function getVerdictEmployees(base, params, signal) {
  return send(v1(base, `/compare/employees${query(params)}`), { method: "GET", signal });
}

/**
 * The photo one check was about, as a URL an <img> can load.
 *
 * A small JPEG kept at check time, not the original — the bytes a check is given
 * are dropped as soon as it answers, which is what makes a refusal cost $0.0006.
 * 404 when no thumbnail was kept, so only ask for it when `has_photo` is true.
 */
export function intakePhotoUrl(base, intakeId) {
  return v1(base, `/intake/${encodeURIComponent(intakeId)}/photo`);
}

/** Every reason a photo can be sent back, and which are switched on here. */
export function getIntakeRules(base, signal) {
  return send(v1(base, "/intake/rules"), { method: "GET", signal });
}

/**
 * A field executive objecting to a refusal, which now RELEASES the photograph.
 *
 * The intake gate is the one decision in this service with no person in it -- a
 * photo is sent back by arithmetic and a third of a cent of model time, and
 * whoever was actually at the site never gets a say. This is that say.
 *
 * **The verdict stands and the photograph goes on anyway. Those are two facts
 * and the row keeps both.** This used to record the objection and nothing else,
 * and that half is unchanged: the `image_intake` row is never touched, not now
 * and not ever, because it is the evidence the rules get re-fitted against and a
 * log of what people wanted rather than what happened would be worth nothing to
 * fit anything to. So a check that said `reupload` still says `reupload`, with
 * the same reasons it always had. What the objection now ADDS is a release --
 * `released` and `released_at` on the objection, and a row in the ingest queue
 * that gets embedded and probed with the front door SKIPPED, because asking the
 * door a second time would refuse the very image this person has just won the
 * argument about.
 *
 * So the answer is worth reading rather than discarding. It comes back as the
 * whole freshly-read `IntakeCheck`: the untouched verdict, plus `released`,
 * `released_at` and `queue_state`. **`released` is three-state.** Null means the
 * question was never reached -- INTAKE_CHALLENGE_RELEASES or INGEST_QUEUE_ENABLED
 * is off, or this was an objection to an ACCEPT, which asks for the photograph to
 * be kept out and so releases nothing. False means a release was tried and could
 * not be done: a refused UPLOAD with no link and no kept original has no bytes
 * left to ingest. Null must not be drawn as "no".
 *
 * It costs the full $0.002828 rather than the $0.000776 the door costs, spent
 * because somebody standing at the site says the machine is wrong -- which is the
 * best evidence anything has at that point.
 *
 * `reason` is required and is the whole point: a button press cannot correct a
 * rule. The server answers an empty one with a 400.
 */
export function challengeIntake(base, intakeId, reason, challenger) {
  return send(v1(base, `/intake/${encodeURIComponent(intakeId)}/challenge`), {
    method: "POST",
    body: form({ reason, challenger }),
  });
}

/**
 * Withdraw an objection, back to nobody having said anything.
 *
 * It undoes the release too, as far as a release can be undone: the queue row is
 * deleted, and only a row still `waiting` can be. So the answer reports what
 * actually happened instead of claiming a withdrawal that did not take -- read
 * `dequeued`, `queue_state` and `message`, and show the sentence the server sent
 * rather than writing one here. A `running` row is being ingested right now and
 * will finish; a `done` one is in the corpus whatever this table says, and
 * deleting the row would only mean paying for the same photograph again on its
 * next arrival. The objection itself is withdrawn in every one of those cases;
 * only the second phase is not.
 *
 * 404 when there was no objection to withdraw.
 */
export function withdrawIntakeChallenge(base, intakeId) {
  return send(v1(base, `/intake/${encodeURIComponent(intakeId)}/challenge`), {
    method: "DELETE",
  });
}

/** The objections queue — refusals somebody at the site says are wrong. */
export function getIntakeChallenges(base, params, signal) {
  return send(v1(base, `/intake/challenges${query(params)}`), { method: "GET", signal });
}

// --- Gate 4: the head office queue, and the funnel over every gate ------------
//
// Six calls, and **not one of them spends anything**. Everything they read was
// paid for by the gate that wrote it -- $0.002828 to embed and describe,
// $0.000776 at the door, between $0.0009 and $0.0045 to judge a pair -- and these
// are indexed reads over what those gates recorded. So both screens refresh
// rather than cache, and a reviewer re-reading the queue after every decision
// costs the service nothing.
//
// The two tables behind them are `image_reviews`, keyed on `image_id` because a
// challenged photograph may have no pair to key on, and `image_pipeline`, the one
// mutable table in the service: one row per photograph, updated in place as it
// moves. See app/core/review_record.py and app/core/pipeline_record.py -- the
// state vocabulary is defined there once, as module constants, and neither screen
// spells the strings again for the reason that file gives: a state name typed
// twice is a funnel that silently loses a column.

/**
 * The head office queue: photographs waiting on a person, OLDEST first.
 *
 * The opposite order from the verdict log and the intake log, and the difference
 * is the difference between a log and a worklist -- every undecided row is a
 * photograph held out of `floor_readings` until somebody says something, so the
 * row at the top is the one that has been held longest. A screen must not sort
 * this list by default; the server's order IS the answer.
 *
 * `reason` narrows to one ground -- `challenge`, where the door refused a
 * photograph and the person at the site objected their way past it, or `fraud`,
 * where the fraud check flagged the pair. A row can carry BOTH and appears under
 * either, which is why `reason` on a row is a list and not a word.
 *
 * `decided` omitted or false is the QUEUE, oldest first; true is the log of
 * rulings already made, newest first. There is deliberately no both-at-once: a
 * mixed list has no honest single order.
 *
 * **`counts`, `depth` and `oldest` are computed over the WHOLE table and not over
 * the page**, so no filter and no small `limit` can make a backlog look shallow.
 * `counts` carries `open`, `approved`, `rejected` and `total` plus a
 * `<ground>_open` and `<ground>_total` per ground; the per-ground figures do NOT
 * add up to the totals, because a photograph carrying both grounds is counted
 * under both. `oldest` standing still while `depth` stays put is what an
 * abandoned queue looks like from outside.
 *
 * `saving: false` is no record database at all -- there is no review table, so the
 * queue is empty for that reason and not because nothing was ever flagged.
 */
export function getReviewQueue(base, params, signal) {
  return send(v1(base, `/review${query(params)}`), { method: "GET", signal });
}

/**
 * One photograph's review row, with the same six joins the list does.
 *
 * 404 is the ordinary answer for almost everything in the corpus: gate 4 is
 * reached only by a fraud finding or by a released challenge. It is NOT the same
 * as a photograph that was reviewed and let through -- that one has a row, with
 * `decision` true.
 *
 * Worth calling after a decision rather than patching the row in place. The
 * pipeline state is the server's answer and not something to guess at
 * optimistically: the ruling is saved before the funnel row is moved, and that
 * move is deliberately never fatal, so what the server holds afterwards is the
 * only honest account of what happened -- including the case where the ruling
 * stands and the funnel row could not be written.
 */
export function getReviewItem(base, imageId, signal, subject = "") {
  return send(v1(base, `/review/${encodeURIComponent(imageId)}${query({ subject })}`), {
    method: "GET",
    signal,
  });
}

/**
 * Head office rules: the photograph goes through, or the flag stands.
 *
 * **A blank note is a 400, and the screen must not let it get that far.** This
 * row is the only record anywhere of why a flagged photograph was let through or
 * why an objecting field executive was overruled -- there is no history table
 * beside it. A rejection is final: gate 5 never sees the photograph and `closed`
 * is the end of the line. So a `no` with no sentence behind it cannot be argued
 * with by the person it lands on, nor fitted against later by anybody
 * re-examining the rules, and it is also the only control there is on a queue
 * with no authentication in front of it. Disable the button and say why in the
 * placeholder, rather than letting the 400 come back as a mystery.
 *
 * The note goes in as a JSON body, which makes this the one write in this file
 * that is not a `FormData`: the route takes a pydantic model (`ReviewDecision`),
 * so form fields come back as a 422 about a missing body naming a field the
 * screen never sent. `reviewer` is a name the caller types and not an
 * authenticated identity -- accepted empty, because an unsigned decision is worth
 * more than a decision nobody could record.
 *
 * 404 means there is no OPEN review, which covers two cases that read the same
 * way from here: nothing ever queued this photograph, or it has already been
 * decided. Deciding twice does not overwrite, on purpose -- a reversal is
 * `reopenReview` and then deciding again, so that it is something somebody asked
 * for rather than something that happened because a button was pressed twice.
 *
 * The answer is the freshly-read review row.
 */
export function decideReview(base, imageId,
                             { approved, reviewer = signedInReviewer(), note = "", subject = "" }) {
  return send(v1(base, `/review/${encodeURIComponent(imageId)}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approved: Boolean(approved), reviewer, note, subject }),
  });
}

/**
 * Take a decision off and put the photograph back on the queue. The explicit undo.
 *
 * `decideReview` refuses to overwrite, and something has to be able to reverse a
 * ruling: a tick pressed on the wrong row, an approval a later visit changed the
 * reading of, an upheld flag somebody wants a second opinion on.
 *
 * `opened_at` moves to now -- a photograph decided in March and reopened in
 * September must not sit permanently at the head of a queue ordered by how long
 * people have been waiting -- while `reviewer`, `note` and `decided_at` are left
 * exactly where they were, because they are the only record anywhere that a
 * ruling ever happened. A row with a null `decision` and a populated `decided_at`
 * therefore reads correctly, and a screen must draw it that way: somebody ruled
 * at that moment, and the ruling has since been taken off.
 *
 * `reason` is an extra ground to file the reopening under, WIDENED into the
 * grounds already on the row rather than replacing them. Optional, and a query
 * parameter rather than a body, which is why it goes through `query()` here.
 *
 * 404 means there is no decision to undo -- no row, or a row already open. The
 * second is not an oversight: a photograph already waiting is already where a
 * reopening would put it, and touching it would send a row queued since Tuesday
 * to the back of the line for nothing.
 */
export function reopenReview(base, imageId, reason = "", subject = "") {
  return send(
    v1(base, `/review/${encodeURIComponent(imageId)}/reopen${query({ reason, subject })}`),
    { method: "POST" },
  );
}

/**
 * Where every photograph got to, with the funnel over the whole table.
 *
 * **Read `counts` first and read it as a shape.** Nine numbers keyed by state, in
 * pipeline order, computed in one statement over the ENTIRE table and never over
 * the page -- so no filter and no small `limit` can make a stall look like an
 * empty pipeline. A state with nothing in it comes back as a zero rather than
 * absent, because a missing key draws as a hole in the funnel and a zero draws as
 * an empty stage. Take the order from the response and not from a list written in
 * a screen: the vocabulary lives in app/core/pipeline_record.py, and a screen
 * holding its own copy is a funnel that quietly loses a column the day the
 * backend gains one. `total` rides along on the same map and is deliberately NOT
 * the sum of the nine -- buckets that do not add up are the only sign of a row
 * holding a state nothing recognises.
 *
 * What the pile-ups mean: `described` is the door not being asked, and gate 1 has
 * already paid $0.002828 for every row in it; `queued_fraud` is the drainer not
 * running, so start the auto watcher; `held` is either the door doing its job --
 * 56.6% of 875 live checks -- or refusing too much, and only the reason mix on
 * the intake log can tell those apart; `in_review` is nobody working the head
 * office queue, and every row in it is a photograph held out of a floor reading.
 *
 * `stuck_for_s` is the one filter with teeth. It excludes the three terminal
 * states -- `rejected_local`, `closed` and `staged`, none of which is going
 * anywhere -- and switches the order to OLDEST first, because that call is a
 * worklist rather than a log. A row whose `entered_at` is missing is included
 * whatever the window: a row no query can date is exactly what the filter is for.
 * `total` on the answer is the count matching the filters, which on a page
 * narrowed by dealer or by a window is not the same as `counts`.
 *
 * A `state` outside the nine returns NOTHING rather than everything -- a filter
 * that was not honoured must not look like a filter that matched the table.
 *
 * **`saving: false` here is a warning about the install and not a quiet nothing.**
 * With `INGEST_PROBE_BEFORE_GATE` on, a refused photograph HAS a vector, so the
 * vector store can no longer be asked "is this one past the door" -- it answers
 * yes about an image the door sent back. `state` is what answers it instead, and
 * a deployment keeping no state is one where re-POSTing a refused link finds the
 * vector, skips the door and returns success. Say so on the screen.
 */
export function getPipeline(base, params, signal) {
  return send(v1(base, `/pipeline${query(params)}`), { method: "GET", signal });
}

/**
 * One photograph's row: where it is, how long it has been there, and what failed.
 *
 * `seconds_in_state` is computed at read time against this service's own clock
 * rather than being a column, and it is null when `entered_at` is null -- an
 * unknown start is not an age of zero, and a null must not be drawn as "just
 * now". A negative one is handed back as it is: it means the row was stamped by a
 * clock ahead of this one, which makes every stuck window wrong by the difference
 * and is worth seeing rather than flooring at zero.
 *
 * `last_error` is worth as much as `state`. It is what went wrong the last time
 * something tried to move the row on, and it is kept BESIDE the state rather than
 * replacing it: a photograph that failed and was then retried successfully still
 * says where it is and also says what happened, because an error that erased its
 * own message is how a recurring failure hides.
 *
 * **404 is not proof of anything.** `PIPELINE_STATE_ENABLED` off writes no rows,
 * everything ingested before the table existed has none, and a gate whose own
 * state write failed leaves none either -- all three look identical from here.
 */
export function getPipelineItem(base, imageId, signal) {
  return send(v1(base, `/pipeline/${encodeURIComponent(imageId)}`), {
    method: "GET",
    signal,
  });
}

// --- The decoy visit table ----------------------------------------------------
//
// The watcher above can only be shown working when an upload arrives, and uploads
// arrive when a field user logs a visit — which this service cannot make happen,
// holding read-only access to the CRM's table. These four calls file a row into a
// table it does own, shaped like the CRM's, that the watcher can be pointed at.
//
// **Only the poll is decoyed.** The circle drawn around the photograph and the
// neighbours it is compared against still come from the real table, so a real
// visit link in gives a real finding out — the same pipeline, the same saved
// verdicts, on the Verdict screen beside every other one.

/**
 * File one photograph as if the CRM had just received it.
 *
 * Paste a real visit photo link. With `lookup` on (the default) the server reads
 * the visit row behind it and fills in the dealer, the GPS fix, the date and the
 * field user — the four things the watcher needs to draw a circle. Anything typed
 * wins over what it finds, which is what lets you ask "what if this had been taken
 * thirty kilometres away".
 *
 * `start` starts a watching session on the decoy table if one is not already
 * running, from the last upload that was accounted for — so everything filed and
 * not yet checked is picked up and nothing is re-run. **That is the part that
 * spends**, at up to the per-upload ceiling. Filing on its own costs nothing and
 * leaves the row waiting.
 *
 * It never takes over a session already running on the live table; it says so and
 * leaves the row queued.
 */
/** The Decoy screen's two lists of ten: decoy IHBs (account and place) and decoy
 *  employees. Shared by the team; see app/core/decoy_presets.py. */
export function getDecoyIhbs(base, signal) {
  return send(v1(base, "/decoy/ihbs"), { method: "GET", signal });
}

export function addDecoyIhb(base, { dealer_id, name, latitude, longitude, location }) {
  return send(v1(base, "/decoy/ihbs"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dealer_id, name, location, latitude: Number(latitude), longitude: Number(longitude),
    }),
  });
}

export function deleteDecoyIhb(base, id) {
  return send(v1(base, `/decoy/ihbs/${encodeURIComponent(id)}`), { method: "DELETE" });
}

/** A real IHB's place from its latest visit, and its name, to fill the form. */
export function suggestDecoyIhb(base, dealerId) {
  return send(v1(base, `/decoy/ihbs/suggest/${encodeURIComponent(dealerId)}`), { method: "GET" });
}

export function getDecoyEmployees(base, signal) {
  return send(v1(base, "/decoy/employees"), { method: "GET", signal });
}

export function addDecoyEmployee(base, { post_user, name }) {
  return send(v1(base, "/decoy/employees"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ post_user, name }),
  });
}

export function deleteDecoyEmployee(base, id) {
  return send(v1(base, `/decoy/employees/${encodeURIComponent(id)}`), { method: "DELETE" });
}

/** A real employee's name from the CRM directory, to fill the form. */
export function suggestDecoyEmployee(base, postUser) {
  return send(v1(base, `/decoy/employees/suggest/${encodeURIComponent(postUser)}`), { method: "GET" });
}

/** File a photograph INTO THE CRM as a real visit (app/core/decoy_crm.py). */
export function fileDecoyIntoCrm(base, fields) {
  return send(v1(base, "/decoy/crm"), { method: "POST", body: form(fields) });
}

/** The visits filed into the CRM, newest first, with each one's latest job and verdict. */
export function getDecoyCrmUploads(base, { limit = 50 } = {}, signal) {
  return send(v1(base, `/decoy/crm${query({ limit })}`), { method: "GET", signal });
}

/** Take one back out of the CRM. */
export function deleteDecoyCrmUpload(base, id) {
  return send(v1(base, `/decoy/crm/${encodeURIComponent(id)}`), { method: "DELETE" });
}

/** Real IHB accounts to file a decoy under, each at its latest visit's place. */
export function findRealDecoyIhbs(base, q, signal, limit = 20) {
  return send(v1(base, `/decoy/real/ihbs${query({ q, limit })}`), { method: "GET", signal });
}

/** Real field employees, the ones who file IHB visits, to file a decoy as. */
export function findRealDecoyEmployees(base, q, signal, limit = 20) {
  return send(v1(base, `/decoy/real/employees${query({ q, limit })}`), { method: "GET", signal });
}

export function fileDecoyUpload(base, fields) {
  return send(v1(base, "/decoy/uploads"), { method: "POST", body: form(fields) });
}

// --- Workflow: one photograph's four stages, joined server-side ---------------
//
// The screen used to ask four questions of four routes and stitch the answers
// together here, and it kept stitching rows from different photographs into one
// plausible-looking run. The join moved to the server, keyed by `image_id` --
// the one identity every stage shares. See app/core/workflow_build.py.

/** Everything the pipeline made of ONE photograph. */
function workflowQuery(params) {
  const suffix = query(params);
  // An explicit empty subject requests legacy data; omission selects the latest filing.
  return params?.subject === "" ? `${suffix}${suffix ? "&" : "?"}subject=` : suffix;
}

export function getWorkflow(base, imageId, params, signal) {
  return send(
    v1(base, `/workflow/${encodeURIComponent(imageId)}${workflowQuery(params)}`),
    { method: "GET", signal },
  );
}

/**
 * The same, for a screen that holds a LINK and not a corpus id.
 *
 * The decoy list is keyed by `dh_id` and a photograph has no `image_id` until it
 * has been read, so filing precedes identity. The server resolves the link
 * against the comparisons and then the intake log; doing it here would mean the
 * browser guessing which corpus row a link belongs to, which is the failure the
 * assembled workflow row exists to remove.
 */
export function getWorkflowByLink(base, sourceUrl, params, signal) {
  return send(
    v1(base, `/workflow/by-link${workflowQuery({ source_url: sourceUrl, ...(params || {}) })}`),
    { method: "GET", signal },
  );
}

/** A page of assembled workflows, newest first. */
export function getWorkflows(base, params, signal) {
  return send(v1(base, `/workflow${query(params)}`), { method: "GET", signal });
}

/** The photograph of a decoy filed as a FILE rather than as a link. */
export function decoyPhotoUrl(base, dhId) {
  return v1(base, `/decoy/uploads/${encodeURIComponent(dhId)}/photo`);
}

/**
 * A stored photo link an `<img>` can actually load.
 *
 * A decoy filed as a file has no public link, so it stands in its own with
 * `decoy://900000014` -- see `decoy_db.photo_url`. That is a real identifier and
 * the pipeline resolves it, but a browser cannot: `<img src="decoy://...">` is a
 * broken frame, which is how the Verdict and Workflow screens came to show an
 * empty box where the upload should be. Everything else passes through
 * untouched, so an S3 link is unaffected.
 */
export function photoSrc(base, url) {
  const link = String(url || "").trim();
  if (!link) return "";
  const prefix = "decoy://";
  return link.startsWith(prefix)
    ? decoyPhotoUrl(base, link.slice(prefix.length))
    : link;
}

/**
 * Every decoy filed, newest first, each with what became of it.
 *
 * `run` is null while an upload is still waiting for the watcher to reach it, and
 * that is worth drawing differently from a run that concluded nothing — they are
 * the same blank cell on a screen that does not distinguish them. `pending` counts
 * the ones still waiting.
 */
export function getDecoyUploads(base, params, signal) {
  return send(v1(base, `/decoy/uploads${query(params)}`), { method: "GET", signal });
}

/**
 * Take one decoy off the list.
 *
 * It undoes nothing. An upload the watcher already went through keeps its verdicts
 * — those are findings about a real photograph, reached the same way as any other.
 */
export function deleteDecoyUpload(base, dhId) {
  return send(v1(base, `/decoy/uploads/${encodeURIComponent(dhId)}`), { method: "DELETE" });
}

/** Empty the decoy table. The verdicts it produced stay where they are. */
export function clearDecoyUploads(base) {
  return send(v1(base, "/decoy/uploads"), { method: "DELETE" });
}

// --- The rule engine ----------------------------------------------------------
//
// The construction-stage definitions, rewritten without a deploy. One of the 59
// questions the vision model is asked carries almost all of the judgement:
// `construction_stage`, whose note says what each rung LOOKS LIKE. Two thousand
// characters decide whether a pile of earth reads as excavation or plinth.
//
// **Only the meaning is editable.** The rung NAMES are fixed by the ladder and
// the response schema; the server refuses a body that drops a known rung or
// invents one. Versions exist because prompt wording here has broken things
// quietly before, and every reading records which version produced it.

/**
 * What each rung means now, what it means in the code, and the history.
 *
 * `live_body` is what the next photograph is actually read under; `default_body`
 * is what ships in the code. Both come back together because the difference is
 * the thing being reviewed.
 */
export function getStageRules(base, params, signal) {
  return send(v1(base, `/rules/stages${query(params)}`), { method: "GET", signal });
}

/**
 * Plain English in, a candidate out. Nothing is stored and nothing goes live.
 *
 * One text-only call — no photograph — but **not loose change**: $0.005301
 * measured, about 1.9× a full 59-field read of a real photograph, because the
 * answer is a complete two-thousand-character body and output bills at $2.50/M.
 * `problems` non-empty means it cannot be published as it stands; the body still
 * comes back so it can be edited by hand.
 *
 * `against` is the body being revised. Pass the previous draft to iterate on it
 * rather than starting again from what is published.
 */
export function draftStageRules(base, rules, against) {
  return send(v1(base, "/rules/stages/draft"), {
    method: "POST",
    body: form({ rules, against }),
  });
}

/**
 * Keep a candidate without putting it live. **No model call, so no cost.**
 *
 * Pass `draft_id` to overwrite an existing draft: a draft is a workspace, and
 * refining one candidate should not leave a trail of near-identical rows. The
 * history that IS append-only is the published versions.
 *
 * An invalid body is stored and its `problems` come back with it — half-written
 * is the normal state of a draft. Only an empty one is refused.
 */
export function saveStageDraft(base, fields = {}) {
  return send(v1(base, "/rules/stages/drafts"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...fields, author: fields.author ?? signedInReviewer() }),
  });
}

/** Throw a candidate away. Published versions are kept and are not touched. */
export function deleteStageDraft(base, draftId) {
  return send(v1(base, `/rules/stages/drafts/${encodeURIComponent(draftId)}`), {
    method: "DELETE",
  });
}

/** Put a set of definitions live, as a new version. JSON, not a form: the body
 *  is multi-line prose and a form field would fight the newlines.
 *
 *  `fromDraft` is the draft it came from, deleted once the version exists so a
 *  published candidate does not linger in the workspace as a copy. */
export function publishStageRules(base, body, author, summary, fromDraft) {
  return send(v1(base, "/rules/stages"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ body, author: author ?? signedInReviewer(), summary, from_draft: fromDraft ?? null }),
  });
}

/** Make an earlier version live again. Costs nothing. */
export function activateStageRules(base, version) {
  return send(v1(base, `/rules/stages/${encodeURIComponent(version)}/activate`), {
    method: "POST",
  });
}

// --- The stages themselves ----------------------------------------------------
//
// Each of these publishes a new version carrying the changed stage list and the
// matching definitions, so history and rollback cover them like any publish.
// A name any stage has ever had answers 409, and the error carries `proposed`,
// the next free `_v1`, `_v2`.

function json(method, body) {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

/** Add a stage with its definition. `position` 0 is first; omit for last. */
export function addStage(base, { name, definition, position, kind = "ladder", author = signedInReviewer() }) {
  return send(
    v1(base, "/rules/stages/ladder"),
    json("POST", { name, definition, position: position ?? null, kind, author }),
  );
}

/** Rename a live stage. Findings under the old name keep pointing at it. */
export function renameStage(base, stageId, name, author = signedInReviewer()) {
  return send(
    v1(base, `/rules/stages/ladder/${encodeURIComponent(stageId)}`),
    json("PATCH", { name, author }),
  );
}

/** Rewrite what one stage means. The sentence lives on the stage's own row. */
export function defineStage(base, stageId, definition, author = signedInReviewer()) {
  return send(
    v1(base, `/rules/stages/ladder/${encodeURIComponent(stageId)}/definition`),
    json("PUT", { definition, author }),
  );
}

/** Take a stage off the ladder. Nothing is erased; its findings stay. */
export function deleteStage(base, stageId, author = signedInReviewer()) {
  return send(
    v1(base, `/rules/stages/ladder/${encodeURIComponent(stageId)}${query({ author })}`),
    { method: "DELETE" },
  );
}

/** Move a rung to another position, 0 first. */
export function moveStage(base, stageId, position, author = signedInReviewer()) {
  return send(
    v1(base, `/rules/stages/ladder/${encodeURIComponent(stageId)}/move`),
    json("POST", { position, author }),
  );
}

// --- Corpus -------------------------------------------------------------------

export function getCorpus(base, signal) {
  return send(v1(base, "/main/corpus"), { method: "GET", signal });
}

// --- Stage detection ----------------------------------------------------------
//
// Three routes, and **none of them spends anything**. Every vision answer behind
// these numbers was paid for once when the image was ingested and is read back
// out of `image_scenes`; the only remote work is two indexed lookups into the
// CRM's MySQL for one account's visits. So a reading can be re-asked as often as
// somebody likes, which is why this screen refreshes rather than caching.

/**
 * The ladder itself, and whether anyone has priced it.
 *
 * Worth calling first, and the Stage detection screen does. It is where a caller
 * learns that `completion_pct` will come back null on every rung —
 * `STAGE_COMPLETION_PCT` ships blank because what a stage is worth as a
 * percentage of a finished building is a commercial judgement nobody has made —
 * rather than discovering it a hundred sites later. It also carries the vote
 * weights, the four-stage collapse and the drop reasons, so the screen can show
 * the arithmetic instead of asserting it.
 */
export function getStageLadder(base, signal) {
  return send(v1(base, "/progress/stages"), { method: "GET", signal });
}

/**
 * The stage mix across everything ingested, and month by month.
 *
 * One local `GROUP BY`, and it touches neither the CRM's database nor the visit
 * table — which is the whole reason it exists: the same answer assembled by
 * asking `/progress/dealer` for every account would be 450,000 lookups into
 * somebody else's production MySQL.
 *
 * **It counts images, not sites**, and the response says so in `counts`. Read
 * `on_ladder_images` before any share: it is the denominator every one of them is
 * against, because half this corpus is shopfronts and offices with no
 * construction in them at all.
 *
 * The window filters on when the image was READ, not on when the visit happened
 * — `image_scenes` holds no visit date. A window on visits is `/progress/dealer`.
 */
export function getStageSummary(base, params, signal) {
  return send(v1(base, `/progress/summary${query(params)}`), { method: "GET", signal });
}

/**
 * One account's sites, each with a consolidated rung and its timeline.
 *
 * A site here is DERIVED, not read: the CRM holds no site identifier, so a site
 * is one dealer plus one cluster of visit coordinates no wider than
 * `cluster_radius_m`. That second half is not decoration — an IHB owner is one
 * house and comes back with one cluster, while a mason works several at once and
 * a year of their visits is several buildings.
 *
 * `forecast` is the ONLY part of this response that spends anything: one
 * text-only call per site, and it is ignored entirely unless FORECAST_ENABLED is
 * on. Left off here.
 */
export function getDealerProgress(base, params, signal) {
  return send(v1(base, `/progress/dealer${query(params)}`), { method: "GET", signal });
}

/**
 * List stored floor stage readings from the stage database.
 */
export function getFloorReadings(base, params, signal) {
  return send(v1(base, `/progress/floor-readings${query(params)}`), { method: "GET", signal });
}

/**
 * Get a single image's floor stage reading by its image_id.
 */
export function getFloorReading(base, imageId, signal, subject = "") {
  return send(v1(base, `/progress/floor-readings/${encodeURIComponent(imageId)}${query({ subject })}`), {
    method: "GET",
    signal,
  });
}

/**
 * Run the stage detection pipeline over passed verdict uploads.
 */
export function runStageDetection(base, params, signal) {
  return send(v1(base, `/progress/floor-readings/run${query(params)}`), {
    method: "POST",
    signal,
  });
}

/**
 * Get CRM project floor estimate for a dealer.
 */
export function getDealerFloors(base, dealerId, signal) {
  return send(v1(base, `/progress/dealers/${encodeURIComponent(dealerId)}/floors`), {
    method: "GET",
    signal,
  });
}


// --- History ------------------------------------------------------------------
//
// One person's or one dealer's filing, read along the other axis: every other
// screen asks what is in a photograph, these ask what a field employee has been
// filing. Both subjects are looked up on an INDEXED column in the CRM
// (`post_user`, `dealer_id`), so a history is cheap -- unlike anything keyed by
// a selfie link, which has no index and costs a ~4s scan each.
//
// Nothing here spends: every figure was bought when the image was ingested.

/** Field employees a search box's text refers to, most active first. */
export function findFieldUsers(base, q, limit = 25, signal, scope = "ours") {
  return send(v1(base, `/history/users${query({ q, limit, scope })}`), { method: "GET", signal });
}

/** Dealers a search box's text refers to, in the same envelope as the users. */
export function findDealersForHistory(base, q, limit = 25, signal, scope = "ours") {
  return send(v1(base, `/history/dealers${query({ q, limit, scope })}`), { method: "GET", signal });
}

/**
 * One subject's history: who they are, what this service examined, the visits.
 *
 * `kind` is `user` for a field employee and `dealer` for an account. The
 * coverage that comes back carries BOTH what we examined and what the CRM holds
 * -- see app/core/history.py for why the second may never be shown without the
 * first.
 */
export function getHistory(base, kind, id, params, signal) {
  const path = kind === "dealer" ? "dealers" : "users";
  return send(
    v1(base, `/history/${path}/${encodeURIComponent(id)}${query(params || {})}`),
    { method: "GET", signal },
  );
}

/**
 * The two aggregates one page of visits cannot answer.
 *
 * `counterparts` is the OTHER axis -- the dealers a field employee files
 * against, or the people who file against a dealer -- with the visit count and
 * what this service found there. `months` is every month between the first
 * filing and the last, including the empty ones, because a gap in somebody's
 * filing is a fact and a strip that closed up over it would hide it.
 *
 * Both describe the subject's WHOLE filing, so neither can be derived from the
 * fifty rows `getHistory` returns.
 */
/**
 * Every field employee with a ruling head office upheld: confirmed frauds and
 * refusals upheld, counted apart, each with their rulings. See
 * `GET /history/fraud-employees`.
 */
export function getFraudEmployees(base, signal) {
  return send(v1(base, "/history/fraud-employees"), { method: "GET", signal });
}

/**
 * One employee's report: each confirmed fraud as a case, with how many carry each
 * detail and whether the CRM could be read. See `GET /history/fraud-employees/{emp_id}`.
 */
export function getFraudEmployee(base, empId, signal) {
  return send(v1(base, `/history/fraud-employees/${encodeURIComponent(empId)}`), { method: "GET", signal });
}

/**
 * Code, state, manager and joining date of any field employee, from the CRM. See
 * `GET /history/users/{emp_id}/profile`: unlike the fraud report it answers for
 * everybody, and `known` is false when the CRM could not be read.
 */
export function getEmployeeProfile(base, empId, signal) {
  return send(v1(base, `/history/users/${encodeURIComponent(empId)}/profile`), { method: "GET", signal });
}

export function getHistoryBreakdown(base, kind, id, params, signal) {
  const path = kind === "dealer" ? "dealers" : "users";
  return send(
    v1(base, `/history/${path}/${encodeURIComponent(id)}/breakdown${query(params || {})}`),
    { method: "GET", signal },
  );
}

/**
 * Names for a page's worth of ids. Two indexed lookups, nothing spent.
 *
 * Every record this service writes stores the bare id — `post_user` on an
 * intake row, `dealer_id` on a comparison — so a table that shows a NAME has
 * nowhere to read it from. `components/Subject.jsx` batches every id on a page
 * into one of these and caches the answer for the session.
 *
 * Ids with no row come back absent, not blank: one field-employee id in the
 * corpus has no employee record, and the caller draws the number for it.
 */
export function resolveNames(base, users, dealers, projects, dealerProjects, signal) {
  return send(
    v1(base, `/history/names${query({
      users: (users || []).join(","),
      dealers: (dealers || []).join(","),
      projects: (projects || []).join(","),
      dealer_projects: (dealerProjects || []).join(","),
    })}`),
    { method: "GET", signal },
  );
}

// --- The verdict rules ----------------------------------------------------------
//
// What decides fraud: named facts about an upload, and rules over them. Every
// publish is a version and the one before is one press away; `try` reads a rule
// set over past verdicts and changes nothing. See app/core/verdict_rules.py.

/** The rules in force, their history, and the vocabulary a rule is written in. */
export function getVerdictRules(base, signal) {
  return send(v1(base, "/rules/verdict"), { method: "GET", signal });
}

/** Put a rule set live as the next version. A 400 carries `detail.problems`. */
export function publishVerdictRules(base, ruleSet, note, author = signedInReviewer()) {
  return send(v1(base, "/rules/verdict"), json("POST", {
    rules: ruleSet.rules, settings: ruleSet.settings, note, author,
  }));
}

/** Make an earlier version live again. Costs nothing. */
export function activateVerdictRules(base, version) {
  return send(v1(base, `/rules/verdict/${encodeURIComponent(version)}/activate`), {
    method: "POST",
  });
}

/** What a rule set would have said about past verdicts. Free; nothing is written. */
export function tryVerdictRules(base, ruleSet, limit = 500) {
  return send(v1(base, "/rules/verdict/try"), json("POST", {
    rules: ruleSet.rules, settings: ruleSet.settings, limit,
  }));
}

/**
 * The CRMIT Fraud panel: pairs of stored photographs at or above `min_similarity`
 * (0.90 by default), closest first, each side with its filing, names and findings.
 * See `GET /lookalikes` and app/core/lookalikes.py.
 */
export function getLookalikes(base, params, signal) {
  return send(v1(base, `/lookalikes${query(params)}`), { method: "GET", signal });
}

/** One photograph: every visit that filed it, and every stored photograph like it. */
export function getLookalike(base, imageId, params, signal) {
  return send(v1(base, `/lookalikes/${encodeURIComponent(imageId)}${query(params)}`), { method: "GET", signal });
}

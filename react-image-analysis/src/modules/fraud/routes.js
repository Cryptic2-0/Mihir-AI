// `challenged` is Turned away narrowed to the refusals somebody objected to.
const REPORT_SCREENS = new Set(["pipeline", "verdict", "stage", "intake", "challenged"]);

export function defaultVerdictView(params) {
  return params.get("reason") || !params.get("pipeline_state") ? "flagged" : "all";
}

function reportParams(path, params) {
  const next = new URLSearchParams(params);
  if (!/^\/report\/(pipeline|verdict|stage|intake|challenged)$/.test(path)) return next;
  if (next.get("offset") === "0") next.delete("offset");
  for (const key of ["dealer_id", "pipeline_state", "reason", "rule"]) {
    if (next.get(key) === "") next.delete(key);
  }
  if (path === "/report/verdict" && next.get("show") === defaultVerdictView(next)) next.delete("show");
  if (/^\/report\/(intake|challenged)$/.test(path) && next.get("verdict") === "reupload") next.delete("verdict");
  if (path === "/report/pipeline") {
    if (next.get("state") === "") next.delete("state");
    if (next.get("queue_state") === "active") next.delete("queue_state");
    if (next.get("queue_offset") === "0") next.delete("queue_offset");
  }
  return next;
}

function reportUrl(path, params, hash = "") {
  const search = reportParams(path, params).toString();
  return path + (search ? "?" + search : "") + hash;
}

const HISTORY_KINDS = new Set(["user", "dealer"]);

/**
 * The person or IHB History is showing, read off its path (`/history/user/4666`),
 * so Back, a reload and a shared link all land on them. The label rides in the
 * navigation state when the link that got here had one; otherwise it is blank
 * and the page names them from what it loads.
 */
/** decodeURIComponent that gives null, not a throw, for a broken escape like `%E0`. */
export function safeDecode(raw) {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

export function historySubject(pathname, state = null) {
  const match = String(pathname || "").match(/(?:^|\/)history\/(user|dealer)\/([^/]+)\/?$/);
  if (!match) return null;
  const [, kind, raw] = match;
  const id = safeDecode(raw);
  // A broken escape is no subject -- not a crash of the whole module.
  if (id === null) return null;
  const given = state?.subject;
  const label = given && given.kind === kind && String(given.id) === id ? given.label || "" : "";
  return { kind, id, label };
}

export function screenFromLocation(pathname) {
  const path = pathname.replace(/^\/fraud(?=\/|$)/, "").replace(/^\/+|\/+$/g, "");
  if (path === "history" || path.startsWith("history/")) return "history";
  if (path === "decoy") return "decoy";
  if (path === "dealer-run" || path.startsWith("dealer-run/")) return "dealer";
  if (path === "workflow" || path.startsWith("workflow/")) return "workflow";
  if (path.startsWith("report/")) {
    const view = path.split("/")[1];
    // `detection` is the tab holding Flagged pairs and Turned away; it opens on
    // the first of them. Kept as a route of its own so the tab is linkable
    // without naming which half the reader wanted.
    if (view === "detection") return "verdict";
    return REPORT_SCREENS.has(view) ? view : "pipeline";
  }
  return "rules";
}

export function routeFor(screen, options = {}) {
  if (REPORT_SCREENS.has(screen)) {
    const path = "/report/" + screen;
    return reportUrl(path, options.filters || {}, options.hash || "");
  }
  if (screen === "history") {
    const { kind, id } = options.subject || {};
    return HISTORY_KINDS.has(kind) && id
      ? "/history/" + kind + "/" + encodeURIComponent(id)
      : "/history";
  }
  if (screen === "decoy") return "/decoy";
  if (screen === "dealer") {
    if (!options.dealerId) return "/dealer-run";
    const id = encodeURIComponent(options.dealerId);
    return options.kind === "user" ? "/dealer-run/user/" + id : "/dealer-run/" + id;
  }
  if (screen === "workflow") {
    const id = options.subject?.image_id;
    return id ? "/workflow/" + encodeURIComponent(id) : "/workflow";
  }
  return "/rules";
}

export function pipelineDestination(state) {
  if (state === "held" || state === "released") {
    return routeFor("intake", { filters: { pipeline_state: state } });
  }
  if (["in_review", "cleared", "closed"].includes(state)) {
    return routeFor("verdict", { filters: { pipeline_state: state } });
  }
  if (state === "staged") return routeFor("stage");
  if (state === "waiting") return routeFor("pipeline", { filters: { queue: "intake" }, hash: "#queues" });
  return routeFor("pipeline", { filters: { state }, hash: "#photographs" });
}

// Preserve bookmarks while retiring the module prefix and the extra pages.
export function canonicalLocation({ pathname, search = "", hash = "" }) {
  const path = pathname.replace(/^\/fraud(?=\/|$)/, "") || "/rules";
  const params = new URLSearchParams(search);
  if (path === "/report/pipeline/records") {
    const target = new URL(pipelineDestination(params.get("state") || ""), "https://local.invalid");
    for (const [key, value] of params) {
      if (key !== "state") target.searchParams.set(key, value);
    }
    return reportUrl(target.pathname, target.searchParams, target.hash);
  }
  if (path === "/report/pipeline/intake") {
    const target = new URL(pipelineDestination("waiting"), "https://local.invalid");
    if (params.has("state")) target.searchParams.set("queue_state", params.get("state"));
    if (params.has("offset")) target.searchParams.set("queue_offset", params.get("offset"));
    return reportUrl(target.pathname, target.searchParams, target.hash);
  }
  const target = /^\/report\//.test(path) ? reportUrl(path, params, hash) : path + search + hash;
  return target !== pathname + search + hash ? target : null;
}

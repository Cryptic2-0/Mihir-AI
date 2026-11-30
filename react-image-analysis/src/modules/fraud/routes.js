export function defaultVerdictView(params) {
  return params.get("reason") || !params.get("pipeline_state") ? "flagged" : "all";
}

const HISTORY_KINDS = new Set(["user", "dealer"]);

/**
 * Every screen the console serves, in nav order: the one place a path is read.
 * App.tsx hands every path to the module, `canonicalLocation` sends one no row
 * names to /rules, `screenFromLocation` picks the screen, ConsoleLayout lights
 * the nav entry of the screen on show, and each screen's subject comes from its
 * row's `params`. These used to be five separate readings of the same paths,
 * and they drifted: "Full history" fell through to Stage rules, and the nav lit
 * nothing on one person's history or on Challenged.
 *
 * A row is:
 * - `screen`: what FraudModule shows.
 * - `path`: the screen's own address, which `routeFor` and the nav link to.
 *   Only one row per screen has one.
 * - `match`: the patterns that show it, when more than `path` does. `:name`
 *   takes one segment and hands it to `params`; a final `*` takes anything below.
 * - `nav`: the nav entry it belongs to. Rows that share a label are one entry.
 * - `params`: the screen's subject, read off the segments a pattern took.
 * - `report`: its query string is a report's filters (see `reportParams`).
 * - `to`: builds the address for `routeFor`'s options, when `path` is not all.
 *
 * Rows are tried in order and the first pattern that fits wins, so a narrower
 * pattern goes before a wider one.
 */
export const SCREENS = [
  { screen: "rules", path: "/rules", nav: { group: "fraud", label: "Stage rules" } },
  {
    screen: "pipeline",
    path: "/report/pipeline",
    match: ["/report/pipeline/*"],
    nav: { group: "fraud", label: "Pipeline" },
    report: true,
  },
  {
    screen: "verdict",
    path: "/report/verdict",
    // `detection` is the tab holding Flagged pairs and Turned away; it opens on
    // the first of them. Kept as a route of its own so the tab is linkable
    // without naming which half the reader wanted.
    match: ["/report/verdict/*", "/report/detection/*"],
    // Flagged pairs, Turned away and Challenged are one tab inside the module,
    // so they are one nav entry: the screen's own toggle moves between them,
    // and a nav that offered each would disagree with it.
    nav: { group: "fraud", label: "Detection" },
    report: true,
  },
  {
    screen: "intake",
    path: "/report/intake",
    match: ["/report/intake/*"],
    nav: { group: "fraud", label: "Detection" },
    report: true,
  },
  {
    // Turned away narrowed to the refusals somebody objected to.
    screen: "challenged",
    path: "/report/challenged",
    match: ["/report/challenged/*"],
    nav: { group: "fraud", label: "Detection" },
    report: true,
  },
  {
    // Who is behind it: detected fraud, turned away and head office's confirmed
    // fraud, per employee. Was the Detection screens' Employees view.
    screen: "employees",
    path: "/employees",
    match: ["/employees/*"],
    nav: { group: "fraud", label: "Employees" },
  },
  {
    screen: "stage",
    path: "/report/stage",
    match: ["/report/stage/*"],
    nav: { group: "fraud", label: "Stage detection" },
    report: true,
  },
  // A report route nobody serves falls back to Pipeline rather than blanking
  // the screen. After every named report, so it only takes what they leave.
  { screen: "pipeline", match: ["/report/:view/*"] },
  {
    screen: "dealer",
    path: "/dealer-run",
    match: ["/dealer-run/user/:userId", "/dealer-run/dates/:window", "/dealer-run/:dealerId", "/dealer-run/*"],
    nav: { group: "fraud", label: "Dealer run" },
    // Whose run: an IHB (`/dealer-run/<id>`) or a field employee
    // (`/dealer-run/user/<emp_id>`). The bare screen, and a broken escape like
    // `%E0`, name nobody: an id of "".
    // A date window (`/dealer-run/dates/<from>..<to>`) is every IHB visit between them.
    params: ({ userId, dealerId, window }) =>
      userId !== undefined
        ? { kind: "user", id: safeDecode(userId) ?? "" }
        : window !== undefined
          ? { kind: "dates", id: safeDecode(window) ?? "" }
          : { kind: "dealer", id: safeDecode(dealerId ?? "") ?? "" },
    // The dealer stays in the URL, so a demo link can be shared.
    to: ({ dealerId, kind }) => {
      if (!dealerId) return "/dealer-run";
      const id = encodeURIComponent(dealerId);
      if (kind === "dates") return "/dealer-run/dates/" + id;
      return kind === "user" ? "/dealer-run/user/" + id : "/dealer-run/" + id;
    },
  },
  {
    screen: "history",
    path: "/history",
    match: ["/history/:kind/:id", "/history/*"],
    nav: { group: "fraud", label: "History" },
    // The person or IHB on show, so Back, a reload and a shared link all land
    // on them. A kind nobody files under, or a broken escape, is no subject --
    // not a crash of the whole module.
    params: ({ kind, id }) => {
      const decoded = id === undefined ? null : safeDecode(id);
      return { subject: HISTORY_KINDS.has(kind) && decoded !== null ? { kind, id: decoded } : null };
    },
    to: ({ subject }) => {
      const { kind, id } = subject || {};
      return HISTORY_KINDS.has(kind) && id ? "/history/" + kind + "/" + encodeURIComponent(id) : "/history";
    },
  },
  {
    // The CRMIT Fraud panel: every pair of stored photographs 90% or more alike.
    // Its own nav section; the open photograph and the filters are in the query.
    screen: "crmit",
    path: "/crmit-fraud",
    match: ["/crmit-fraud/*"],
    nav: { group: "crmit", label: "Look-alike photos" },
  },
  {
    screen: "workflow",
    path: "/workflow",
    match: ["/workflow/:imageId", "/workflow/*"],
    // The photograph's image id; a broken escape names no image.
    params: ({ imageId }) => ({ imageId: imageId === undefined ? null : safeDecode(imageId) }),
    to: ({ subject }) => {
      const id = subject?.image_id;
      return id ? "/workflow/" + encodeURIComponent(id) : "/workflow";
    },
  },
];

// Stage rules, the first row: where a path no screen serves lands.
const RULES = SCREENS[0];
const REPORT_PATHS = new Set(SCREENS.filter((row) => row.report).map((row) => row.path));

/**
 * The nav's entries for each group, in table order: one per label, linking to
 * the first row that carries it and lit for the screens of every row that does.
 *
 * @type {{ group: string, label: string, to: string, screens: string[] }[]}
 */
export const NAV = [];
for (const row of SCREENS) {
  if (!row.nav) continue;
  const entry = NAV.find((each) => each.group === row.nav.group && each.label === row.nav.label);
  if (entry) entry.screens.push(row.screen);
  else NAV.push({ ...row.nav, to: row.path, screens: [row.screen] });
}

/** The params a pattern takes from a path's segments, or null when it does not fit. */
function fit(pattern, segments) {
  const parts = pattern.split("/").filter(Boolean);
  const params = {};
  for (const [at, part] of parts.entries()) {
    if (part === "*") return params;
    if (at >= segments.length) return null;
    if (part.startsWith(":")) params[part.slice(1)] = segments[at];
    else if (part !== segments[at]) return null;
  }
  return parts.length === segments.length ? params : null;
}

/**
 * The screen a path shows and that screen's params, or null for a path no row
 * names. The retired `/fraud` prefix is read through (ModuleRoute redirects it
 * away before a screen shows), and empty segments from stray slashes are
 * skipped, so `/history/user/4384/` names the same person as without the slash.
 *
 * @param {string} pathname
 * @returns {{ screen: string, params: any } | null}
 */
export function screenAt(pathname) {
  const segments = String(pathname || "").replace(/^\/fraud(?=\/|$)/, "").split("/").filter(Boolean);
  for (const row of SCREENS) {
    for (const pattern of row.match || [row.path]) {
      const taken = fit(pattern, segments);
      if (taken) return { screen: row.screen, params: row.params ? row.params(taken) : {} };
    }
  }
  return null;
}

function reportParams(path, params) {
  const next = new URLSearchParams(params);
  if (!REPORT_PATHS.has(path)) return next;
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

/** decodeURIComponent that gives null, not a throw, for a broken escape like `%E0`. */
export function safeDecode(raw) {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

/**
 * The person or IHB History is showing, read off its path (`/history/user/4666`).
 * The label rides in the navigation state when the link that got here had one;
 * otherwise it is blank and the page names them from what it loads.
 */
export function historySubject(pathname, state = null) {
  const found = screenAt(pathname);
  const subject = found?.screen === "history" ? found.params.subject : null;
  if (!subject) return null;
  const given = state?.subject;
  const label = given && given.kind === subject.kind && String(given.id) === subject.id ? given.label || "" : "";
  return { ...subject, label };
}

/**
 * The photograph Workflow is showing: the subject the link carried, else the
 * image id in the path, else a `source_url` in the query.
 */
export function workflowSubject(location) {
  if (location.state?.subject) return location.state.subject;
  const found = screenAt(location.pathname);
  const imageId = found?.screen === "workflow" ? found.params.imageId : null;
  if (imageId !== null) return { image_id: imageId, label: imageId };
  const sourceUrl = new URLSearchParams(location.search).get("source_url");
  return sourceUrl ? { source_url: sourceUrl, label: sourceUrl } : null;
}

/** The screen a path shows; Stage rules for one no row names. */
export function screenFromLocation(pathname) {
  return screenAt(pathname)?.screen ?? RULES.screen;
}

export function routeFor(screen, options = {}) {
  const row = SCREENS.find((each) => each.screen === screen && each.path) || RULES;
  if (row.report) return reportUrl(row.path, options.filters || {}, options.hash || "");
  return row.to ? row.to(options) : row.path;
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
  // A path no screen serves lands on Stage rules, as the router's catch-all
  // sent it before App.tsx handed every path to the module.
  if (!screenAt(path)) return RULES.path;
  const target = /^\/report\//.test(path) ? reportUrl(path, params, hash) : path + search + hash;
  return target !== pathname + search + hash ? target : null;
}

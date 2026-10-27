const REPORT_SCREENS = new Set(["pipeline", "verdict", "stage", "intake"]);

export function screenFromLocation(pathname) {
  const path = pathname.replace(/^\/fraud(?=\/|$)/, "").replace(/^\/+|\/+$/g, "");
  if (path === "history") return "history";
  if (path === "decoy") return "decoy";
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
    const filters = new URLSearchParams(options.filters || {}).toString();
    return path + (filters ? "?" + filters : "") + (options.hash || "");
  }
  if (screen === "history") return "/history";
  if (screen === "decoy") return "/decoy";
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
    return routeFor("verdict", { filters: { pipeline_state: state, show: "all" } });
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
    return target.pathname + target.search + target.hash;
  }
  if (path === "/report/pipeline/intake") {
    const target = new URL(pipelineDestination("waiting"), "https://local.invalid");
    if (params.has("state")) target.searchParams.set("queue_state", params.get("state"));
    if (params.has("offset")) target.searchParams.set("queue_offset", params.get("offset"));
    return target.pathname + target.search + target.hash;
  }
  return path !== pathname ? path + search + hash : null;
}

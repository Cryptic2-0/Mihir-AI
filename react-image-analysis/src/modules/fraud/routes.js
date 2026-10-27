const REPORT_SCREENS = new Set(["pipeline", "verdict", "stage", "intake"]);

export function screenFromLocation(pathname) {
  const path = pathname.replace(/^\/fraud\/?/, "");
  if (path === "history") return "history";
  if (path === "decoy") return "decoy";
  if (path === "workflow" || path.startsWith("workflow/")) return "workflow";
  if (path === "report/pipeline/records") return "pipeline-records";
  if (path === "report/pipeline/intake") return "intake-queue";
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
  if (screen === "pipeline-records" || screen === "intake-queue") {
    const path = "/fraud/report/pipeline/" + (screen === "intake-queue" ? "intake" : "records");
    const filters = new URLSearchParams(options.filters || {}).toString();
    return path + (filters ? "?" + filters : "");
  }
  if (REPORT_SCREENS.has(screen)) return "/fraud/report/" + screen;
  if (screen === "history") return "/fraud/history";
  if (screen === "decoy") return "/fraud/decoy";
  if (screen === "workflow") {
    const id = options.subject?.image_id;
    return id ? "/fraud/workflow/" + encodeURIComponent(id) : "/fraud/workflow";
  }
  return "/fraud/rules";
}

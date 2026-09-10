const REPORT_SCREENS = new Set(["pipeline", "verdict", "review", "stage", "intake"]);

export function screenFromLocation(pathname) {
  const path = pathname.replace(/^\/fraud\/?/, "");
  if (path === "watch") return "watch";
  if (path === "history") return "history";
  if (path === "decoy") return "decoy";
  if (path === "workflow" || path.startsWith("workflow/")) return "workflow";
  if (path.startsWith("report/")) {
    const view = path.split("/")[1];
    return REPORT_SCREENS.has(view) ? view : "pipeline";
  }
  return "rules";
}

export function routeFor(screen, options = {}) {
  if (REPORT_SCREENS.has(screen)) return "/fraud/report/" + screen;
  if (screen === "watch") return "/fraud/watch";
  if (screen === "history") return "/fraud/history";
  if (screen === "decoy") return "/fraud/decoy";
  if (screen === "workflow") {
    const id = options.subject?.image_id;
    return id ? "/fraud/workflow/" + encodeURIComponent(id) : "/fraud/workflow";
  }
  return "/fraud/rules";
}

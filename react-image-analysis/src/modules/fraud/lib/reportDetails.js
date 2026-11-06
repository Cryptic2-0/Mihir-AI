/**
 * Which details a fraud employee report carries: the popup's rows, their defaults,
 * and the ticks remembered per browser.
 *
 * The keys are the route's `coverage` keys (`GET /history/fraud-employees/{emp_id}`),
 * so a row can say how many of an employee's frauds have it. `source` is where the
 * detail is read from: our own checks ("ours") or the CRM.
 */
export const STORAGE_KEY = "fraud-report-details-v1";

export const DETAIL_GROUPS = [
  {
    title: "The pair",
    rows: [
      { key: "strength", label: "How closely the photos match (%)", source: "ours", on: true },
      { key: "days", label: "Days apart", source: "ours", on: true },
      { key: "distance", label: "Distance between the two IHBs", source: "ours", on: true },
      { key: "copy", label: "File check: copy, edit or new photo", source: "ours", on: false },
    ],
  },
  {
    title: "Why it was flagged",
    rows: [
      { key: "reason", label: "The reason, in plain words", source: "ours", on: true },
      { key: "differs", label: "What differs between the photos", source: "ours", on: false },
      { key: "shows", label: "What the photo shows", source: "ours", on: false },
    ],
  },
  {
    title: "The employee",
    rows: [
      { key: "emp", label: "Code and whether still active", source: "CRM", on: true },
      { key: "empmore", label: "Manager, state, joining date", source: "CRM", on: false },
      { key: "activity", label: "Photos checked, flagged, visits filed", source: "ours", on: false },
    ],
  },
  {
    title: "The IHBs and sites",
    rows: [
      { key: "ihb", label: "Area and pin code", source: "CRM", on: true },
      { key: "steel", label: "Steel required", source: "CRM", on: false },
    ],
  },
  {
    title: "The visit",
    rows: [
      { key: "crm", label: "CRM's own photo review", source: "CRM", on: true },
      { key: "visit", label: "CRM visit id and time filed", source: "CRM", on: true },
      { key: "remarks", label: "What the employee typed (remarks)", source: "CRM", on: false },
    ],
  },
  {
    title: "Head office",
    rows: [
      { key: "ruling", label: "Ruling, who and when", source: "ours", on: true },
      { key: "note", label: "Head office's note", source: "ours", on: false },
      { key: "objection", label: "The employee's own objection", source: "ours", on: false },
    ],
  },
  {
    title: "Report",
    rows: [{ key: "summary", label: "Summary strip at the top", source: "ours", on: true }],
  },
];

const ROWS = DETAIL_GROUPS.flatMap((group) => group.rows);

export function defaultTicks() {
  return Object.fromEntries(ROWS.map((row) => [row.key, row.on]));
}

function defaultStorage() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** The defaults, overlaid with what this browser remembers. Storage can be blocked or hold rubbish. */
export function loadTicks(storage = defaultStorage()) {
  const ticks = defaultTicks();
  try {
    const stored = JSON.parse(storage.getItem(STORAGE_KEY));
    for (const key of Object.keys(ticks)) {
      if (typeof stored?.[key] === "boolean") ticks[key] = stored[key];
    }
  } catch {
    return defaultTicks();
  }
  return ticks;
}

export function saveTicks(ticks, storage = defaultStorage()) {
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify(ticks));
  } catch {
    // A blocked store costs the person their remembered ticks, nothing else.
  }
}

/**
 * How one popup row stands for this employee: how many frauds have it, and whether
 * it can be ticked at all. A CRM row is out while the CRM could not be read.
 */
export function rowState(key, coverage, crmOk) {
  const row = ROWS.find((one) => one.key === key);
  const found = coverage?.[key] || { have: 0, of: 0 };
  const crmDown = row?.source === "CRM" && crmOk === false;
  const empty = found.have === 0 || crmDown;
  let reason = "";
  if (crmDown) reason = "The CRM could not be read";
  else if (found.have === 0) reason = "Nothing on file for these frauds";
  return { have: found.have, of: found.of, empty, reason };
}

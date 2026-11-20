/**
 * The pieces of a list screen's "Download PDF" that are not drawing: the names
 * its entries are written with, and whether its photographs have arrived.
 */
import { EMPTY } from "./format.js";
import { NAME_BATCH } from "./verdictCsv.js";

const ids = (rows, pick) => [...new Set(
  rows.flatMap((r) => (pick ? pick(r) : [])).map((id) => String(id ?? "").trim()),
)].filter(Boolean);

/**
 * `{users, dealers}` maps of id to name, for every id `pick.users(row)` and
 * `pick.dealers(row)` name across `rows`. `lookup(users, dealers)` is one
 * `/history/names` call; each list goes `batch` ids a call.
 */
export async function lookupNames(rows, pick, lookup, { batch = NAME_BATCH } = {}) {
  const users = ids(rows, pick.users);
  const dealers = ids(rows, pick.dealers);
  const names = { users: {}, dealers: {} };
  for (let at = 0; at < Math.max(users.length, dealers.length); at += batch) {
    const got = (await lookup(users.slice(at, at + batch), dealers.slice(at, at + batch))) || {};
    Object.assign(names.users, got.users || {});
    Object.assign(names.dealers, got.dealers || {});
  }
  return names;
}

/** "Asha Rao (4447)"; the id alone when its name is not known; a dash for no id. */
export function nameAndId(names, id) {
  const key = String(id ?? "").trim();
  if (!key) return EMPTY;
  const name = (names || {})[key];
  return name ? `${name} (${key})` : key;
}

/**
 * How many of the photographs in `node` have finished, out of how many: loaded,
 * or failed (a broken image, or EvidenceImage's "Photograph unavailable"). An
 * `<img>` with no `src` yet is a protected photo whose bytes are still coming.
 */
export function photosLoaded(node) {
  if (!node) return { done: 0, of: 0, failed: 0 };
  const images = [...node.querySelectorAll("img")];
  const gone = node.querySelectorAll('span[role="img"]').length;
  let done = 0;
  let failed = gone;
  for (const image of images) {
    if (!image.getAttribute("src") || !image.complete) continue;
    done += 1;
    if (!image.naturalWidth) failed += 1;
  }
  return { done: done + gone, of: images.length + gone, failed };
}

const key = (id) => String(id ?? "").trim();

/**
 * The rows split by field employee, `employeeOf(row)` saying whose each is.
 * In `order` -- the Employees view's list for the same filters, most rows first
 * -- then anyone it did not name by how many rows they have, and rows with no
 * employee last. Each group carries its Employees-view line as `stats` (null
 * when the view did not name it).
 */
export function groupByEmployee(rows, employeeOf, order) {
  const groups = new Map();
  for (const row of rows) {
    const id = key(employeeOf(row));
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(row);
  }
  const stats = new Map((order || []).map((one) => [key(one.emp_id), one]));
  const rank = new Map((order || []).map((one, at) => [key(one.emp_id), at]));
  return [...groups.entries()]
    .map(([id, list]) => ({ emp_id: id, rows: list, stats: stats.get(id) || null }))
    .sort((a, b) => {
      if (!a.emp_id !== !b.emp_id) return a.emp_id ? -1 : 1;
      const ra = rank.has(a.emp_id) ? rank.get(a.emp_id) : Infinity;
      const rb = rank.has(b.emp_id) ? rank.get(b.emp_id) : Infinity;
      if (ra !== rb) return ra - rb;
      return b.rows.length - a.rows.length || a.emp_id.localeCompare(b.emp_id);
    });
}

/**
 * A pipeline funnel (`GET /pipeline`'s `counts`, or one employee's from
 * `/pipeline/employees`) as headline figures: what was processed and where it
 * ended. Never what it cost.
 */
export function funnelTiles(counts) {
  if (!counts) return [];
  const n = (state) => Number(counts[state]) || 0;
  return [
    { label: "Photos processed", value: n("total") },
    { label: "Turned away at intake", value: n("held") },
    { label: "Flagged, waiting on head office", value: n("in_review"), tone: "bad" },
    { label: "Confirmed fraud", value: n("closed"), tone: "bad" },
    { label: "Passed the fraud check", value: n("cleared") + n("staged") },
    { label: "Still being checked", value: n("described") + n("queued_fraud") + n("released") },
    { label: "Not an image", value: n("rejected_local") },
  ];
}

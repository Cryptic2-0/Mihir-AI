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

/**
 * Turning one stored value into one cell of text.
 *
 * The rule the whole app hangs on: **a null is an em dash, never a blank
 * cell.** A field the stored record has no value for is a field that was
 * skipped, not a field that disagreed, and a blank cell reads as the second.
 */

export const EMPTY = "—";

export function humanize(value) {
  if (value === null || value === undefined) return EMPTY;
  const text = String(value).replace(/_/g, " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** An ISO timestamp as `YYYY-MM-DD HH:MM`, or whatever it already was. */
export function shortDate(value) {
  if (!value) return EMPTY;
  const text = String(value);
  if (text.length >= 16 && text.includes("T")) {
    return `${text.slice(0, 10)} ${text.slice(11, 16)}`;
  }
  return text;
}

export function dayOnly(value) {
  const text = shortDate(value);
  return text === EMPTY ? text : text.slice(0, 10);
}

export function fmt(value, kind) {
  if (value === null || value === undefined || value === "") return EMPTY;
  if (kind === "bool") return value === true || value === "true" ? "Yes" : "No";
  if (kind === "list") {
    if (!Array.isArray(value)) return String(value);
    return value.length ? value.map(humanize).join(", ") : "none";
  }
  if (kind === "score") return typeof value === "number" ? value.toFixed(4) : String(value);
  if (kind === "date") return shortDate(value);
  if (kind === "rank") return `#${value}`;
  if (kind === "enum") return humanize(value);
  if (kind === "num") {
    if (typeof value !== "number") return String(value);
    // Costs are fractions of a cent; rounding them to two places would print
    // every one of them as $0.00.
    if (Math.abs(value) < 1 && value !== 0) return value.toFixed(6);
    return value.toLocaleString("en-US");
  }
  return String(value);
}

/** Whether two stored values are the same. Arrays compare by contents. */
export function same(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    return JSON.stringify(a || []) === JSON.stringify(b || []);
  }
  return a === b;
}

export function usd(value, places = 4) {
  const number = Number(value || 0);
  return `$${number.toFixed(places)}`;
}

export function count(value) {
  return Number(value || 0).toLocaleString("en-US");
}

/** A signed S3 link, shortened to the part a person recognises. */
export function shortUrl(value) {
  if (!value) return EMPTY;
  const path = String(value).split("?", 1)[0];
  const tail = path.slice(path.lastIndexOf("/image/"));
  return tail && tail !== path ? `…${tail}` : path;
}

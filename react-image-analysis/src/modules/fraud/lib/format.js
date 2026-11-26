/**
 * Turning one stored value into one cell of text.
 *
 * The rule the whole app hangs on: **a null is an em dash, never a blank
 * cell.** A field the stored record has no value for is a field that was
 * skipped, not a field that disagreed, and a blank cell reads as the second.
 */

export const EMPTY = "—";

/**
 * What a row waiting on head office is called. "Challenged" is a person arguing a
 * photograph past the door; one the checks flagged is not challenged, it waits.
 */
export function waitingWord(row) {
  return row && row.challenged ? "Challenged" : "Awaiting approval";
}

export function humanize(value) {
  if (value === null || value === undefined) return EMPTY;
  const text = String(value).replace(/_/g, " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * A timestamp as `YYYY-MM-DD HH:MM`, or whatever it already was.
 *
 * Two separators, because two sources. An ISO timestamp written by this service
 * uses `T`; `entry_timestamp` comes straight out of MySQL as
 * `2026-07-14 09:41:22` and used to fall through untrimmed, printing seconds no
 * decision on these screens is taken at.
 */
export function shortDate(value) {
  if (!value) return EMPTY;
  const text = String(value);
  if (text.length >= 16 && (text[10] === "T" || text[10] === " ")) {
    return `${text.slice(0, 10)} ${text.slice(11, 16)}`;
  }
  return text;
}

export function dayOnly(value) {
  const text = shortDate(value);
  return text === EMPTY ? text : text.slice(0, 10);
}

/**
 * When a visit was filed, only when `entry_timestamp` falls on the visit's own day.
 *
 * The CRM column is ON UPDATE CURRENT_TIMESTAMP -- it is when the row was last
 * touched -- and a bulk update on 2026-10-14 stamped that afternoon on visits
 * filed back to 2023. A timestamp from another day says nothing about the visit.
 */
export function filedAt(stamp, visitDay) {
  const text = shortDate(stamp);
  const day = visitDay ? String(visitDay).slice(0, 10) : "";
  if (text === EMPTY || !day) return text;
  return text.slice(0, 10) === day ? text : EMPTY;
}

/**
 * A distance in metres, at the precision a reviewer can act on.
 *
 * Under a kilometre reads in metres, above it in kilometres — "43,180 m" is a
 * number you have to divide before it means anything, and the decision the
 * column exists for ("same site, or two different towns?") is made at that
 * scale. Below 10 m is "same spot": a consumer GPS fix is not accurate enough
 * to distinguish 3 m from 7 m, and printing either invites a conclusion the
 * data cannot support.
 */
export function metres(value) {
  if (value === null || value === undefined || value === "") return EMPTY;
  const number = Number(value);
  if (!Number.isFinite(number)) return EMPTY;
  if (number < 10) return "same spot";
  if (number < 1000) return `${Math.round(number)} m`;
  if (number < 100000) return `${(number / 1000).toFixed(1)} km`;
  return `${Math.round(number / 1000).toLocaleString("en-US")} km`;
}

/** A gap in days, worded rather than numbered at the two ends that matter. */
export function days(value) {
  if (value === null || value === undefined || value === "") return EMPTY;
  const number = Number(value);
  if (!Number.isFinite(number)) return EMPTY;
  if (number === 0) return "same day";
  if (number === 1) return "1 day";
  return `${Math.round(number).toLocaleString("en-US")} days`;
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
  if (kind === "distance") return metres(value);
  if (kind === "days") return days(value);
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

/**
 * The earliest visit this service looks at, in the spelling a `<input type=date>`
 * wants.
 *
 * The server is the enforcer — `DB_MIN_DATE` is applied in SQL to every read that
 * selects rows, so a window reaching further back is silently raised to it rather
 * than honoured. This is the same date on the near side of the wire, so the date
 * pickers refuse what the server would have ignored: a reviewer who picks January
 * and gets June's rows back has been answered a question they did not ask.
 *
 * Keep it equal to `DB_MIN_DATE` -- `db_min_date` in the API's app/config.py.
 * 1 April 2026, the start of the financial year: nothing before it is brought in.
 */
export const MIN_DATE = "2026-04-01";

/** A date clamped to `MIN_DATE`, for the case a stale value gets in. */
export function notBefore(value) {
  return value && value < MIN_DATE ? MIN_DATE : value;
}

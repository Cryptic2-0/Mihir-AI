/**
 * The month graph's fixed window, and the helpers that fill it.
 *
 * **The graph always draws twelve months: April 2026 to March 2027.** The server sends
 * only the run from a subject's first filing to their last, so a graph drawn straight
 * off it changes width with the person -- three bars for somebody who started in
 * September, fifteen for somebody else -- and two people cannot be read side by side.
 * Twelve fixed slots are the financial year, the same on every page, with the months
 * nobody filed in drawn as hairlines and the months still to come drawn as such.
 *
 * Change `YEAR_START` when the next financial year begins. It is one constant, kept
 * apart from `MIN_DATE` on purpose: that is the earliest visit this service reads, this
 * is the stretch of the calendar the graph shows.
 */

export const YEAR_START = "2026-04";
export const YEAR_MONTHS = 12;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** `2026-06` as `Jun`, or `Jun 2026` when `long`. Anything else comes back as it was. */
export function monthWord(stamp, long = false) {
  const [year, month] = String(stamp || "").split("-");
  const name = MONTHS[Number(month) - 1];
  if (!name) return stamp || "—";
  return long ? `${name} ${year}` : name;
}

/**
 * Rows in runs by the month they were filed, in the order they came.
 *
 * Neighbours only: the list is already sorted by date, and a month that comes up again
 * after another one is a second run under its own header rather than a merge that would
 * put a row away from its neighbours. A row with no usable date is a run of its own
 * (`month: ""`), never folded into a real month.
 */
export function groupByMonth(rows, pick = (row) => row.visit_date || row.entry_timestamp) {
  const groups = [];
  for (const row of rows || []) {
    const stamp = String(pick(row) || "").slice(0, 7);
    const month = /^\d{4}-\d{2}$/.test(stamp) ? stamp : "";
    const last = groups[groups.length - 1];
    if (last && last.month === month) last.rows.push(row);
    else groups.push({ month, rows: [row] });
  }
  return groups;
}

/** `YYYY-MM` for each of `length` months from `start`, stepping over the new year. */
export function yearMonths(start = YEAR_START, length = YEAR_MONTHS) {
  const [firstYear, firstMonth] = start.split("-").map(Number);
  return Array.from({ length }, (_, index) => {
    const at = firstMonth - 1 + index;
    const year = firstYear + Math.floor(at / 12);
    const month = (at % 12) + 1;
    return `${year}-${String(month).padStart(2, "0")}`;
  });
}

function stampOf(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

/**
 * The twelve slots, each with what the server knows of that month.
 *
 * `outside` is the visits the server counted in months the window does not show. They
 * are not drawn, and the caller says so in words rather than letting a graph that
 * adds up to less than the page's total go unexplained.
 *
 * @param months  `months` from `GET /history/.../breakdown`, or nothing.
 * @param today   Injectable so the "still to come" test does not depend on the clock.
 */
export function fillYear(months, { today = new Date(), start = YEAR_START, length = YEAR_MONTHS } = {}) {
  const window = yearMonths(start, length);
  const known = new Map((months || []).map((one) => [one.month, one]));
  const now = stampOf(today);
  const slots = window.map((month) => {
    const one = known.get(month) || {};
    return {
      month,
      visits: Number(one.visits || 0),
      examined: Number(one.examined || 0),
      refused: Number(one.refused || 0),
      flagged: Number(one.flagged || 0),
      future: month > now,
    };
  });
  const shown = new Set(window);
  const outside = (months || [])
    .filter((one) => !shown.has(one.month))
    .reduce((sum, one) => sum + Number(one.visits || 0), 0);
  return { slots, outside };
}

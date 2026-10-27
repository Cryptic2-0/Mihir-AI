/**
 * One table, used by all three screens.
 *
 * It carries three rules that are easy to get wrong somewhere else:
 *
 * 1. **A null is an em dash, never a blank cell.** A field the stored record has no
 *    value for was skipped, not disagreed with, and a blank reads as the second.
 *    `fmt` does this; the styling here only greys it.
 * 2. **The query row is pinned and never sorted.** It is the thing every other row is
 *    being compared against, so it stays at the top whatever column the reviewer
 *    sorts by.
 * 3. **A difference is marked on the cell, not coloured in.** An inset rule in the
 *    primary — the app has one accent and this is it, so a differing field is found
 *    the same way every other "look here" is found.
 */
import { badgeClass } from "./ui.jsx";
import { fmt, same } from "../lib/format.js";

const RIGHT_KINDS = new Set(["num", "score", "rank"]);

// The panel's table: 12px medium type in 40px rows, under a slate-50 band of bold
// uppercase headings. The rules between rows are `border-divider` (slate-100), not
// `border-border`: at 55 columns the darker grey turns the table into a drawn grid,
// and what a reviewer is scanning is the numbers.
const CELL_BASE =
  "h-10 px-4 border-b border-divider align-middle max-w-80 overflow-hidden text-ellipsis";

function align(kind) {
  if (RIGHT_KINDS.has(kind)) return "text-right";
  if (kind === "bool") return "text-center";
  return "text-left";
}

function cellClass(kind, pinned, rowFill) {
  const parts = [CELL_BASE, align(kind)];
  if (RIGHT_KINDS.has(kind)) parts.push("font-mono tabular-nums");
  if (kind === "id" || kind === "date") parts.push("font-mono text-muted-foreground");
  if (kind === "bool") parts.push("text-muted-foreground");
  // The pinned column scrolls under nothing, so it needs an opaque fill of its own --
  // otherwise the cells it passes show through it. It takes the ROW's fill, chosen
  // once by the caller: two `bg-*` utilities on one cell are resolved by their order
  // in the stylesheet rather than in the attribute, so `bg-card` here and
  // `bg-primary/10` appended by the caller is a coin toss over which one paints.
  if (pinned) parts.push(`sticky left-0 z-[1] border-r border-divider ${rowFill || "bg-card"}`);
  return parts;
}

function headClass(kind, pinned, active) {
  const parts = [
    "sticky top-0 px-4 py-3 bg-subtle border-b border-border align-bottom",
    "text-[11px] font-bold uppercase tracking-wider whitespace-nowrap cursor-pointer select-none",
    align(kind),
    pinned ? "z-[3] left-0 border-r border-divider" : "z-[2]",
    active ? "text-foreground" : "text-muted-foreground hover:text-foreground",
  ];
  return parts.join(" ");
}

/** Sort a copy of `rows`. Nulls sink, whichever direction is asked for. */
export function sortRows(rows, sort) {
  if (!sort || !sort.key) return rows.slice();
  const key = sort.key;
  const direction = sort.dir === "asc" ? 1 : -1;
  return rows.slice().sort((a, b) => {
    let x = a[key];
    let y = b[key];
    if (x === null || x === undefined) return 1;
    if (y === null || y === undefined) return -1;
    if (Array.isArray(x)) x = x.join("; ");
    if (Array.isArray(y)) y = y.join("; ");
    if (typeof x === "boolean") {
      x = x ? 1 : 0;
      y = y ? 1 : 0;
    }
    if (typeof x === "number") return (x - y) * direction;
    return String(x).localeCompare(String(y)) * direction;
  });
}

/** Toggle a sort: same column flips desc→asc, a new column starts desc. */
export function nextSort(current, key) {
  const dir = current.key === key && current.dir === "desc" ? "asc" : "desc";
  return { key, dir };
}

export default function DataTable({
  columns,
  rows,
  sort,
  onSort,
  onSelectRow,
  rowKey,
  /** A row object whose values every other row is compared against. */
  diffAgainst,
  /** Pinned above the sort, and never marked as differing from itself. */
  queryRow,
  /**
   * Drops the stored field name printed under each heading.
   *
   * That subtitle is there for the wide tables, where the column a reviewer is
   * reading and the field an engineer would grep for have to be the same thing on
   * screen. On a four-column worklist it is the opposite: `progress_note` under
   * "Why" is machinery on a screen whose whole point is that it shows none.
   */
  plain,
  maxHeight = "60vh",
  emptyMessage = "Nothing to show yet.",
}) {
  const body = sortRows(rows, sort);
  const all = queryRow ? [queryRow, ...body] : body;

  return (
    <div className="scroll-thin overflow-auto rounded-b-2xl" style={{ maxHeight }}>
      <table className="w-full border-separate border-spacing-0 text-xs font-medium whitespace-nowrap">
        <thead>
          <tr>
            {columns.map((column, index) => {
              const [name, kind, label] = column;
              const active = sort && sort.key === name;
              const arrow = active ? (sort.dir === "asc" ? " ↑" : " ↓") : "";
              return (
                <th
                  key={name}
                  title={plain ? label || name : name}
                  onClick={onSort ? () => onSort(name) : undefined}
                  className={headClass(kind, index === 0, active)}
                >
                  <span
                    className={`flex flex-col gap-px ${
                      RIGHT_KINDS.has(kind)
                        ? "items-end"
                        : kind === "bool"
                          ? "items-center"
                          : "items-start"
                    }`}
                  >
                    <span>
                      {label || name}
                      {arrow}
                    </span>
                    {/* The stored field name under the human label, so the column a
                        reviewer is reading and the field an engineer would grep for
                        are the same thing on screen. Off on a `plain` table — see
                        the prop. */}
                    {!plain && (
                      <span className="font-mono text-[9.5px] font-normal normal-case tracking-normal text-muted-foreground/70">
                        {name}
                      </span>
                    )}
                  </span>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {all.length === 0 && (
            <tr>
              <td
                colSpan={columns.length}
                className="px-4 py-7 text-center text-muted-foreground border-b border-divider"
              >
                {emptyMessage}
              </td>
            </tr>
          )}
          {all.map((row, rowIndex) => {
            const isQuery = row === queryRow;
            const clickable = !isQuery && !!onSelectRow;
            return (
              <tr
                key={rowKey ? rowKey(row, rowIndex) : rowIndex}
                onClick={clickable ? () => onSelectRow(row) : undefined}
                className={clickable ? "cursor-pointer transition-colors hover:[&>td]:bg-subtle" : undefined}
              >
                {columns.map((column, columnIndex) => {
                  // A fourth element is an optional cell renderer, for the one
                  // kind of column `fmt` cannot produce: a control. Side by side
                  // pins a thumbnail and a compare button in its first column,
                  // and the alternative to this hook was a second table that
                  // re-implemented sorting, pinning and the em dash rule.
                  const [name, kind, , render] = column;
                  const raw = row[name];
                  const isBadge =
                    kind === "badge" && raw !== null && raw !== undefined && raw !== "";
                  // Decided once for the whole row, so the pinned column and the cells
                  // scrolling behind it always agree.
                  const rowFill = isQuery ? "bg-subtle" : row.__selected ? "bg-primary/10" : "";
                  const classes = cellClass(kind, columnIndex === 0, rowFill);
                  const differs =
                    diffAgainst &&
                    !isQuery &&
                    diffAgainst[name] !== undefined &&
                    !same(raw, diffAgainst[name]);

                  if (columnIndex !== 0 && rowFill) classes.push(rowFill);
                  if (isQuery) {
                    classes.push("font-medium border-b-2 border-b-muted-foreground/30");
                  }
                  if (differs) {
                    classes.push("shadow-[inset_2px_0_0_var(--primary)] font-medium text-foreground");
                  }
                  if ((raw === null || raw === undefined || raw === "") && !isBadge) {
                    classes.push("text-muted-foreground");
                  }

                  return (
                    <td
                      key={name}
                      className={classes.join(" ")}
                      // A drawn cell with no value of its own (a column the page
                      // computes) has nothing to say on hover; "—" read as a fault.
                      title={render && !isBadge && (raw === null || raw === undefined || raw === "")
                        ? undefined
                        : isBadge ? String(raw) : fmt(raw, kind)}
                    >
                      {render ? (
                        render(row)
                      ) : isBadge ? (
                        <span className={badgeClass(raw)}>{String(raw).replace(/_/g, " ")}</span>
                      ) : (
                        <span>{fmt(raw, kind)}</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/**
 * One table, used by all three screens.
 *
 * It carries three rules that are easy to get wrong somewhere else:
 *
 * 1. **A null is an em dash, never a blank cell.** A field the stored record
 *    has no value for was skipped, not disagreed with, and a blank reads as
 *    the second. `fmt` does this; the styling here only greys it.
 * 2. **The query row is pinned and never sorted.** It is the thing every other
 *    row is being compared against, so it stays at the top whatever column the
 *    reviewer sorts by.
 * 3. **A difference is marked on the cell, not coloured in.** An inset rule in
 *    the accent, because red already means "duplicate" everywhere else in this
 *    app and a red cell that only meant "different" would say the wrong thing.
 */
import { badgeStyle } from "./Bits.jsx";
import { fmt, same } from "../lib/format.js";
import { MONO } from "../theme.js";

const RIGHT_KINDS = new Set(["num", "score", "rank"]);

function cellStyle(kind, pinned) {
  const style = {
    height: "40px",
    padding: "0 14px",
    borderBottom: "1px solid var(--vv-border)",
    color: "var(--vv-text)",
    verticalAlign: "middle",
    maxWidth: "320px",
    overflow: "hidden",
    textOverflow: "ellipsis",
  };
  if (RIGHT_KINDS.has(kind)) {
    style.textAlign = "right";
    style.fontFamily = MONO;
    style.fontVariantNumeric = "tabular-nums";
  }
  if (kind === "id" || kind === "date") {
    style.fontFamily = MONO;
    style.color = "var(--vv-muted)";
  }
  if (kind === "bool") {
    style.textAlign = "center";
    style.color = "var(--vv-muted)";
  }
  if (pinned) {
    style.position = "sticky";
    style.left = 0;
    style.zIndex = 1;
    style.background = "var(--vv-surface)";
    style.borderRight = "1px solid var(--vv-border)";
  }
  return style;
}

function headStyle(kind, pinned, active) {
  return {
    position: "sticky",
    top: 0,
    zIndex: pinned ? 3 : 2,
    background: "var(--vv-sunken)",
    borderBottom: "1px solid var(--vv-border)",
    padding: "6px 14px",
    height: "46px",
    textAlign: RIGHT_KINDS.has(kind) ? "right" : kind === "bool" ? "center" : "left",
    fontSize: "11px",
    fontWeight: 600,
    letterSpacing: ".03em",
    textTransform: "uppercase",
    color: active ? "var(--vv-accent)" : "var(--vv-muted)",
    cursor: "pointer",
    userSelect: "none",
    whiteSpace: "nowrap",
    verticalAlign: "bottom",
    ...(pinned ? { left: 0, borderRight: "1px solid var(--vv-border)" } : {}),
  };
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
  maxHeight = "60vh",
  emptyMessage = "Nothing to show yet.",
}) {
  const body = sortRows(rows, sort);
  const all = queryRow ? [queryRow, ...body] : body;

  return (
    <div
      className="vv-scroll"
      style={{ overflow: "auto", maxHeight, borderRadius: "0 0 16px 16px" }}
    >
      <table
        style={{
          width: "100%",
          borderCollapse: "separate",
          borderSpacing: 0,
          fontSize: "12px",
          whiteSpace: "nowrap",
        }}
      >
        <thead>
          <tr>
            {columns.map((column, index) => {
              const [name, kind, label] = column;
              const active = sort && sort.key === name;
              const arrow = active ? (sort.dir === "asc" ? " ↑" : " ↓") : "";
              return (
                <th
                  key={name}
                  title={name}
                  onClick={onSort ? () => onSort(name) : undefined}
                  style={headStyle(kind, index === 0, active)}
                >
                  <span
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: "1px",
                      alignItems: RIGHT_KINDS.has(kind)
                        ? "flex-end"
                        : kind === "bool"
                          ? "center"
                          : "flex-start",
                    }}
                  >
                    <span>
                      {label || name}
                      {arrow}
                    </span>
                    {/* The stored field name under the human label, so the
                        column a reviewer is reading and the field an engineer
                        would grep for are the same thing on screen. */}
                    <span
                      style={{
                        fontFamily: MONO,
                        fontSize: "9.5px",
                        fontWeight: 400,
                        color: "var(--vv-faint)",
                        letterSpacing: 0,
                      }}
                    >
                      {name}
                    </span>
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
                style={{
                  padding: "28px 16px",
                  textAlign: "center",
                  color: "var(--vv-faint)",
                  borderBottom: "1px solid var(--vv-border)",
                }}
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
                className={clickable ? "vv-row-selectable" : undefined}
                onClick={clickable ? () => onSelectRow(row) : undefined}
              >
                {columns.map((column, columnIndex) => {
                  const [name, kind] = column;
                  const raw = row[name];
                  const isBadge = kind === "badge" && raw !== null && raw !== undefined && raw !== "";
                  const style = cellStyle(kind, columnIndex === 0);

                  if (clickable) style.cursor = "pointer";
                  if (isQuery) {
                    style.background = "var(--vv-sunken)";
                    style.fontWeight = 500;
                    style.borderBottom = "2px solid var(--vv-border-strong)";
                  } else if (row.__selected) {
                    style.background = "var(--vv-accent-subtle)";
                  }
                  if (
                    diffAgainst &&
                    !isQuery &&
                    diffAgainst[name] !== undefined &&
                    !same(raw, diffAgainst[name])
                  ) {
                    style.boxShadow = "inset 2px 0 0 var(--vv-accent)";
                    style.color = "var(--vv-text)";
                    style.fontWeight = 500;
                  }
                  if ((raw === null || raw === undefined || raw === "") && !isBadge) {
                    style.color = "var(--vv-faint)";
                  }

                  return (
                    <td key={name} style={style} title={isBadge ? String(raw) : fmt(raw, kind)}>
                      {isBadge ? (
                        <span style={badgeStyle(raw)}>{String(raw).replace(/_/g, " ")}</span>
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

/**
 * The four components that carry a rule.
 *
 * Everything else in this system is a class in system.css and needs no
 * JavaScript. These four exist because each one enforces a decision that markup
 * alone cannot, and re-implementing any of them is how the decision gets lost:
 *
 *   Cell         a null is an em dash, never a blank
 *   ScoreReadout a similarity is reported, never turned into a verdict
 *   ImageFrame   contain, never cover
 *   MixBar       a share of a whole, with the whole stated
 *
 * They depend on tokens.css + system.css and nothing else — no state library,
 * no CSS-in-JS. The shipped app in `frontend/` uses inline styles over the same
 * tokens; either is fine, and the rules are the same in both.
 */

/** A null is an em dash. Everything else formats by kind. */
export function formatValue(value, kind) {
  if (value === null || value === undefined || value === "") return "—";
  if (kind === "bool") return value === true || value === "true" ? "Yes" : "No";
  if (kind === "list") {
    if (!Array.isArray(value)) return String(value);
    return value.length ? value.map((item) => humanize(item)).join(", ") : "none";
  }
  if (kind === "score") return typeof value === "number" ? value.toFixed(4) : String(value);
  if (kind === "rank") return `#${value}`;
  if (kind === "enum") return humanize(value);
  if (kind === "date") {
    const text = String(value);
    return text.includes("T") ? `${text.slice(0, 10)} ${text.slice(11, 16)}` : text;
  }
  if (kind === "num") {
    if (typeof value !== "number") return String(value);
    // Costs are fractions of a cent; two decimal places would print every one
    // of them as $0.00.
    if (Math.abs(value) < 1 && value !== 0) return value.toFixed(6);
    return value.toLocaleString("en-US");
  }
  return String(value);
}

export function humanize(value) {
  if (value === null || value === undefined) return "—";
  const text = String(value).replace(/_/g, " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Whether two stored values are the same. Arrays compare by contents. */
export function sameValue(a, b) {
  if (Array.isArray(a) || Array.isArray(b)) {
    return JSON.stringify(a || []) === JSON.stringify(b || []);
  }
  return a === b;
}

/**
 * One table cell.
 *
 * Two rules live here. **A null is an em dash, never a blank cell** — a field
 * the stored record has no value for was skipped, not disagreed with, and an
 * empty cell reads as the second. And **a difference is marked, not coloured
 * in**: `.vv-diff` is an inset accent rule, because red already means "error"
 * everywhere else in this product.
 */
export function Cell({ value, kind = "text", compareTo, mark = true, pinned }) {
  const empty = value === null || value === undefined || value === "";
  const differs =
    mark && compareTo !== undefined && !sameValue(value, compareTo);

  const classes = [`vv-col-${kind}`];
  if (empty) classes.push("vv-null");
  if (differs) classes.push("vv-diff");

  const text = formatValue(value, kind);

  if (kind === "badge" && !empty) {
    const word = String(value).toLowerCase();
    const variant = ["success", "partial", "error"].includes(word) ? word : null;
    return (
      <td className={classes.join(" ")} title={String(value)}>
        <span className={`vv-badge${variant ? ` vv-badge--${variant}` : ""}`}>
          {String(value).replace(/_/g, " ")}
        </span>
      </td>
    );
  }

  return (
    <td className={classes.join(" ")} title={text} data-pinned={pinned || undefined}>
      {text}
    </td>
  );
}

/** A sortable header. The stored field name goes under the human label. */
export function HeadCell({ name, label, kind = "text", sort, onSort }) {
  const active = sort && sort.key === name;
  return (
    <th
      className={`vv-col-${kind}`}
      aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}
      onClick={onSort ? () => onSort(name) : undefined}
      title={name}
    >
      <span>
        <span>
          {label || name}
          {active ? (sort.dir === "asc" ? " ↑" : " ↓") : ""}
        </span>
        <small>{name}</small>
      </span>
    </th>
  );
}

/**
 * The number a match screen is about.
 *
 * **A similarity is reported, not judged.** The score is the headline; whether
 * it cleared the threshold is a badge next to it, in the caller's own words,
 * and the two are never merged into a single word like "duplicate". The call on
 * what a 0.94 means belongs to the reviewer, and this component is built so
 * that it cannot quietly make it for them.
 */
export function ScoreReadout({ score, threshold, message, chips = [] }) {
  const cleared = score !== null && threshold !== undefined && score >= threshold;
  return (
    <div className="vv-panel" style={{ padding: "var(--vv-space-5)" }}>
      <div className="vv-row" style={{ gap: "var(--vv-space-6)", alignItems: "center" }}>
        <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
          <span className="vv-label">Closest similarity</span>
          <span className="vv-hero-num">{score === null ? "—" : score.toFixed(4)}</span>
        </div>
        <div style={{ width: 1, alignSelf: "stretch", background: "var(--vv-border)" }} />
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--vv-space-1)", flex: 1, minWidth: 220 }}>
          <p className="vv-prose">{message}</p>
          <div className="vv-row" style={{ gap: "var(--vv-space-2)" }}>
            {threshold !== undefined && (
              /* The score is never shown without the bar it was read against:
                 0.94 is meaningless, 0.94 against a 0.90 bar is a finding. */
              <span className={`vv-badge vv-badge--${cleared ? "success" : "error"}`}>
                {cleared ? "above" : "below"} the {threshold.toFixed(2)} threshold
              </span>
            )}
            {chips.map((chip) => (
              <span className="vv-chip" key={chip.key}>
                <span className="vv-chip__key">{chip.key}</span>
                <span className="vv-chip__val">{chip.value ?? "—"}</span>
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * One photograph, in a frame.
 *
 * **contain, never cover.** Two selfies compared side by side have to be the
 * same size on the same ground; a crop makes the comparison one between two
 * framings rather than two photographs, which is exactly the judgement this
 * screen exists to support.
 */
export function ImageFrame({ src, alt = "", tag, rank, closest, square }) {
  return (
    <div className={`vv-frame${square ? " vv-frame--square" : ""}`}>
      {src ? (
        <img src={src} alt={alt} />
      ) : (
        <svg viewBox="0 0 90 120" role="img" aria-label={alt || "No image"}>
          <rect width="90" height="120" fill="currentColor" opacity="0.06" />
          <circle cx="45" cy="44" r="16" fill="currentColor" opacity="0.22" />
          <path d="M13 108c0-19 14-30 32-30s32 11 32 30z" fill="currentColor" opacity="0.22" />
        </svg>
      )}
      {tag && <span className="vv-frame__tag">{tag}</span>}
      {rank && (
        <span className={`vv-frame__rank${closest ? " vv-frame__rank--closest" : ""}`}>{rank}</span>
      )}
    </div>
  );
}

/**
 * One share of a whole.
 *
 * The percentage is always drawn next to the bar, and the caller is expected to
 * state what the whole was underneath — a bar at 67% of an unnamed total is
 * decoration.
 */
export function MixBar({ label, share, mono, framed }) {
  const pct = `${Math.round((share || 0) * 100)}%`;
  return (
    <div className="vv-mix">
      <div className="vv-mix__head">
        <span className={`vv-mix__key${mono ? " vv-mono" : ""}`}>{label}</span>
        <span className="vv-mix__pct">{pct}</span>
      </div>
      <div className={`vv-bar${framed ? " vv-bar--framed" : ""}`}>
        <div className="vv-bar__fill" style={{ width: pct }} />
      </div>
    </div>
  );
}

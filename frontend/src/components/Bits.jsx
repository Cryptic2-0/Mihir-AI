/**
 * The small pieces every screen is built out of.
 *
 * All of them read `--vv-*` and none of them names a colour, so a theme change
 * is a change to one object in theme.js and nothing here moves.
 */
import { MONO } from "../theme.js";

export const LABEL_STYLE = {
  fontSize: "11px",
  fontWeight: 500,
  textTransform: "uppercase",
  letterSpacing: ".06em",
  color: "var(--vv-faint)",
};

export const INPUT_STYLE = {
  height: "32px",
  padding: "0 10px",
  borderRadius: "6px",
  border: "1px solid var(--vv-border-strong)",
  background: "var(--vv-surface)",
  color: "var(--vv-text)",
  fontFamily: MONO,
  fontSize: "12px",
  width: "100%",
};

export const AREA_STYLE = {
  padding: "8px 10px",
  borderRadius: "6px",
  border: "1px solid var(--vv-border-strong)",
  background: "var(--vv-surface)",
  color: "var(--vv-text)",
  fontFamily: MONO,
  fontSize: "11px",
  lineHeight: 1.6,
  width: "100%",
  resize: "vertical",
};

export function Section({ title, aside, children, style, bodyStyle, bodyless }) {
  return (
    <section
      style={{
        background: "var(--vv-surface)",
        border: "1px solid var(--vv-border)",
        borderRadius: "10px",
        boxShadow: "var(--vv-shadow-sm)",
        minWidth: 0,
        ...style,
      }}
    >
      {(title || aside) && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
            padding: "12px 16px",
            borderBottom: "1px solid var(--vv-border)",
            minHeight: "44px",
            flexWrap: "wrap",
          }}
        >
          {typeof title === "string" ? (
            <h2 style={{ fontSize: "15px", fontWeight: 600, margin: 0 }}>{title}</h2>
          ) : (
            title
          )}
          {aside}
        </div>
      )}
      {bodyless ? (
        children
      ) : (
        <div
          style={{
            padding: "16px",
            display: "flex",
            flexDirection: "column",
            gap: "12px",
            ...bodyStyle,
          }}
        >
          {children}
        </div>
      )}
    </section>
  );
}

export function Endpoint({ children }) {
  return (
    <code style={{ fontFamily: MONO, fontSize: "11px", color: "var(--vv-faint)" }}>{children}</code>
  );
}

export function Field({ label, hint, children }) {
  return (
    <label style={{ display: "flex", flexDirection: "column", gap: "4px", minWidth: 0, flex: 1 }}>
      <span style={LABEL_STYLE}>{label}</span>
      {children}
      {hint && <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>{hint}</span>}
    </label>
  );
}

export function Toggle({ label, note, checked, onChange, disabled }) {
  return (
    <label
      style={{
        display: "flex",
        gap: "10px",
        cursor: disabled ? "not-allowed" : "pointer",
        alignItems: "flex-start",
        opacity: disabled ? 0.55 : 1,
      }}
    >
      <input
        type="checkbox"
        checked={!!checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        style={{ marginTop: "3px" }}
      />
      <span style={{ display: "flex", flexDirection: "column", gap: "1px" }}>
        <span>{label}</span>
        {note && <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>{note}</span>}
      </span>
    </label>
  );
}

function segStyle(active) {
  return {
    flex: 1,
    height: "28px",
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    borderRadius: "6px",
    cursor: "pointer",
    fontSize: "12px",
    fontWeight: 500,
    background: active ? "var(--vv-surface)" : "transparent",
    border: `1px solid ${active ? "var(--vv-border-strong)" : "transparent"}`,
    color: active ? "var(--vv-text)" : "var(--vv-muted)",
    boxShadow: active ? "var(--vv-shadow-sm)" : "none",
  };
}

export function Segmented({ options, value, onChange }) {
  return (
    <div
      style={{
        display: "flex",
        gap: "2px",
        padding: "3px",
        background: "var(--vv-sunken)",
        border: "1px solid var(--vv-border)",
        borderRadius: "8px",
      }}
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          onClick={() => onChange(option.value)}
          style={segStyle(option.value === value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function PrimaryButton({ children, onClick, busy, disabled, title }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled || busy}
      title={title}
      style={{
        width: "100%",
        height: "34px",
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        borderRadius: "999px",
        border: "1px solid var(--vv-accent)",
        background: "var(--vv-accent)",
        color: "var(--vv-accent-fg)",
        fontSize: "13px",
        fontWeight: 500,
        cursor: busy ? "progress" : disabled ? "not-allowed" : "pointer",
        opacity: busy || disabled ? 0.7 : 1,
      }}
    >
      {children}
    </button>
  );
}

export function GhostButton({ children, onClick, active, title, style }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "6px",
        height: "28px",
        padding: "0 10px",
        borderRadius: "6px",
        cursor: "pointer",
        fontSize: "12px",
        fontWeight: 500,
        whiteSpace: "nowrap",
        background: active ? "var(--vv-accent-subtle)" : "var(--vv-surface)",
        border: `1px solid ${active ? "var(--vv-accent-border)" : "var(--vv-border-strong)"}`,
        color: active ? "var(--vv-accent)" : "var(--vv-text)",
        ...style,
      }}
    >
      {children}
    </button>
  );
}

export function DownloadButton({ href, children }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "6px",
        height: "28px",
        padding: "0 12px",
        borderRadius: "6px",
        border: "1px solid var(--vv-accent)",
        background: "var(--vv-accent)",
        color: "var(--vv-accent-fg)",
        fontSize: "12px",
        fontWeight: 500,
        whiteSpace: "nowrap",
        textDecoration: "none",
      }}
    >
      <svg
        width="13"
        height="13"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
        <polyline points="7 10 12 15 17 10" />
        <line x1="12" y1="15" x2="12" y2="3" />
      </svg>
      {children}
    </a>
  );
}

/** A pill of `label: value`, for the metadata under a headline number. */
export function Chip({ label, children }) {
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "4px",
        height: "22px",
        padding: "0 8px",
        borderRadius: "4px",
        background: "var(--vv-sunken)",
        border: "1px solid var(--vv-border)",
        color: "var(--vv-muted)",
        fontSize: "11px",
      }}
    >
      <span style={{ color: "var(--vv-faint)" }}>{label}</span>
      <span style={{ fontFamily: MONO, color: "var(--vv-text)" }}>{children}</span>
    </span>
  );
}

const BADGE_TONES = {
  error: ["--vv-bad", "--vv-bad-bg", "--vv-bad-border"],
  no_match: ["--vv-bad", "--vv-bad-bg", "--vv-bad-border"],
  partial: ["--vv-warn", "--vv-warn-bg", "--vv-warn-border"],
  disabled: ["--vv-warn", "--vv-warn-bg", "--vv-warn-border"],
  success: ["--vv-ok", "--vv-ok-bg", "--vv-ok-border"],
  match: ["--vv-ok", "--vv-ok-bg", "--vv-ok-border"],
};

export function badgeStyle(word) {
  const tone = BADGE_TONES[String(word).toLowerCase()] || ["--vv-faint", "--vv-sunken", "--vv-border"];
  return {
    display: "inline-flex",
    alignItems: "center",
    gap: "6px",
    height: "22px",
    padding: "0 9px",
    borderRadius: "999px",
    border: `1px solid var(${tone[2]})`,
    background: `var(${tone[1]})`,
    color: `var(${tone[0]})`,
    fontSize: "11px",
    fontWeight: 600,
    letterSpacing: ".03em",
    whiteSpace: "nowrap",
    textTransform: "capitalize",
  };
}

export function Stat({ label, value, note, tone }) {
  return (
    <div
      style={{
        padding: note ? "14px 16px" : "12px 16px",
        border: "1px solid var(--vv-border)",
        borderRadius: "10px",
        background: "var(--vv-surface)",
        display: "flex",
        flexDirection: "column",
        gap: note ? "3px" : "2px",
        minWidth: 0,
      }}
    >
      <span style={LABEL_STYLE}>{label}</span>
      <span
        style={{
          fontFamily: MONO,
          fontVariantNumeric: "tabular-nums",
          fontSize: "26px",
          fontWeight: 600,
          lineHeight: 1.15,
          letterSpacing: "-.02em",
          ...(tone ? { color: `var(${tone})` } : {}),
        }}
      >
        {value}
      </span>
      {note && <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>{note}</span>}
    </div>
  );
}

export function StatRow({ children, min = "140px" }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: `repeat(auto-fit, minmax(${min}, 1fr))`,
        gap: "12px",
      }}
    >
      {children}
    </div>
  );
}

/** One share of a whole: a label, a percentage and a bar. */
export function MixBar({ label, share, value, mono }) {
  const pct = `${Math.round((share || 0) * 100)}%`;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: "12px" }}>
        <span
          style={{
            fontSize: "12px",
            color: "var(--vv-muted)",
            ...(mono ? { fontFamily: MONO } : {}),
          }}
        >
          {label}
        </span>
        <span
          style={{
            fontFamily: MONO,
            fontVariantNumeric: "tabular-nums",
            fontSize: "12px",
            fontWeight: 500,
          }}
        >
          {value ?? pct}
        </span>
      </div>
      <div
        style={{
          height: "5px",
          borderRadius: "999px",
          background: "var(--vv-sunken)",
          border: "1px solid var(--vv-border)",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            height: "100%",
            width: pct,
            background: "var(--vv-accent)",
            borderRadius: "999px",
          }}
        />
      </div>
    </div>
  );
}

/** The placeholder a selfie is drawn into before its bytes arrive. */
export function ImageFrame({ src, alt, tag, ratio = "3/4", maxHeight = "300px", radius = "8px" }) {
  return (
    <div
      style={{
        position: "relative",
        aspectRatio: ratio,
        maxHeight,
        borderRadius: radius,
        border: "1px solid var(--vv-border)",
        background: "var(--vv-sunken)",
        overflow: "hidden",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        color: "var(--vv-faint)",
      }}
    >
      {src ? (
        <img
          src={src}
          alt={alt || ""}
          // The whole frame, never a crop: two selfies compared side by side
          // have to be the same size on the same ground, or the comparison is
          // between two framings rather than two photographs.
          style={{ width: "100%", height: "100%", objectFit: "contain", display: "block" }}
        />
      ) : (
        <svg viewBox="0 0 90 120" width="100%" height="100%" role="img" aria-label={alt || "No image"}>
          <rect width="90" height="120" fill="currentColor" opacity="0.06" />
          <circle cx="45" cy="44" r="16" fill="currentColor" opacity="0.22" />
          <path d="M13 108c0-19 14-30 32-30s32 11 32 30z" fill="currentColor" opacity="0.22" />
        </svg>
      )}
      {tag && (
        <span
          style={{
            position: "absolute",
            top: "8px",
            left: "8px",
            padding: "2px 8px",
            borderRadius: "4px",
            background: "var(--vv-scrim)",
            color: "#fff",
            fontSize: "11px",
            fontWeight: 500,
            letterSpacing: ".04em",
          }}
        >
          {tag}
        </span>
      )}
    </div>
  );
}

export function Notice({ tone = "bad", children }) {
  if (!children) return null;
  const map = {
    bad: ["--vv-bad", "--vv-bad-bg", "--vv-bad-border"],
    warn: ["--vv-warn", "--vv-warn-bg", "--vv-warn-border"],
    ok: ["--vv-ok", "--vv-ok-bg", "--vv-ok-border"],
  };
  const tokens = map[tone] || map.bad;
  return (
    <div
      style={{
        padding: "10px 12px",
        borderRadius: "8px",
        border: `1px solid var(${tokens[2]})`,
        background: `var(${tokens[1]})`,
        color: `var(${tokens[0]})`,
        fontSize: "12px",
        lineHeight: 1.5,
      }}
    >
      {children}
    </div>
  );
}

export function Progress({ value }) {
  return (
    <div style={{ height: "4px", background: "var(--vv-sunken)", overflow: "hidden" }}>
      <div
        style={{
          height: "100%",
          width: `${value}%`,
          background: "var(--vv-accent)",
          transition: "width 160ms linear",
        }}
      />
    </div>
  );
}

export function PageHeading({ title, children }) {
  return (
    <div style={{ display: "flex", alignItems: "baseline", gap: "12px", flexWrap: "wrap" }}>
      <h1
        style={{
          fontSize: "19px",
          fontWeight: 600,
          lineHeight: 1.25,
          margin: 0,
          letterSpacing: "-.01em",
        }}
      >
        {title}
      </h1>
      <span style={{ color: "var(--vv-muted)" }}>{children}</span>
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder, width = "170px" }) {
  return (
    <input
      type="search"
      value={value}
      onChange={(event) => onChange(event.target.value)}
      placeholder={placeholder}
      style={{
        height: "28px",
        width,
        padding: "0 10px",
        borderRadius: "6px",
        border: "1px solid var(--vv-border-strong)",
        background: "var(--vv-surface)",
        color: "var(--vv-text)",
        fontSize: "12px",
      }}
    />
  );
}

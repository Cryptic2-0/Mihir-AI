/**
 * The small pieces every screen is built out of.
 *
 * All of them read `--vv-*` and none of them names a colour, so a theme change
 * is a change to one object in theme.js and nothing here moves.
 */
import { useEffect, useRef, useState } from "react";

import { MONO } from "../theme.js";

export const LABEL_STYLE = {
  fontSize: "11px",
  fontWeight: 600,
  textTransform: "uppercase",
  letterSpacing: ".06em",
  color: "var(--vv-faint)",
};

export const INPUT_STYLE = {
  height: "36px",
  padding: "0 12px",
  borderRadius: "10px",
  border: "1px solid var(--vv-border)",
  background: "var(--vv-surface)",
  color: "var(--vv-text)",
  fontFamily: MONO,
  fontSize: "12px",
  width: "100%",
};

export const AREA_STYLE = {
  padding: "10px 12px",
  borderRadius: "10px",
  border: "1px solid var(--vv-border)",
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
        borderRadius: "16px",
        boxShadow: "0 1px 3px rgba(15,23,42,0.06), 0 1px 2px rgba(15,23,42,0.04)",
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
            padding: "14px 18px",
            borderBottom: "1px solid var(--vv-border)",
            minHeight: "48px",
            flexWrap: "wrap",
          }}
        >
          {typeof title === "string" ? (
            <h2 style={{ fontSize: "14px", fontWeight: 600, margin: 0, color: "var(--vv-text)" }}>{title}</h2>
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
            padding: "18px",
            display: "flex",
            flexDirection: "column",
            gap: "14px",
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
      <span style={{ position: "relative", display: "inline-flex", flexShrink: 0, width: "36px", height: "20px", marginTop: "2px" }}>
        <input
          type="checkbox"
          checked={!!checked}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked)}
          style={{ position: "absolute", opacity: 0, width: 0, height: 0 }}
        />
        <span style={{
          display: "block",
          width: "100%",
          height: "100%",
          borderRadius: "999px",
          background: checked ? "#f59e0b" : "var(--vv-border-strong)",
          transition: "background 150ms",
        }} />
        <span style={{
          position: "absolute",
          top: "2px",
          left: checked ? "18px" : "2px",
          width: "16px",
          height: "16px",
          borderRadius: "999px",
          background: "#fff",
          boxShadow: "0 1px 3px rgba(0,0,0,0.22)",
          transition: "left 150ms",
        }} />
      </span>
      <span style={{ display: "flex", flexDirection: "column", gap: "1px" }}>
        <span style={{ fontSize: "13px" }}>{label}</span>
        {note && <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>{note}</span>}
      </span>
    </label>
  );
}

function segStyle(active) {
  return {
    flex: 1,
    height: "30px",
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    borderRadius: "8px",
    cursor: "pointer",
    fontSize: "12px",
    fontWeight: 600,
    border: "none",
    background: active ? "var(--vv-surface)" : "transparent",
    color: active ? "var(--vv-accent)" : "var(--vv-muted)",
    boxShadow: active ? "0 1px 2px rgba(15,23,42,0.08)" : "none",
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
        borderRadius: "10px",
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

/**
 * One number, set by dragging or by typing it.
 *
 * The box is what makes the control honest: a threshold argued over in the
 * fourth decimal cannot be reached by dragging a 200px track, and a reviewer
 * who has a figure in mind should be able to enter it rather than hunt for it.
 * The slider is for the coarse move; the box is the value.
 */
export function Slider({ value, onChange, min = 0, max = 1, step = 0.01, disabled }) {
  // Held only while the box is being typed in: a half-finished "0." is not a
  // number, and clamping it on every keystroke would fight the typist.
  const [typing, setTyping] = useState(null);

  function clamped(raw) {
    // An emptied box keeps the value it had. `Number("")` is 0, and for a
    // threshold that is the one wrong answer: a bar of 0 admits everything.
    if (String(raw).trim() === "") return value;
    const number = Number(raw);
    if (!Number.isFinite(number)) return value;
    return Math.min(max, Math.max(min, number));
  }

  return (
    <div style={{ display: "flex", alignItems: "center", gap: "10px", opacity: disabled ? 0.5 : 1 }}>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={disabled}
        onChange={(event) => {
          setTyping(null);
          onChange(Number(event.target.value));
        }}
        style={{ flex: 1, minWidth: 0, accentColor: "var(--vv-accent)", cursor: "pointer" }}
      />
      <input
        type="number"
        min={min}
        max={max}
        step={step}
        value={typing ?? value}
        disabled={disabled}
        onChange={(event) => {
          const raw = event.target.value;
          setTyping(raw);
          const number = Number(raw);
          if (raw !== "" && Number.isFinite(number) && number >= min && number <= max) {
            onChange(number);
          }
        }}
        onBlur={(event) => {
          onChange(clamped(event.target.value));
          setTyping(null);
        }}
        style={{ ...INPUT_STYLE, width: "78px", height: "28px", textAlign: "right" }}
      />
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
        height: "38px",
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        gap: "6px",
        borderRadius: "10px",
        border: "none",
        background: busy || disabled
          ? "var(--vv-border-strong)"
          : "linear-gradient(135deg, #ea580c, #f97316)",
        color: "#fff",
        fontSize: "13px",
        fontWeight: 600,
        cursor: busy ? "progress" : disabled ? "not-allowed" : "pointer",
        boxShadow: busy || disabled ? "none" : "0 1px 3px rgba(234,88,12,0.35)",
        transition: "opacity 120ms",
        opacity: busy || disabled ? 0.65 : 1,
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
        height: "32px",
        padding: "0 12px",
        borderRadius: "8px",
        cursor: "pointer",
        fontSize: "12px",
        fontWeight: 500,
        whiteSpace: "nowrap",
        background: active ? "var(--vv-accent-subtle)" : "var(--vv-surface)",
        border: `1px solid ${active ? "var(--vv-accent-border)" : "var(--vv-border)"}`,
        color: active ? "var(--vv-accent)" : "var(--vv-muted)",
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
        height: "32px",
        padding: "0 14px",
        borderRadius: "8px",
        border: "none",
        background: "linear-gradient(135deg, #ea580c, #f97316)",
        color: "#fff",
        fontSize: "12px",
        fontWeight: 600,
        whiteSpace: "nowrap",
        textDecoration: "none",
        boxShadow: "0 1px 3px rgba(234,88,12,0.3)",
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
        height: "24px",
        padding: "0 10px",
        borderRadius: "999px",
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
        padding: note ? "16px 18px" : "14px 18px",
        border: "1px solid var(--vv-border)",
        borderRadius: "16px",
        background: "var(--vv-surface)",
        boxShadow: "0 1px 3px rgba(15,23,42,0.05)",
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
/** A turn of `degrees` folded back into 0â€“360, so 450 and -270 are both 90. */
export function turn(degrees) {
  return ((Number(degrees) || 0) % 360 + 360) % 360;
}

/**
 * The largest `natural` that still fits inside `frame` once turned by `degrees`.
 *
 * `objectFit: contain` only knows about the upright box, so a turned image would
 * spill out of the frame and be clipped. The rotated bounding box of a wÃ—h image
 * is (wÂ·|cos| + hÂ·|sin|) wide and (wÂ·|sin| + hÂ·|cos|) tall; the smaller of the two
 * ratios is the scale that keeps the whole photograph on screen.
 */
function fitTurned(natural, frame, degrees) {
  const radians = (degrees * Math.PI) / 180;
  const sin = Math.abs(Math.sin(radians));
  const cos = Math.abs(Math.cos(radians));
  const scale = Math.min(
    frame.width / (natural.width * cos + natural.height * sin),
    frame.height / (natural.width * sin + natural.height * cos)
  );
  if (!Number.isFinite(scale) || scale <= 0) return null;
  return { width: natural.width * scale, height: natural.height * scale };
}

export function ImageFrame({
  src,
  alt,
  tag,
  ratio = "3/4",
  maxHeight = "300px",
  radius = "8px",
  rotation = 0,
}) {
  const frameRef = useRef(null);
  const [frame, setFrame] = useState(null);
  const [natural, setNatural] = useState(null);

  useEffect(() => {
    const node = frameRef.current;
    if (!node || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) => {
      const box = entry.contentRect;
      if (box.width > 0 && box.height > 0) setFrame({ width: box.width, height: box.height });
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  // A new image has its own proportions; the old ones would size it wrongly.
  useEffect(() => setNatural(null), [src]);

  const degrees = turn(rotation);
  const fitted = degrees && frame && natural ? fitTurned(natural, frame, degrees) : null;

  return (
    <div
      ref={frameRef}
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
          onLoad={(event) =>
            setNatural({
              width: event.target.naturalWidth || 1,
              height: event.target.naturalHeight || 1,
            })
          }
          // The whole frame, never a crop: two selfies compared side by side
          // have to be the same size on the same ground, or the comparison is
          // between two framings rather than two photographs.
          style={
            fitted
              ? {
                  width: `${fitted.width}px`,
                  height: `${fitted.height}px`,
                  transform: `rotate(${degrees}deg)`,
                  display: "block",
                }
              : { width: "100%", height: "100%", objectFit: "contain", display: "block" }
          }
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

/* Two jobs, two controls -- which is how every photo tool splits this, and the
   reason a single 360° knob was the wrong instrument for either.

   *Orienting* a sideways photograph is a quarter turn: four possible answers,
   so it is two buttons, not a continuous range. *Straightening* one is a couple
   of degrees either way, so it is a bounded track read against tick marks. Both
   Lightroom and Apple Photos bound the straighten range to ±45°, and Google
   Photos to the same in 1° steps; none of the three offers a knob. A round
   thumb has no edge to line up with a tick anyway. */
const FINE_RANGE = 45;
// Release the thumb this close to level and it goes level -- Apple's magnetic
// snap. Without it the track can only ever land near zero, never on it.
const SNAP_DEGREES = 1.5;

/* Feather's rotate-cw / rotate-ccw (MIT). Drawn rather than typed: ↺ and ↻ are
   font-dependent, and in the app's stack they render thin and off-baseline. */
const ROTATE_LEFT_PATH = "M3.51 15a9 9 0 1 0 2.13-9.36L1 10";
const ROTATE_RIGHT_PATH = "M20.49 15a9 9 0 1 1-2.12-9.36L23 10";

function RotateIcon({ left }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="14"
      height="14"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <polyline points={left ? "1 4 1 10 7 10" : "23 4 23 10 17 10"} />
      <path d={left ? ROTATE_LEFT_PATH : ROTATE_RIGHT_PATH} />
    </svg>
  );
}

function QuarterButton({ left, onClick, disabled }) {
  return (
    <button
      type="button"
      className="vv-icon-button"
      onClick={onClick}
      disabled={disabled}
      title={left ? "Quarter turn left" : "Quarter turn right"}
      aria-label={left ? "Rotate 90 degrees left" : "Rotate 90 degrees right"}
      style={{
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        width: "24px",
        height: "24px",
        flex: "0 0 24px",
        padding: 0,
        border: "none",
        borderRadius: "5px",
        background: "transparent",
        color: "var(--vv-muted)",
        cursor: disabled ? "default" : "pointer",
      }}
    >
      <RotateIcon left={left} />
    </button>
  );
}

/**
 * Turn one image without touching what is stored.
 *
 * A selfie taken sideways is still the same photograph, and the corpus keeps
 * the bytes it was given -- so this is a viewing control only. Nothing here is
 * sent anywhere and nothing re-runs the match.
 *
 * `value` is the whole rotation in degrees; the quarter turns and the fine
 * track are two ways into the same number, decomposed on the way in and
 * recombined on the way out.
 */
export function RotateControl({ value = 0, onChange, disabled }) {
  // Held only while the readout is being typed in, for the same reason as
  // Slider's box: a half-finished "-1" is not yet an angle.
  const [typing, setTyping] = useState(null);

  const degrees = turn(value);
  const quarters = Math.round(degrees / 90); // 0-4; 4 folds back to upright
  // What is left after the nearest quarter turn: the tilt, in (-45, 45].
  const fine = Number((degrees - quarters * 90).toFixed(1));
  const rotated = Math.abs(degrees) > 0.05;

  function setFine(next) {
    onChange(turn(quarters * 90 + (Math.abs(next) <= SNAP_DEGREES ? 0 : next)));
  }

  function commitTyped(raw) {
    // The degree sign the box prints is stripped back off, so what it shows can
    // be edited in place. Tested on the stripped text, not the raw: "abc"
    // strips to "", and `Number("")` is 0 -- which would read as "set upright".
    const digits = String(raw).replace(/[^\d.+-]/g, "");
    const number = Number(digits);
    setTyping(null);
    if (digits !== "" && Number.isFinite(number)) onChange(turn(number));
  }

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "8px",
        height: "32px",
        padding: "0 8px",
        borderRadius: "8px",
        border: "1px solid var(--vv-border)",
        background: "var(--vv-sunken)",
        opacity: disabled ? 0.5 : 1,
      }}
    >
      <QuarterButton left onClick={() => onChange(turn(degrees - 90))} disabled={disabled} />
      <QuarterButton onClick={() => onChange(turn(degrees + 90))} disabled={disabled} />

      <div style={{ width: "1px", height: "16px", background: "var(--vv-border)" }} />

      {/* The straighten track. Ticks every 5°, and a taller one at level. */}
      <div style={{ position: "relative", flex: 1, minWidth: "72px", height: "24px" }}>
        <div
          aria-hidden="true"
          style={{
            position: "absolute",
            left: 0,
            right: 0,
            top: "8px",
            height: "8px",
            backgroundImage:
              "repeating-linear-gradient(to right, var(--vv-border-strong) 0 1px, transparent 1px calc(100% / 18))",
          }}
        />
        <div
          aria-hidden="true"
          style={{
            position: "absolute",
            left: "50%",
            top: "3px",
            width: "1px",
            height: "18px",
            marginLeft: "-0.5px",
            background: "var(--vv-border-strong)",
          }}
        />
        <input
          type="range"
          className="vv-fine"
          min={-FINE_RANGE}
          max={FINE_RANGE}
          step={0.5}
          value={fine}
          disabled={disabled}
          onChange={(event) => setFine(Number(event.target.value))}
          title={`Straighten · ±${FINE_RANGE}°`}
          aria-label="Straighten"
          aria-valuetext={`${fine} degrees off the nearest quarter turn`}
        />
      </div>

      {/* Typeable, like Lightroom's: an angle argued over cannot always be
          dragged to, and the whole rotation is the number worth showing. */}
      <input
        type="text"
        className="vv-rotation-readout"
        inputMode="decimal"
        value={typing ?? `${Number(degrees.toFixed(1))}°`}
        disabled={disabled}
        onChange={(event) => setTyping(event.target.value)}
        onBlur={(event) => commitTyped(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") setTyping(null);
        }}
        title="The whole rotation. Type one to set it."
        aria-label="Rotation in degrees"
        style={{
          width: "52px",
          height: "22px",
          padding: "0 4px",
          border: "1px solid transparent",
          borderRadius: "4px",
          background: "transparent",
          textAlign: "right",
          fontFamily: MONO,
          fontVariantNumeric: "tabular-nums",
          fontSize: "11px",
          color: rotated ? "var(--vv-accent)" : "var(--vv-faint)",
        }}
      />

      <button
        type="button"
        className="vv-icon-button"
        onClick={() => onChange(0)}
        disabled={disabled}
        title="Back to upright"
        style={{
          padding: "0 6px",
          height: "22px",
          border: "none",
          borderRadius: "4px",
          background: "transparent",
          color: "var(--vv-muted)",
          fontSize: "11px",
          cursor: "pointer",
          // Held rather than unmounted, so nothing shifts when it appears.
          visibility: rotated ? "visible" : "hidden",
        }}
      >
        reset
      </button>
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
        padding: "12px 14px",
        borderRadius: "12px",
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
          fontSize: "20px",
          fontWeight: 700,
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
        height: "32px",
        width,
        padding: "0 12px",
        borderRadius: "8px",
        border: "1px solid var(--vv-border)",
        background: "var(--vv-surface)",
        color: "var(--vv-text)",
        fontSize: "12px",
      }}
    />
  );
}

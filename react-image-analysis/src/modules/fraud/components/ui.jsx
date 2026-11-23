import EvidenceImage from "./EvidenceImage.jsx";
/**
 * The small pieces every screen is built out of.
 *
 * ─── The palette ─────────────────────────────────────────────────────────────
 * Everything is drawn from the tokens in index.css, so there is one neutral scale
 * and exactly two colours that mean something:
 *
 *   primary      the action to take, and the one thing on a screen worth finding
 *   destructive  a genuine fault
 *
 * Nothing else gets a hue. A verdict is told apart by fill or weight, not by a new
 * colour — the traffic-light badges this file used to carry put green, amber and red
 * on the same table row, which made all three read as warnings and none of them
 * mean anything. `bg-primary` follows whichever of the six palettes is selected,
 * because ThemeContext writes `--primary` itself.
 *
 * ─── The shapes ──────────────────────────────────────────────────────────────
 * These are the Buildyn CRM admin panel's (buildyn-crm v1.0.0), so a reviewer moving
 * between Dealers and Match is looking at one product rather than two. The neutrals
 * are Tailwind's slate scale, and three rules carry most of it:
 *
 *   a card       white, 16px (`rounded-2xl`), a slate-200/80 edge and `shadow-xs`
 *   a control    12px (`rounded-xl`), 32px tall, semibold 12px type; the one
 *                action a panel exists for is 40px
 *   a rule       `border-divider` inside a card, `border-border` around a control
 *
 * Labels are the panel's 10px bold uppercase, and a table heads its columns the
 * same way over a slate-50 band.
 */
import { Children, Fragment, cloneElement, isValidElement, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { EMPTY } from "../lib/format.js";

// ─── Form controls ───────────────────────────────────────────────────────────
// One height, one radius, one focus ring. `field` is the single-line control and
// `area` the multi-line one; both are mono because everything typed into this app is
// a URL, an id or a JSON object.
const focusRing =
  "outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/30";

// Split from the width on purpose. Tailwind resolves two utilities for the same
// property by their order in the stylesheet, not by their order in the attribute, so
// a caller cannot reliably override `w-full` by appending `w-[74px]` — it has to be
// composed from a base that never set the width at all.
// `bg-card`, not `bg-background`: the page ground is grey now, and a field drawn in
// it would be a grey box inside a white card.
const FIELD_BASE =
  `h-8 px-3 rounded-xl border border-input bg-card text-foreground ` +
  `font-mono text-xs disabled:opacity-50 ${focusRing}`;

export const fieldClass = `w-full ${FIELD_BASE}`;

export const areaClass =
  `w-full px-3 py-2 rounded-xl border border-input bg-card text-foreground ` +
  `font-mono text-[11px] leading-relaxed resize-y ${focusRing}`;

/** Section label — the design's one label style. */
export function Eyebrow({ children, className = "" }) {
  return (
    <p
      className={`m-0 text-[10px] font-bold uppercase tracking-wider text-muted-foreground ${className}`}
    >
      {children}
    </p>
  );
}

export function Field({ label, hint, children, className = "" }) {
  return (
    <label className={`flex flex-col gap-1.5 min-w-0 flex-1 ${className}`}>
      <Eyebrow>{label}</Eyebrow>
      {children}
      {hint && (
        <span className="text-[11px] text-muted-foreground leading-relaxed">{hint}</span>
      )}
    </label>
  );
}

export function Toggle({ label, note, checked, onChange, disabled }) {
  return (
    <label
      className={`flex gap-2.5 items-start ${
        disabled ? "cursor-not-allowed opacity-55" : "cursor-pointer"
      }`}
    >
      <input
        type="checkbox"
        checked={!!checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="mt-0.5"
      />
      <span className="flex flex-col gap-px">
        <span className="text-xs">{label}</span>
        {note && <span className="text-[11px] text-muted-foreground">{note}</span>}
      </span>
    </label>
  );
}

/** A choice of a handful of values, on one row. The shadcn tab shape: a sunken
 *  track, and the selected one lifted out of it by fill rather than by colour. */
export function Segmented({ options, value, onChange, className = "" }) {
  return (
    <div className={`inline-flex gap-0.5 p-0.5 rounded-xl bg-muted border border-border ${className}`}>
      {options.map((option) => {
        const on = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            onClick={() => onChange(option.value)}
            // The chosen side takes the brand accent rather than a white card:
            // it is a selected state, which is what `primary` is for here, and
            // on a row of grey controls it is the one thing that should be
            // findable without reading.
            className={`flex-1 h-7 px-3 inline-flex items-center justify-center rounded-lg text-xs font-medium whitespace-nowrap transition-colors ${
              on
                ? "bg-card text-primary shadow-2xs font-semibold"
                : "text-muted-foreground font-semibold hover:text-foreground"
            }`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

/**
 * One of a short named list, as the platform's own dropdown.
 *
 * A native `<select>` and not a built menu: the lists this is used for are a
 * handful of labels long, they need no search and no multi-select, and the
 * browser's control is the one that already works with a keyboard, a screen
 * reader and a thumb. `appearance-none` only takes the platform chevron off, so
 * the arrow can sit where the rest of the design puts one.
 *
 * Sans, where `fieldClass` is mono: what goes in here is words a reviewer reads
 * — "Same photograph" — and the mono is for the ids and URLs typed into the
 * other boxes.
 */
export function Select({ value, onChange, options, disabled, className = "" }) {
  return (
    <div className={`relative min-w-0 ${className}`}>
      <select
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className={`w-full h-8 pl-3 pr-7 rounded-xl border border-input bg-card text-foreground text-xs appearance-none cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <svg
        aria-hidden="true"
        viewBox="0 0 16 16"
        className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted-foreground"
      >
        <path
          d="M4 6.5 8 10.5 12 6.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder, className = "w-44" }) {
  return (
    <input
      type="search"
      value={value}
      onChange={(event) => onChange(event.target.value)}
      placeholder={placeholder}
      className={`h-8 px-3 rounded-xl border border-input bg-card text-foreground text-xs ${focusRing} ${className}`}
    />
  );
}

/**
 * One number, set by dragging or by typing it.
 *
 * The box is what makes the control honest: a threshold argued over in the fourth
 * decimal cannot be reached by dragging a 200px track, and a reviewer who has a
 * figure in mind should be able to enter it rather than hunt for it. The slider is
 * for the coarse move; the box is the value.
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
    <div className={`flex items-center gap-2.5 ${disabled ? "opacity-50" : ""}`}>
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
        className="flex-1 min-w-0 accent-primary cursor-pointer"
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
        className={`${FIELD_BASE} w-[74px] text-right tabular-nums`}
      />
    </div>
  );
}

// ─── Buttons ─────────────────────────────────────────────────────────────────
export function Spinner({ className = "w-3.5 h-3.5" }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      className={`animate-spin ${className}`}
      aria-hidden="true"
    >
      <path d="M12 4a8 8 0 108 8" strokeLinecap="round" />
    </svg>
  );
}

const BTN_KINDS = {
  primary: "bg-primary text-primary-foreground border-transparent shadow-2xs hover:shadow",
  secondary: "bg-card text-secondary-foreground border-border shadow-sm hover:bg-subtle",
  destructive: "bg-destructive text-white border-transparent shadow-2xs hover:bg-destructive/90",
};

// Height, padding and type size come from `BTN_SIZES` rather than from the base, for
// the same reason the field does: an appended `h-5` is not guaranteed to beat an `h-8`
// already in the base, so the size is chosen rather than overridden.
const BTN_BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-xl border " +
  "font-semibold whitespace-nowrap transition-all outline-none cursor-pointer " +
  "focus-visible:ring-2 focus-visible:ring-ring/30 " +
  "disabled:opacity-50 disabled:cursor-not-allowed";

// `lg` is 40px because that is the height the panel gives the one action a card
// exists for. `md` is the toolbar height, and matches the fields it sits beside.
const BTN_SIZES = {
  sm: "h-6 px-2.5 text-[11px]",
  md: "h-8 px-3 text-xs",
  lg: "h-10 px-4 text-sm",
};

/**
 * Several of a named list at once, as a button that opens a panel of tickboxes.
 *
 * A `<select multiple>` would be the platform control, and it is the wrong one:
 * it draws a permanently-open scrolling box that takes as much room as its
 * longest six options, and choosing two non-adjacent entries needs a modifier
 * key most people do not know is there. This is a button that says what is
 * chosen and a panel that opens under it.
 *
 * Closed state says the SELECTION, not the field's name: "Bihar, Odisha" and
 * "3 states" are both answers to "what am I looking at", and a control reading
 * "State ▾" makes you open it to find out whether it is doing anything.
 *
 * @param options  `[{ value, label, note }]` — `note` is drawn dim beside the
 *   label, for a count.
 * @param value    Array of chosen values. Empty means no filter, which is why
 *   the empty label is "All states" rather than "None".
 */
export function MultiSelect({
  options,
  value = [],
  onChange,
  empty = "All",
  word = "chosen",
  className = "",
}) {
  const [open, setOpen] = useState(false);
  const boxRef = useRef(null);

  // Close on a click anywhere else, and on Escape. Both, because a panel that
  // only closes by pressing its own button is one people leave open over the
  // thing they were reading.
  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => {
      if (boxRef.current && !boxRef.current.contains(event.target)) setOpen(false);
    };
    const key = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [open]);

  const chosen = options.filter((one) => value.includes(one.value));
  const label =
    chosen.length === 0
      ? empty
      : chosen.length <= 2
        ? chosen.map((one) => one.label).join(", ")
        : `${chosen.length} ${word}`;

  function toggle(one) {
    const has = value.includes(one);
    onChange(has ? value.filter((v) => v !== one) : [...value, one]);
  }

  return (
    <div ref={boxRef} className={`relative ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((was) => !was)}
        aria-expanded={open}
        aria-haspopup="listbox"
        className={`${BTN_BASE} ${BTN_SIZES.md} max-w-56 ${
          chosen.length
            ? "bg-primary/10 text-primary border-primary/40"
            : "bg-card text-secondary-foreground border-border shadow-sm hover:bg-subtle"
        }`}
      >
        <span className="truncate">{label}</span>
        <svg viewBox="0 0 24 24" className="w-3 h-3 shrink-0" fill="none"
             stroke="currentColor" strokeWidth="2.5" aria-hidden="true">
          <path d="M6 9l6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          role="listbox"
          aria-multiselectable="true"
          className="absolute z-30 mt-1 min-w-56 max-h-72 overflow-y-auto scroll-thin
            bg-card border border-border rounded-xl shadow-xl p-1"
        >
          {options.length === 0 ? (
            <p className="m-0 px-2.5 py-2 text-[11px] text-muted-foreground">Nothing to choose.</p>
          ) : (
            <>
              {options.map((one) => {
                const on = value.includes(one.value);
                return (
                  <button
                    key={one.value}
                    type="button"
                    role="option"
                    aria-selected={on}
                    onClick={() => toggle(one.value)}
                    className={`w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-xs
                      text-left cursor-pointer transition-colors hover:bg-muted ${
                        on ? "text-foreground font-medium" : "text-muted-foreground"
                      }`}
                  >
                    <span
                      className={`w-3.5 h-3.5 shrink-0 grid place-items-center rounded-[3px] border ${
                        on ? "bg-primary border-primary text-primary-foreground" : "border-input"
                      }`}
                    >
                      {on && (
                        <svg viewBox="0 0 24 24" className="w-2.5 h-2.5" fill="none"
                             stroke="currentColor" strokeWidth="3.5" aria-hidden="true">
                          <path d="M5 13l4 4L19 7" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                      )}
                    </span>
                    <span className="truncate flex-1">{one.label}</span>
                    {one.note !== undefined && one.note !== null && (
                      <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                        {one.note}
                      </span>
                    )}
                  </button>
                );
              })}
              {chosen.length > 0 && (
                <button
                  type="button"
                  onClick={() => onChange([])}
                  className="w-full mt-1 pt-1.5 border-t border-divider px-2 pb-1 text-[11px]
                    text-muted-foreground hover:text-foreground text-left cursor-pointer"
                >
                  Clear
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * ONE of a named list, as the same button `MultiSelect` draws.
 *
 * For a filter the server takes a single value for — the Verdict screen's flag
 * reason — where tickboxes would promise a union the query cannot run. Same
 * shape and same tint as its neighbour so a toolbar of the two reads as one row
 * of filters: outlined when nothing is chosen, primary-tinted when something is,
 * and the closed button names the choice rather than the field.
 *
 * Choosing the one already on turns it off, and `empty` is always the first row,
 * because a filter you can enter and not leave is a trap.
 *
 * @param options  `[{ value, label, note, hint }]` — `note` is drawn dim and mono
 *   on the right, for a count; `hint` is a second line under the label.
 * @param value    The chosen value, or `""` for none.
 */
export function ChoiceMenu({ options, value = "", onChange, empty = "All", className = "" }) {
  const [open, setOpen] = useState(false);
  const boxRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => {
      if (boxRef.current && !boxRef.current.contains(event.target)) setOpen(false);
    };
    const key = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [open]);

  const chosen = options.find((one) => one.value === value) || null;

  function pick(next) {
    onChange(next === value ? "" : next);
    setOpen(false);
  }

  const row = (key, on, label, note, hint, onClick) => (
    <button
      key={key}
      type="button"
      role="option"
      aria-selected={on}
      onClick={onClick}
      className={`w-full flex items-start gap-2 px-2 py-1.5 rounded-lg text-xs text-left
        cursor-pointer transition-colors hover:bg-muted ${
          on ? "bg-primary/10 text-foreground font-medium" : "text-muted-foreground"
        }`}
    >
      <span
        className={`mt-0.5 w-3.5 h-3.5 shrink-0 grid place-items-center rounded-full border ${
          on ? "border-primary" : "border-input"
        }`}
      >
        {on && <span className="w-1.5 h-1.5 rounded-full bg-primary" />}
      </span>
      <span className="flex-1 min-w-0 flex flex-col">
        <span className="truncate">{label}</span>
        {hint && <span className="text-[11px] font-normal text-muted-foreground">{hint}</span>}
      </span>
      {note !== undefined && note !== null && (
        <span className="font-mono text-[10px] text-muted-foreground tabular-nums">{note}</span>
      )}
    </button>
  );

  return (
    <div ref={boxRef} className={`relative ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((was) => !was)}
        aria-expanded={open}
        aria-haspopup="listbox"
        className={`${BTN_BASE} ${BTN_SIZES.md} max-w-56 ${
          chosen
            ? "bg-primary/10 text-primary border-primary/40"
            : "bg-card text-secondary-foreground border-border shadow-sm hover:bg-subtle"
        }`}
      >
        <span className="truncate">{chosen ? chosen.label : empty}</span>
        <svg viewBox="0 0 24 24" className="w-3 h-3 shrink-0" fill="none"
             stroke="currentColor" strokeWidth="2.5" aria-hidden="true">
          <path d="M6 9l6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          role="listbox"
          className="absolute z-30 mt-1 min-w-64 max-w-80 max-h-80 overflow-y-auto scroll-thin
            bg-card border border-border rounded-xl shadow-xl p-1"
        >
          {row("__all", !chosen, empty, undefined, undefined, () => pick(""))}
          {options.length === 0 ? (
            <p className="m-0 px-2.5 py-2 text-[11px] text-muted-foreground">Nothing to choose.</p>
          ) : (
            options.map((one) =>
              row(one.value, one.value === value, one.label, one.note, one.hint,
                () => pick(one.value)),
            )
          )}
        </div>
      )}
    </div>
  );
}

/**
 * A button that opens a panel of anything under it — the template for tucking
 * context away behind one control. `MultiSelect` is the same button for a list
 * of choices; this one takes any children.
 *
 * The panel hangs from the button's right edge by default (`align="right"`),
 * because the place this is built for is a card header's top-right corner, where
 * a left-hung panel would run off the card. Closes on a click elsewhere and on
 * Escape, for the reason `MultiSelect` gives.
 *
 * @param tone  `danger` tints the closed button, so a count that is a finding is
 *   not hidden by the panel being shut.
 */
export function Dropdown({
  label,
  children,
  align = "right",
  tone = "default",
  panelClass = "min-w-56",
  className = "",
  // Off for a panel holding menus of its own: a scrolling panel would clip them.
  scroll = true,
}) {
  const [open, setOpen] = useState(false);
  const boxRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => {
      if (boxRef.current && !boxRef.current.contains(event.target)) setOpen(false);
    };
    const key = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [open]);

  const tint =
    tone === "danger"
      ? "bg-card text-destructive border-destructive/40 hover:bg-destructive/5"
      : open
        ? "bg-primary/10 text-primary border-primary/40"
        : "bg-card text-secondary-foreground border-border shadow-sm hover:bg-subtle";

  return (
    <div ref={boxRef} className={`relative ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((was) => !was)}
        aria-expanded={open}
        aria-haspopup="true"
        className={`${BTN_BASE} ${BTN_SIZES.sm} ${tint}`}
      >
        <span className="truncate">{label}</span>
        <svg viewBox="0 0 24 24" className={`w-3 h-3 shrink-0 transition-transform ${open ? "rotate-180" : ""}`}
             fill="none" stroke="currentColor" strokeWidth="2.5" aria-hidden="true">
          <path d="M6 9l6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          className={`absolute z-30 mt-1 ${align === "left" ? "left-0" : "right-0"} ${panelClass}
            ${scroll ? "max-h-96 overflow-y-auto scroll-thin divide-y divide-divider" : ""}
            bg-card border border-border rounded-xl shadow-xl p-1`}
        >
          {children}
        </div>
      )}
    </div>
  );
}

/**
 * One counter inside a `Dropdown` panel: a label with its note, the number
 * right-aligned. The shared row for a `Summary` dropdown replacing what used to
 * be a `StatRow` of tiles — the count still reads first, it is just one click
 * away instead of always on screen.
 *
 * `value` is drawn as given, not run through `count()` — some of these are a
 * percentage, not a count, and this component does not know which.
 */
export function SummaryLine({ label, value, note, danger, onClick, active }) {
  const body = (
    <>
      <span className="flex flex-col min-w-0 text-left">
        <span className={`text-xs font-medium ${danger ? "text-destructive" : "text-foreground"}`}>
          {label}
        </span>
        {note && <span className="text-[11px] text-muted-foreground">{note}</span>}
      </span>
      <span
        className={`font-mono tabular-nums text-base font-bold shrink-0 ${
          danger ? "text-destructive" : "text-foreground"
        }`}
      >
        {value}
      </span>
    </>
  );
  const shape = "w-full flex items-baseline justify-between gap-3 px-2.5 py-2";
  // A line that filters is a button, so it is reachable by keyboard and says so
  // on hover. `active` tints the one in force, because a panel that closes behind
  // you is no place to learn which row you pressed.
  if (!onClick) return <div className={shape}>{body}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`${shape} rounded-xl border-none cursor-pointer transition-colors ${focusRing} ${
        active ? "bg-primary/10" : "bg-transparent hover:bg-muted"
      }`}
    >
      {body}
    </button>
  );
}

/**
 * The dealer box: a search field that offers the recent ones when you click it.
 *
 * The box takes a number OR a name and the server decides which — so it cannot
 * be a plain dropdown, and it must not stop anybody typing something the list
 * does not hold. This is the field, unchanged, with a panel of suggestions under
 * it: the accounts most recently checked, which is what somebody coming back to
 * a screen is usually after.
 *
 * **Picking one fills in the NUMBER, never the name.** A name goes to the CRM to
 * be resolved and can match several accounts; the number is exact and needs no
 * round trip. Having just picked one account from a list, the filter that runs
 * has to be for that account.
 *
 * The suggestions narrow as you type, on the number and the name alike, and the
 * panel closes when nothing matches — at that point the field is a search box
 * again and the server's answer is the one that counts.
 */
export function DealerSearch({
  value,
  onChange,
  options = [],
  placeholder,
  className,
  // Field executives, when the screen can filter by one: `findUsers(text, signal)`
  // answers `[{ emp_id, name }]`, `user` is the chosen employee id, `userLabel`
  // what the chip shows for it, and `onUserChange` sets or clears it ("").
  findUsers,
  user = "",
  userLabel = null,
  onUserChange,
}) {
  const withUsers = typeof findUsers === "function";
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [people, setPeople] = useState([]);
  const boxRef = useRef(null);
  // What the IHB filter was before typing started: text typed to find an FE is
  // a search, so picking one puts the IHB filter back as it was.
  const before = useRef(value);

  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => {
      if (boxRef.current && !boxRef.current.contains(event.target)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  const typed = String(value || "").trim().toLowerCase();

  useEffect(() => {
    if (!withUsers || !open || typed.length < 2) {
      setPeople([]);
      return undefined;
    }
    const stop = new AbortController();
    const timer = setTimeout(() => {
      Promise.resolve(findUsers(typed, stop.signal)).then(
        (found) => setPeople(Array.isArray(found) ? found.slice(0, 8) : []),
        () => {},
      );
    }, 250);
    return () => {
      clearTimeout(timer);
      stop.abort();
    };
  }, [withUsers, findUsers, open, typed]);

  const shown = typed
    ? options.filter(
        (one) =>
          String(one.dealer_id || "").toLowerCase().includes(typed) ||
          String(one.dealer_name || "").toLowerCase().includes(typed),
      )
    : options;
  const items = [
    ...shown.map((one) => ({ kind: "ihb", key: `ihb-${one.dealer_id}`, one })),
    ...people.map((one) => ({ kind: "fe", key: `fe-${one.emp_id}`, one })),
  ];

  function choose(item) {
    if (item.kind === "fe") {
      onUserChange?.(String(item.one.emp_id));
      onChange(before.current);
    } else {
      onChange(item.one.dealer_id);
      before.current = item.one.dealer_id;
    }
    setOpen(false);
    setActive(-1);
  }

  function onKeyDown(event) {
    if (event.key === "Escape") {
      setOpen(false);
      setActive(-1);
      return;
    }
    if (!open || !items.length) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((current) => (current + step + items.length) % items.length);
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      choose(items[active]);
    }
  }

  const label = (text) => (
    <p className="m-0 px-2 pt-1 pb-1.5 text-[10px] uppercase tracking-wide text-muted-foreground">{text}</p>
  );

  return (
    <div ref={boxRef} className={`relative flex items-center gap-1.5 ${className || (withUsers ? "w-64" : "w-40")}`}>
      {withUsers && user && (
        <span className="shrink-0 inline-flex items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-[11px]">
          <span className="text-muted-foreground">FE</span>
          <span className="max-w-[7rem] truncate">{userLabel || user}</span>
          <button
            type="button"
            aria-label="Clear FE"
            title="Clear FE"
            onClick={() => onUserChange?.("")}
            className="cursor-pointer text-muted-foreground hover:text-foreground"
          >
            ×
          </button>
        </span>
      )}
      <input
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
          setOpen(true);
          setActive(-1);
        }}
        onFocus={() => {
          before.current = value;
          setOpen(true);
        }}
        onKeyDown={onKeyDown}
        placeholder={placeholder || (withUsers ? "IHB or FE — number or name" : "IHB number or name")}
        spellCheck="false"
        autoComplete="off"
        role="combobox"
        aria-expanded={open && items.length > 0}
        aria-autocomplete="list"
        className={`${fieldClass} w-full min-w-0`}
      />
      {open && items.length > 0 && (
        <div
          role="listbox"
          className="absolute left-0 top-full z-30 mt-1 w-72 max-h-72 overflow-y-auto scroll-thin
            bg-card border border-border rounded-xl shadow-xl p-1"
        >
          {!typed && label("Recently checked")}
          {typed && withUsers && shown.length > 0 && label("IHBs")}
          {items.map((item, index) => (
            <Fragment key={item.key}>
              {item.kind === "fe" && index === shown.length && label("Field executives")}
              <button
                type="button"
                role="option"
                aria-selected={index === active}
                // `onMouseDown`, not `onClick`: the input's blur fires first and
                // would close the panel out from under the pointer.
                onMouseDown={(event) => {
                  event.preventDefault();
                  choose(item);
                }}
                onMouseEnter={() => setActive(index)}
                className={`w-full flex items-baseline gap-2 px-2 py-1.5 rounded-lg text-left
                  cursor-pointer transition-colors ${index === active ? "bg-muted" : ""}`}
              >
                {/* The NAME is what a suggestion offers. The number is still what
                    the filter is set to -- it is simply not printed back at
                    somebody who is reading. */}
                <span className="text-[11px] text-foreground truncate">
                  {item.kind === "fe"
                    ? item.one.name || `Employee ${item.one.emp_id}`
                    : item.one.dealer_name || "no name on file"}
                </span>
              </button>
            </Fragment>
          ))}
        </div>
      )}
    </div>
  );
}

export function Btn({
  kind = "secondary",
  size = "md",
  busy,
  disabled,
  onClick,
  title,
  children,
  className = "",
  type = "button",
}) {
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled || busy}
      title={title}
      className={`${BTN_BASE} ${BTN_SIZES[size]} ${BTN_KINDS[kind]} ${className}`}
    >
      {busy && <Spinner />}
      {children}
    </button>
  );
}

/** The one action a panel exists for: full width, at the bottom of it. */
export function PrimaryButton({ children, onClick, busy, disabled, title }) {
  return (
    <Btn
      kind="primary"
      size="lg"
      onClick={onClick}
      busy={busy}
      disabled={disabled}
      title={title}
      className="w-full"
    >
      {children}
    </Btn>
  );
}

/** A secondary action, optionally holding a state open — `active` is filled in the
 *  primary rather than tinted, because it is the one thing that has been switched on.
 *
 *  `disabled` is forwarded. It used to be accepted and dropped, which meant the
 *  pagers that pass it — Auto watch's Newer/Older — looked greyed by `BTN_BASE`'s
 *  disabled styling while still firing on click: pressing Newer on the first page
 *  asked the server for a negative offset. */
export function GhostButton({
  children,
  onClick,
  active,
  title,
  disabled,
  size = "md",
  className = "",
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      disabled={disabled}
      aria-pressed={active === undefined ? undefined : !!active}
      className={`${BTN_BASE} ${BTN_SIZES[size]} ${
        active
          ? "bg-primary/10 text-primary border-primary/40"
          : "bg-card text-secondary-foreground border-border shadow-sm hover:bg-subtle"
      } ${className}`}
    >
      {children}
    </button>
  );
}

// ─── Containers ──────────────────────────────────────────────────────────────
/**
 * A card, with an optional header row.
 *
 * `bodyless` hands the inside over to the caller — the three tables and the
 * candidate rail draw their own full-bleed regions and cannot sit in a padded box.
 */
export function Section({
  title,
  /** A line under a string title. History passed one for weeks and it was dropped. */
  subtitle,
  aside,
  children,
  className = "",
  /** Replaces the body's layout rather than being appended to it. An appended
   *  `grid` fought the default `flex flex-col`, and which one won came down to
   *  Tailwind's stylesheet order — the same trap as the button sizes above. */
  bodyLayout = "flex flex-col gap-5",
  bodyless,
}) {
  return (
    <section
      // The panel's card: white, 16px, a slate-200 edge at 80% and the lightest shadow.
      // Both the edge and the lift, the way every Buildyn screen draws one.
      className={`bg-card text-card-foreground border border-border/80 rounded-2xl shadow-xs min-w-0 ${className}`}
    >
      {(title || aside) && (
        <div className="flex items-center justify-between gap-3 flex-wrap px-5 py-3.5 border-b border-divider">
          {typeof title === "string" && subtitle ? (
            <span className="flex flex-col min-w-0">
              <h2 className="m-0 text-sm font-bold text-foreground">{title}</h2>
              <span className="text-[11px] text-muted-foreground">{subtitle}</span>
            </span>
          ) : typeof title === "string" ? (
            <h2 className="m-0 text-sm font-bold text-foreground">{title}</h2>
          ) : (
            title
          )}
          {aside}
        </div>
      )}
      {bodyless ? children : <div className={`p-5 ${bodyLayout}`}>{children}</div>}
    </section>
  );
}

/** The screen's name, its one-line description, and whatever the shell wants on the
 *  right of the same row — which is the API pill. The panel gives this 24px and bold,
 *  a step above anything inside a card. */
export function PageHeading({ title, aside, children }) {
  return (
    <div className="flex items-center justify-between gap-4 flex-wrap">
      <div className="flex items-baseline gap-3 flex-wrap min-w-0">
        <h1 className="m-0 text-2xl font-bold tracking-tight leading-tight">{title}</h1>
        <span className="text-xs text-muted-foreground">{children}</span>
      </div>
      {aside}
    </div>
  );
}

/** The route being called, next to the panel that calls it. */
export function Endpoint({ children }) {
  return <code className="font-mono text-[11px] text-muted-foreground">{children}</code>;
}

/**
 * A page on top of the page.
 *
 * The one container in this app that is not part of the layout, and it exists for
 * one shape: a table dense enough to scan, whose rows each carry far more than a
 * row can hold. Everything a reviewer needs to *find* the row goes in the table;
 * everything they need to *act on it* goes in here.
 *
 * Three behaviours it owns, because a reviewer will expect all three and a div
 * with a fixed position has none of them:
 *
 *   * **Escape closes it**, at the window rather than on a focused child, so it
 *     works whatever inside it has focus.
 *   * **The backdrop closes it**, and only the backdrop — a click that started
 *     inside the panel and ended on the backdrop (a drag over a caption) must not
 *     count, which is why the test is on the target being the backdrop itself.
 *   * **The page underneath does not scroll.** Without this, a wheel over the
 *     backdrop scrolls the table behind it and the row a reviewer came from is
 *     somewhere else when they close it.
 */
/**
 * One of the two side buttons that step through the list behind an overlay.
 *
 * Translucent and over the backdrop rather than in the card: it is a control of
 * the *list*, not of the row on screen, and putting it inside the panel would
 * have it scroll away with the content it is meant to replace.
 *
 * Disabled at the ends rather than hidden. A button that vanishes at the last
 * row moves the other one under the pointer, and somebody clicking through
 * twenty rows would have the target shift on the last click.
 */
function StepButton({ side, onClick, label }) {
  const off = !onClick;
  return (
    <button
      type="button"
      onClick={(event) => {
        event.stopPropagation();
        onClick?.();
      }}
      disabled={off}
      aria-label={label}
      title={`${label} (${side === "left" ? "←" : "→"})`}
      className={`fixed top-1/2 -translate-y-1/2 z-10 w-10 h-10 grid place-items-center
        rounded-full border-none backdrop-blur-sm transition-colors text-background
        ${side === "left" ? "left-2 sm:left-4" : "right-2 sm:right-4"}
        ${off
          ? "bg-foreground/15 text-background/40 cursor-not-allowed"
          : "bg-foreground/45 hover:bg-foreground/70 cursor-pointer"}`}
    >
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor"
           strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d={side === "left" ? "M15 6l-6 6 6 6" : "M9 6l6 6-6 6"} />
      </svg>
    </button>
  );
}

/**
 * @param onPrev,onNext  Step to the neighbouring row. Give either one and both
 *   buttons are drawn, the unavailable side disabled; give neither and there are
 *   no buttons at all. Bound to the arrow keys as well — the whole point of a
 *   stepper is not having to aim at anything.
 * @param toolbar  A second header row under the title, pinned with it.
 * @param footer   Pinned to the bottom of the panel, for the action the overlay
 *   is opened to take, so it stays in reach however long the evidence above runs.
 */
export function Modal({
  open, onClose, title, aside, toolbar, footer, children, maxWidth = "900px", onPrev, onNext,
}) {
  const steps = Boolean(onPrev || onNext);
  useEffect(() => {
    if (!open) return undefined;
    function onKey(event) {
      // Taken already by something open above this one -- a photograph opened
      // bigger -- whose Escape closes that, not the row.
      if (event.defaultPrevented) return;
      if (event.key === "Escape") {
        onClose?.();
        return;
      }
      // Never steal an arrow from a field. Nothing in these overlays takes text
      // today, but one added later would otherwise find its caret jumping rows.
      const node = event.target;
      const typing =
        node?.isContentEditable ||
        ["INPUT", "TEXTAREA", "SELECT"].includes(node?.tagName);
      if (typing || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key === "ArrowLeft" && onPrev) {
        event.preventDefault();
        onPrev();
      } else if (event.key === "ArrowRight" && onNext) {
        event.preventDefault();
        onNext();
      }
    }
    window.addEventListener("keydown", onKey);
    const held = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = held;
    };
  }, [open, onClose, onPrev, onNext]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={typeof title === "string" ? title : "Details"}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose?.();
      }}
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4 sm:p-8 backdrop-blur-sm"
    >
      {steps && (
        <>
          <StepButton side="left" onClick={onPrev} label="Previous" />
          <StepButton side="right" onClick={onNext} label="Next" />
        </>
      )}
      {/* With a footer the panel is held to the viewport and only its body
          scrolls, so the header and the footer both stay put. A sticky footer in
          the scrolling backdrop would stop short of the backdrop's padding and
          leave the evidence showing underneath it. */}
      <div
        className={`w-full bg-card text-card-foreground rounded-2xl shadow-2xl my-auto min-w-0 animate-in ${
          footer ? "flex flex-col overflow-hidden max-h-[calc(100dvh-2rem)] sm:max-h-[calc(100dvh-4rem)]" : ""
        }`}
        style={{ maxWidth }}
      >
        <div className="sticky top-0 z-10 flex flex-col gap-3 px-6 py-4 bg-card border-b border-divider rounded-t-2xl">
          <div className={`flex ${toolbar ? "items-start" : "items-center"} justify-between gap-3 flex-wrap`}>
            {typeof title === "string" ? (
              <h2 className="m-0 text-base font-bold text-foreground">{title}</h2>
            ) : (
              title
            )}
            <div className="flex items-center gap-2">
              {aside}
              <button
                type="button"
                onClick={onClose}
                aria-label="Close"
                title="Close (Esc)"
                className="w-8 h-8 grid place-items-center rounded-xl p-0 border-none bg-transparent cursor-pointer text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
              >
                <svg
                  viewBox="0 0 24 24"
                  width="15"
                  height="15"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  aria-hidden="true"
                >
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            </div>
          </div>
          {toolbar}
        </div>
        <div
          className={`px-6 py-5 flex flex-col gap-5 min-w-0 ${
            footer ? "flex-1 min-h-0 overflow-y-auto scroll-thin" : ""
          }`}
        >
          {children}
        </div>
        {footer && (
          <div className="shrink-0 px-6 py-4 bg-subtle border-t border-divider">{footer}</div>
        )}
      </div>
    </div>
  );
}

// ─── Badges and chips ────────────────────────────────────────────────────────
const CHIP =
  "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold tracking-wide";

/**
 * A stored verdict, as a badge.
 *
 * `match` is the only solid one — it is the single fact worth finding on a list, and
 * a filled pill finds it faster than a green one did. `no_match` is outlined because
 * it is the ordinary outcome. Only a genuine fault still takes a colour.
 */
const SOLID = "border border-foreground bg-foreground text-card";
const OUTLINE = "border border-border bg-card text-muted-foreground";
const NEUTRAL = "border border-border bg-muted text-secondary-foreground";
const FAULT = "border border-destructive/20 bg-destructive/5 text-destructive";

const BADGE_TONES = {
  error: FAULT,
  failed: FAULT,
  match: SOLID,
  success: SOLID,
  // The ingest log's own vocabulary, drawn on the same three steps: a row that
  // landed in the index is the fact worth finding, a row that was already there is
  // ordinary, and a row that did not land is the only fault.
  indexed: SOLID,
  no_match: OUTLINE,
  duplicate: NEUTRAL,
  skipped: NEUTRAL,
  partial: NEUTRAL,
  disabled: NEUTRAL,
  // The check run's vocabulary, on the same three steps. `flagged` is the one
  // solid fill on these two screens: a selfie the corpus already holds is the
  // single fact the whole section exists to surface, and it is found by weight
  // rather than by a red. `near` is the band under the bar — worth a second look,
  // not a finding — and `clear` is the ordinary outcome, so it is outlined.
  // None of the three is a fault: a duplicate is the answer, not a breakage.
  flagged: SOLID,
  near: NEUTRAL,
  clear: OUTLINE,
  checked: OUTLINE,
  // Where a duplicate was found. Both are solid, because both are the finding —
  // `batch` is if anything the sharper one: the same photograph submitted twice
  // inside a single window is not a stale corpus hit, it is a reuse nobody had
  // to go back a day to make.
  corpus: SOLID,
  batch: SOLID,
  // ...and where one was NOT found, despite the score. `self` is the query's own
  // link, already indexed, found again at 1.0000. Outlined, not solid: it looks
  // like the strongest possible finding and is not a finding at all, so it must
  // not carry the weight the other two earn.
  self: OUTLINE,
  // "We had nothing to compare it against" — an empty corpus or a filter that
  // matched nothing. Muted, because it is not a finding about the image at all,
  // and it must not be mistaken for `clear`, which asserts that something WAS
  // looked at and did not match.
  none: NEUTRAL,
  // Somebody at the site objected to a refusal and the photograph came through on
  // their word, so a person still has to rule on it. SOLID, like `flagged`: this
  // is work the screen exists to surface, and a challenged photograph whose pair
  // came back clean carries no other mark at all — muted, it would read as
  // settled and nobody would ever open it.
  challenged: SOLID,
  // What head office made of it. `approved` is the ordinary ending and takes the
  // outline the other ordinary outcomes take; `upheld` — the flag stands — is a
  // real fault and is the one of the pair that earns the destructive tone.
  approved: OUTLINE,
  upheld: FAULT,
};

/** `word` decides the tone; the second argument decides the case. A stored verdict is
 *  set in caps because it is a token, but a badge that spells out a sentence — "above
 *  the 0.90 threshold" — is a sentence, and caps make it shout. */
export function badgeClass(word, caps = true) {
  const tone = BADGE_TONES[String(word).toLowerCase()] || NEUTRAL;
  return `${CHIP} whitespace-nowrap font-semibold ${caps ? "uppercase" : ""} ${tone}`;
}

export function Badge({ word, children }) {
  return (
    <span className={badgeClass(word, children === undefined)}>
      {children ?? String(word).replace(/_/g, " ")}
    </span>
  );
}

/**
 * A hint on hover, in this app's own card rather than the browser's black box.
 *
 * `title` is what this replaces, and it was wrong in two ways where it was used:
 * the box is the platform's, so it looks like nothing else on the screen, and a
 * long sentence in one comes out re-wrapped however the browser feels.
 *
 * **Fixed, not absolute, and that is the whole reason this is a component.** The
 * things worth explaining sit in table cells, and `DataTable` gives every cell
 * `overflow-hidden` inside a scrolling body -- an absolutely positioned panel is
 * clipped by both. A fixed one is positioned off the trigger's own rectangle and
 * escapes them, at the cost of having to close itself when the page scrolls out
 * from under it.
 *
 * Opens on focus as well as hover, so it is reachable without a mouse.
 */
export function Tip({ children, text, width = 260 }) {
  const [at, setAt] = useState(null);
  const ref = useRef(null);

  const show = () => {
    const box = ref.current?.getBoundingClientRect();
    if (!box) return;
    // Kept on screen: a mark in the first column would otherwise hang a
    // centred panel off the left edge.
    const half = width / 2;
    const middle = box.left + box.width / 2;
    setAt({
      top: box.top,
      left: Math.min(Math.max(middle, half + 8), window.innerWidth - half - 8),
    });
  };
  const hide = () => setAt(null);

  useEffect(() => {
    if (!at) return undefined;
    // The panel is pinned to the viewport and the trigger is not, so anything
    // that moves the page underneath it makes it point at the wrong row.
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return () => {
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
    };
  }, [at]);

  return (
    <>
      <span
        ref={ref}
        tabIndex={0}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        className={`inline-flex rounded-full ${focusRing}`}
      >
        {children}
      </span>
      {at && (
        <span
          role="tooltip"
          style={{ top: at.top, left: at.left, width }}
          className="fixed z-50 -translate-x-1/2 -translate-y-full -mt-2 px-3 py-2 rounded-2xl
            border border-divider bg-card text-card-foreground text-[11px] leading-relaxed
            shadow-lg pointer-events-none"
        >
          {text}
        </span>
      )}
    </>
  );
}

/** A pill of `label: value`, for the metadata under a headline number. */
export function Chip({ label, children }) {
  return (
    <span className={`${CHIP} bg-muted text-muted-foreground`}>
      <span>{label}</span>
      <span className="font-mono text-foreground">{children}</span>
    </span>
  );
}

// ─── Numbers ─────────────────────────────────────────────────────────────────
/**
 * One measured number and what it is.
 *
 * `danger` is the only tone that takes a colour, and it takes it because a non-zero
 * failure count is the one number on these rows that is a fault rather than a fact.
 */
// `sm` is for a row of counters that is context rather than the subject of the
// screen -- it takes the same card and the same type scale, one step down, so a
// page can carry both without them competing to be read first.
const STAT_SIZES = { sm: "text-base", md: "text-xl", lg: "text-[28px]" };
const STAT_PADDING = { sm: "px-4 py-3 gap-0.5", md: "p-5 gap-1", lg: "p-5 gap-1" };

export function Stat({ label, value, note, tone = "default", size = "md", onClick, active }) {
  const danger = tone === "danger";
  // A counter that also narrows the table below it. Given `onClick` the tile
  // becomes a real button — focusable, and on the keyboard — rather than a div
  // that happens to respond to a pointer. `active` is what stops the shortcut
  // being a one-way trip: without it the row would say nothing about which of
  // these the table is currently showing.
  const Tag = onClick ? "button" : "div";
  return (
    <Tag
      type={onClick ? "button" : undefined}
      onClick={onClick}
      aria-pressed={onClick ? !!active : undefined}
      // A tile is a card, so it is drawn like one — the same white, radius and lift as
      // every other. What used to set it apart was a border; on a grey page it is the
      // shadow that does.
      className={`bg-card border rounded-xl shadow min-w-0 flex flex-col text-left ${
        STAT_PADDING[size] || STAT_PADDING.md
      } ${
        active
          ? "border-primary ring-1 ring-primary/30"
          : danger
            ? "border-destructive/30"
            : "border-transparent"
      } ${onClick ? `cursor-pointer transition hover:shadow-md hover:border-primary/50 ${focusRing}` : ""}`}
    >
      <Eyebrow className={danger ? "text-destructive" : ""}>{label}</Eyebrow>
      <span
        className={`font-mono tabular-nums font-bold leading-tight tracking-tight ${
          STAT_SIZES[size] || STAT_SIZES.md
        } ${danger ? "text-destructive" : tone === "muted" ? "text-muted-foreground" : ""}`}
      >
        {value}
      </span>
      {note && <span className="text-[11px] text-muted-foreground">{note}</span>}
    </Tag>
  );
}

/** The row of tiles. `size` is set here rather than on each tile because it is a
 *  property of the row — the eight-tile corpus report reads at one size, the
 *  five-tile run counters at another, and no row mixes the two. */
export function StatRow({ children, min = "150px", size = "md" }) {
  return (
    <div
      className="grid gap-5"
      style={{ gridTemplateColumns: `repeat(auto-fit, minmax(${min}, 1fr))` }}
    >
      {Children.map(children, (child) =>
        isValidElement(child) && size !== "md" ? cloneElement(child, { size }) : child
      )}
    </div>
  );
}

/** One share of a whole: a label, a percentage and a bar. */
export function MixBar({ label, share, value, mono }) {
  const pct = `${Math.round((share || 0) * 100)}%`;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <span className={`text-xs text-muted-foreground ${mono ? "font-mono" : ""}`}>{label}</span>
        <span className="font-mono tabular-nums text-xs font-medium text-foreground">
          {value ?? pct}
        </span>
      </div>
      <div className="h-2 rounded-full bg-muted overflow-hidden">
        <div className="h-full rounded-full bg-primary" style={{ width: pct }} />
      </div>
    </div>
  );
}

/**
 * Which page numbers to draw for `page` of `pages`, with gaps as nulls.
 *
 * Always the first and the last, always the current and its neighbours, and a
 * gap marker for whatever is skipped: `1 … 9 10 11 … 40`. The width is fixed at
 * seven slots whatever the total, so the row does not reflow as somebody pages
 * through it — a pager whose buttons move under the pointer is one you click
 * twice by accident.
 *
 * A gap is only drawn where it hides MORE than one number: with 6 pages,
 * `1 … 3 4 5 6` would put an ellipsis over a single hidden `2`, which is a
 * wider, less useful control than just showing it.
 */
export function pageNumbers(page, pages, window = 1) {
  if (pages <= 7) return Array.from({ length: pages }, (_, index) => index + 1);
  const wanted = new Set([1, pages, page]);
  for (let step = 1; step <= window; step += 1) {
    wanted.add(page - step);
    wanted.add(page + step);
  }
  // Keep the row the same width when the current page is at either end.
  if (page <= 3) [2, 3, 4].forEach((n) => wanted.add(n));
  if (page >= pages - 2) [pages - 3, pages - 2, pages - 1].forEach((n) => wanted.add(n));

  const shown = [...wanted].filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b);
  const out = [];
  let previous = 0;
  for (const number of shown) {
    if (previous && number - previous > 1) out.push(number - previous === 2 ? previous + 1 : null);
    out.push(number);
    previous = number;
  }
  return out;
}

/**
 * Numbered paging: ‹ 1 … 9 10 11 … 40 ›
 *
 * Takes `offset`/`limit` rather than a page number, because that is what every
 * list route on this API is asked in — a component that spoke pages would make
 * each caller do the same arithmetic, and one of them would get it wrong.
 *
 * Draws nothing at all when everything fits on one page. A pager under a list
 * that cannot be paged is a control that only ever says no.
 */
export function Pager({ total, limit, offset, onOffset, className = "" }) {
  const per = Math.max(1, Number(limit) || 1);
  const pages = Math.max(1, Math.ceil((Number(total) || 0) / per));
  if (pages <= 1) return null;
  const page = Math.min(pages, Math.floor((Number(offset) || 0) / per) + 1);

  const go = (next) => onOffset((Math.min(pages, Math.max(1, next)) - 1) * per);
  const arrow =
    "w-7 h-7 grid place-items-center rounded-lg border border-border bg-card text-muted-foreground shadow-sm " +
    "enabled:cursor-pointer enabled:hover:bg-subtle enabled:hover:text-foreground " +
    "disabled:opacity-40 disabled:cursor-default transition-colors";

  return (
    <nav
      aria-label="Pages"
      className={`flex items-center gap-1 shrink-0 ${className}`}
    >
      <button type="button" className={arrow} onClick={() => go(page - 1)}
              disabled={page <= 1} aria-label="Previous page" title="Previous">
        <svg viewBox="0 0 16 16" className="w-3.5 h-3.5" aria-hidden="true">
          <path d="M10 3.5 5.5 8l4.5 4.5" fill="none" stroke="currentColor"
                strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {pageNumbers(page, pages).map((number, index) =>
        number === null ? (
          // Inert, and says so: an ellipsis that looked pressable would be the
          // one control here that does nothing when pressed.
          <span key={`gap-${index}`} aria-hidden="true"
                className="w-5 text-center text-[11px] text-muted-foreground select-none">
            …
          </span>
        ) : (
          <button
            key={number}
            type="button"
            onClick={() => go(number)}
            aria-current={number === page ? "page" : undefined}
            className={`min-w-7 h-7 px-1.5 rounded-lg border text-[11px] font-mono tabular-nums shadow-sm
              cursor-pointer transition-colors ${
                number === page
                  ? "bg-primary text-primary-foreground border-transparent font-semibold"
                  : "bg-card text-muted-foreground border-border hover:bg-subtle hover:text-foreground"
              }`}
          >
            {number}
          </button>
        ),
      )}

      <button type="button" className={arrow} onClick={() => go(page + 1)}
              disabled={page >= pages} aria-label="Next page" title="Next">
        <svg viewBox="0 0 16 16" className="w-3.5 h-3.5" aria-hidden="true">
          <path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor"
                strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
    </nav>
  );
}

/**
 * The page when there is no page: nothing loaded, and why.
 *
 * Four states, and the reason they are one component is that a reviewer has to
 * be able to tell them apart at a glance. A blank screen means the same thing
 * whatever caused it, and the three causes here need three different actions:
 *
 *   loading   the first check has not come back. No action; do not offer one.
 *   offline   nothing is answering at the address in the rail. Their fix is the
 *             address or the server, so both are named.
 *   database  the API answers and a database does not. The service still works
 *             -- it simply keeps no record -- so this says which half is down
 *             rather than implying the whole thing is.
 *   empty     everything is up and there is genuinely nothing. The one state
 *             that is not a fault, and the only one drawn without a retry.
 *
 * Deliberately the same card, radius and shadow as every other panel: a fault
 * is still part of the product, and a differently-shaped page for it reads as a
 * crash rather than as a state.
 */
const STATE_ART = {
  loading: (
    <>
      <circle cx="24" cy="24" r="15" opacity="0.18" />
      <path d="M39 24a15 15 0 0 0-15-15" strokeLinecap="round">
        <animateTransform attributeName="transform" type="rotate" from="0 24 24"
                          to="360 24 24" dur="0.9s" repeatCount="indefinite" />
      </path>
    </>
  ),
  offline: (
    <>
      <path d="M6 18a26 26 0 0 1 36 0" opacity="0.3" strokeLinecap="round" />
      <path d="M13 26a16 16 0 0 1 22 0" opacity="0.5" strokeLinecap="round" />
      <path d="M19.5 33.5a7 7 0 0 1 9 0" strokeLinecap="round" />
      <circle cx="24" cy="40" r="1.6" fill="currentColor" stroke="none" />
      <path d="M9 9 39 39" strokeLinecap="round" />
    </>
  ),
  database: (
    <>
      <ellipse cx="24" cy="12" rx="14" ry="4.5" />
      <path d="M38 12v10c0 2.5-6.3 4.5-14 4.5S10 24.5 10 22V12" />
      <path d="M38 24v10c0 2.5-6.3 4.5-14 4.5S10 36.5 10 34V24" opacity="0.45" />
      <path d="M17 17 31 31" strokeLinecap="round" />
    </>
  ),
  empty: (
    <>
      <rect x="9" y="11" width="30" height="26" rx="3" opacity="0.35" />
      <path d="M9 30l8-7 6 5 5-4 10 8" opacity="0.55" />
      <circle cx="18" cy="19" r="2.5" opacity="0.55" />
    </>
  ),
};

export function PageState({ kind = "empty", title, detail, action, onRetry, children }) {
  const fault = kind === "offline" || kind === "database";
  return (
    <div className="flex-1 grid place-items-center py-16 px-5">
      <div
        className={`w-full max-w-md flex flex-col items-center gap-4 text-center
          bg-card border rounded-2xl shadow-sm px-8 py-10 ${
            fault ? "border-destructive/30" : "border-divider"
          }`}
      >
        <svg
          viewBox="0 0 48 48"
          className={`w-12 h-12 ${fault ? "text-destructive/70" : "text-muted-foreground/60"}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          {STATE_ART[kind] || STATE_ART.empty}
        </svg>

        <div className="flex flex-col gap-1.5">
          <h2 className="m-0 text-base font-semibold text-foreground">{title}</h2>
          {detail && (
            <p className="m-0 text-xs text-muted-foreground leading-relaxed max-w-[46ch]">
              {detail}
            </p>
          )}
        </div>

        {children}

        {onRetry && (
          <Btn kind="secondary" onClick={onRetry}>
            {action || "Try again"}
          </Btn>
        )}
      </div>
    </div>
  );
}

export function Progress({ value }) {
  return (
    <div className="h-1 bg-muted overflow-hidden">
      <div
        className="h-full bg-primary transition-[width] duration-150 ease-linear"
        style={{ width: `${value}%` }}
      />
    </div>
  );
}

/**
 * A bar for work that is still happening, in the three states such work is in.
 *
 * `Progress` above is a fraction of a known whole, driven by a fake clock while one
 * request is out. This one is read off a loop that nobody is waiting at, so it has to
 * say which of three things is true — and the difference between them is the whole
 * point of the card it sits in:
 *
 *   `value` a number  there is a worklist and this much of it is behind us. Filled,
 *                     with a sheen crossing the fill so a stalled watcher and a busy
 *                     one do not draw the same still picture.
 *   `value` null      working, with no end to be a fraction of. A short segment
 *                     sweeps the track: motion means alive, position means nothing.
 *   `quiet`           caught up and waiting. The track breathes and no segment
 *                     travels, because nothing is being worked through.
 *
 * The sweep is not a spinner with extra steps. A spinner says "your request is out";
 * this says "the loop is still turning", which is the one question the auto watcher's
 * card exists to answer when every counter on it has stopped moving.
 */
export function ActivityBar({ value = null, left, right, quiet = false }) {
  const pct = value == null ? null : Math.max(0, Math.min(100, Math.round(value * 100)));
  return (
    <div className="flex flex-col gap-1.5">
      {(left || right) && (
        <div className="flex items-baseline justify-between gap-3">
          <span className="text-[11px] text-muted-foreground">{left}</span>
          <span className="font-mono tabular-nums text-[11px] text-muted-foreground">{right}</span>
        </div>
      )}
      {/* Indeterminate leaves `aria-valuenow` off deliberately: that is what tells a
          screen reader "busy, length unknown" rather than "0 per cent done". */}
      <div
        className="relative h-1.5 rounded-full bg-muted overflow-hidden"
        role="progressbar"
        aria-valuemin={pct == null ? undefined : 0}
        aria-valuemax={pct == null ? undefined : 100}
        aria-valuenow={pct ?? undefined}
        aria-label={typeof left === "string" && left ? left : "Working"}
      >
        {pct == null ? (
          quiet ? (
            <div className="absolute inset-0 rounded-full bg-muted-foreground/25 bar-breathe" />
          ) : (
            <div className="absolute inset-y-0 left-0 rounded-full bg-primary bar-sweep" />
          )
        ) : (
          <div
            className="relative h-full rounded-full bg-primary overflow-hidden transition-[width] duration-500 ease-out"
            style={{ width: `${pct}%` }}
          >
            <div className="absolute inset-0 bar-sheen" />
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Banners ─────────────────────────────────────────────────────────────────
/**
 * A bordered box and nothing else.
 *
 * `ok` and `warn` are deliberately neutral: they report something that happened or
 * something to note — both need to be read, neither needs to be alarming — and the
 * one box that IS alarming stays red so it cannot be confused with them.
 *
 * `flag` is the fourth, and the panel is specific about it: the possible-duplicate
 * banner is tinted in the accent rather than in red. A duplicate is not a fault — it
 * is the answer the screen was asked for — so it takes the colour that means "this is
 * the thing you came to find" and not the one that means "something broke".
 */
export function Notice({ tone = "bad", children }) {
  if (!children) return null;
  const tones = {
    ok: "border-border bg-subtle text-muted-foreground",
    warn: "border-border bg-subtle text-foreground",
    flag: "border-primary/20 bg-primary/5 text-primary",
    bad: "border-destructive/15 bg-destructive/5 text-destructive font-semibold",
  };
  return (
    <div
      className={`border rounded-xl px-4 py-3 text-xs leading-relaxed ${tones[tone] || tones.bad}`}
    >
      {children}
    </div>
  );
}

// ─── Images ──────────────────────────────────────────────────────────────────
/** A turn of `degrees` folded back into 0–360, so 450 and -270 are both 90. */
export function turn(degrees) {
  return (((Number(degrees) || 0) % 360) + 360) % 360;
}

/**
 * The largest `natural` that still fits inside `frame` once turned by `degrees`.
 *
 * `object-contain` only knows about the upright box, so a turned image would spill
 * out of the frame and be clipped. The rotated bounding box of a w×h image is
 * (w·|cos| + h·|sin|) wide and (w·|sin| + h·|cos|) tall; the smaller of the two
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
  className = "rounded-2xl",
  rotation = 0,
  // Off where the frame sits flush inside a card that already draws the edge.
  bordered = true,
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
      className={`relative flex items-center justify-center overflow-hidden ${bordered ? "border border-border" : ""} bg-subtle text-muted-foreground ${className}`}
      style={{ aspectRatio: ratio, maxHeight }}
    >
      {src ? (
        <EvidenceImage
          src={src}
          alt={alt || ""}
          onLoad={(event) =>
            setNatural({
              width: event.target.naturalWidth || 1,
              height: event.target.naturalHeight || 1,
            })
          }
          // The whole frame, never a crop: two selfies compared side by side have
          // to be the same size on the same ground, or the comparison is between
          // two framings rather than two photographs.
          className={fitted ? "block" : "block w-full h-full object-contain"}
          style={
            fitted
              ? {
                  width: `${fitted.width}px`,
                  height: `${fitted.height}px`,
                  transform: `rotate(${degrees}deg)`,
                }
              : undefined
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
        <span className="absolute top-2 left-2 px-1.5 py-0.5 rounded-lg bg-black/55 text-white text-[10px] font-medium tracking-wide">
          {tag}
        </span>
      )}
    </div>
  );
}

/**
 * One photograph as big as the window allows, over everything else on the page.
 *
 * Opened from a photograph inside an overlay, so it sits above the overlay and
 * takes Escape and the arrows before it does: Escape closes the photograph, not
 * the row somebody was reading, and the arrows do not step rows behind it. A
 * click anywhere closes it. In a portal, because the overlay's panel animates,
 * and a fixed box inside a transformed one is fixed to that box, not the window.
 *
 * `rotation` is the turn the card was showing, so the photograph is the same way
 * up bigger as it was small. Turned sideways, its width is bounded by the
 * window's height and its height by the window's width.
 */
export function PhotoLightbox({ src, label, rotation = 0, onClose }) {
  useEffect(() => {
    function onKey(event) {
      if (!["Escape", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);
  const degrees = turn(rotation);
  const sideways = degrees === 90 || degrees === 270;
  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={label}
      onClick={(event) => {
        // Not on to the overlay's backdrop, which would read it as a click outside.
        event.stopPropagation();
        onClose();
      }}
      className="fixed inset-0 z-[60] grid place-items-center bg-black/80 p-4 cursor-zoom-out"
    >
      <EvidenceImage
        src={src}
        alt={label}
        className="block object-contain rounded-lg shadow-2xl bg-subtle"
        style={{
          maxWidth: sideways ? "88vh" : "94vw",
          maxHeight: sideways ? "94vw" : "88vh",
          transform: degrees ? `rotate(${degrees}deg)` : undefined,
        }}
      />
      <button
        type="button"
        aria-label="Close the photograph"
        title="Close (Esc)"
        className="absolute top-4 right-4 w-9 h-9 grid place-items-center rounded-xl border-0
          bg-white/15 text-white cursor-pointer hover:bg-white/25 focus-visible:outline-none
          focus-visible:ring-[3px] focus-visible:ring-white/50"
      >
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
          strokeWidth="2" strokeLinecap="round" aria-hidden="true">
          <path d="M18 6 6 18M6 6l12 12" />
        </svg>
      </button>
    </div>,
    document.body,
  );
}

/**
 * One card in a horizontal rail of candidates.
 *
 * Two screens draw this rail — Match ranks the corpus against a link, Ingest check
 * ranks it against a whole window of them — and they were carrying the same fifty
 * lines twice. They ask different questions and label the tile differently, so the
 * label and the second line are the caller's; the frame, the score, the bar and the
 * truncation are not, because a rail that reads one way on Match and another on
 * Ingest check is two rails.
 *
 * `RAIL_TILE` is split out because the rail also holds one tile that is NOT a
 * candidate — the query's own photograph, unranked and unclickable — and it has to
 * be the same 152px box or the row does not line up.
 */
export const RAIL_TILE = "shrink-0 w-[152px] min-w-0 flex flex-col gap-1.5 p-2 rounded-2xl border";

export function CandidateTile({ src, tag, tagFilled, score, id, note, on, onClick, title }) {
  const value = Number(score);
  const pct = Number.isFinite(value) ? value : 0;
  return (
    <button
      type="button"
      onClick={onClick}
      title={title || ""}
      aria-pressed={on === undefined ? undefined : !!on}
      className={`${RAIL_TILE} overflow-hidden text-left cursor-pointer transition-colors ${
        on ? "bg-primary/10 border-primary" : "bg-card border-border hover:border-muted-foreground/40"
      }`}
    >
      <div className="relative">
        <ImageFrame src={src} alt="" className="rounded-lg" maxHeight="none" />
        {/* Filled for the tile the finding is about — which is not always rank 1:
            the rail is in display order, and the scene evidence can put a weaker
            photograph in front. A fill finds it without a second colour. */}
        <span
          className={`absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded-lg text-[9.5px] font-semibold tracking-wide ${
            tagFilled ? "bg-primary text-primary-foreground" : "bg-black/55 text-white"
          }`}
        >
          {tag}
        </span>
      </div>
      <div className="flex items-baseline justify-between gap-1.5">
        <span className="font-mono tabular-nums text-base font-bold tracking-tight">
          {Number.isFinite(value) ? value.toFixed(3) : EMPTY}
        </span>
        <span className="text-[10px] uppercase tracking-wide text-muted-foreground">similar</span>
      </div>
      <div className="h-1 rounded-full bg-muted overflow-hidden">
        <div className="h-full rounded-full bg-primary" style={{ width: `${(pct * 100).toFixed(1)}%` }} />
      </div>
      <div className="flex flex-col gap-px min-w-0 overflow-hidden">
        <span className="block max-w-full font-mono text-[10px] text-muted-foreground truncate">
          {id}
        </span>
        {/* Em dash rather than nothing when the caller has no second line: an
            unknown distance is not a short one, and a tile that loses a row is a
            tile the next one no longer lines up with. */}
        <span className="block max-w-full text-[10px] text-muted-foreground truncate">
          {note || EMPTY}
        </span>
      </div>
    </button>
  );
}

/* Two jobs, two controls -- which is how every photo tool splits this, and the
   reason a single 360° knob was the wrong instrument for either.

   *Orienting* a sideways photograph is a quarter turn: four possible answers, so it
   is two buttons, not a continuous range. *Straightening* one is a couple of degrees
   either way, so it is a bounded track read against tick marks. Both Lightroom and
   Apple Photos bound the straighten range to ±45°, and Google Photos to the same in
   1° steps; none of the three offers a knob. */
const FINE_RANGE = 45;
// Release the thumb this close to level and it goes level -- Apple's magnetic snap.
// Without it the track can only ever land near zero, never on it.
const SNAP_DEGREES = 1.5;

/* Feather's rotate-cw / rotate-ccw (MIT). Drawn rather than typed: ↺ and ↻ are
   font-dependent, and in the app's stack they render thin and off-baseline. */
const ROTATE_LEFT_PATH = "M3.51 15a9 9 0 1 0 2.13-9.36L1 10";
const ROTATE_RIGHT_PATH = "M20.49 15a9 9 0 1 1-2.12-9.36L23 10";

const ICON_BTN =
  "inline-flex items-center justify-center rounded-lg border-none bg-transparent " +
  "text-muted-foreground enabled:cursor-pointer enabled:hover:bg-card " +
  "enabled:hover:text-foreground disabled:cursor-default";

// ─── Approve / disapprove ───────────────────────────────────────────────────
function TickIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="12"
      height="12"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M4 12.5 9.5 18 20 6" />
    </svg>
  );
}

function CrossIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="12"
      height="12"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.75"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M6 6 18 18M18 6 6 18" />
    </svg>
  );
}

/**
 * A reviewer's own tick or cross on a row, kept apart from whatever the model
 * decided about it — see `app/core/approval_record.py`. Two small round
 * buttons, never more than one filled at once.
 *
 * `value` is three-state: `true` approved, `false` disapproved, `null`/
 * `undefined` undecided. Pressing the one already filled clears it back to
 * undecided rather than doing nothing — the same "press it again to turn it
 * off" rule the Verdict screen's own reason tiles use, so a decision is never
 * a one-way trip with no third control to undo it.
 *
 * Every button here stops its click from reaching a parent row: this is meant
 * to sit inside a clickable table row or card, and pressing it must decide the
 * approval, not also open or close whatever it is sitting in.
 */
export function ApprovalButtons({
  value,
  onApprove,
  onDisapprove,
  onClear,
  busy,
  size = "md",
  className = "",
}) {
  const dim = size === "sm" ? "w-6 h-6" : "w-7 h-7";
  function press(event, isApproved, action) {
    event.stopPropagation();
    if (value === isApproved) onClear?.();
    else action?.();
  }
  return (
    <span className={`inline-flex items-center gap-1.5 ${className}`}>
      <button
        type="button"
        title={value === true ? "Approved — press to clear" : "Approve"}
        aria-pressed={value === true}
        disabled={busy}
        onClick={(event) => press(event, true, onApprove)}
        className={`${dim} shrink-0 inline-flex items-center justify-center rounded-full border transition-colors disabled:opacity-50 disabled:cursor-not-allowed enabled:cursor-pointer ${
          value === true
            ? "bg-primary text-primary-foreground border-transparent"
            : "bg-card text-muted-foreground border-border hover:border-primary/50 hover:text-primary"
        }`}
      >
        <TickIcon />
      </button>
      <button
        type="button"
        title={value === false ? "Disapproved — press to clear" : "Disapprove"}
        aria-pressed={value === false}
        disabled={busy}
        onClick={(event) => press(event, false, onDisapprove)}
        className={`${dim} shrink-0 inline-flex items-center justify-center rounded-full border transition-colors disabled:opacity-50 disabled:cursor-not-allowed enabled:cursor-pointer ${
          value === false
            ? "bg-destructive text-white border-transparent"
            : "bg-card text-muted-foreground border-border hover:border-destructive/50 hover:text-destructive"
        }`}
      >
        <CrossIcon />
      </button>
    </span>
  );
}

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
      onClick={onClick}
      disabled={disabled}
      title={left ? "Quarter turn left" : "Quarter turn right"}
      aria-label={left ? "Rotate 90° left" : "Rotate 90° right"}
      className={`${ICON_BTN} w-6 h-6 shrink-0 p-0`}
    >
      <RotateIcon left={left} />
    </button>
  );
}

/**
 * Turn one image without touching what is stored.
 *
 * A selfie taken sideways is still the same photograph, and the corpus keeps the
 * bytes it was given -- so this is a viewing control only. Nothing here is sent
 * anywhere and nothing re-runs the match.
 *
 * `value` is the whole rotation in degrees; the quarter turns and the fine track are
 * two ways into the same number, decomposed on the way in and recombined on the way
 * out.
 */
export function RotateControl({ value = 0, onChange, disabled }) {
  // Held only while the readout is being typed in, for the same reason as Slider's
  // box: a half-finished "-1" is not yet an angle.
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
    // The degree sign the box prints is stripped back off, so what it shows can be
    // edited in place. Tested on the stripped text, not the raw: "abc" strips to "",
    // and `Number("")` is 0 -- which would read as "set upright".
    const digits = String(raw).replace(/[^\d.+-]/g, "");
    const number = Number(digits);
    setTyping(null);
    if (digits !== "" && Number.isFinite(number)) onChange(turn(number));
  }

  return (
    <div
      // Wraps rather than overflows. Its parts have a hard floor of about 240px — two
      // quarter-turn buttons, a track, a typeable readout and a reset — and a panel
      // narrower than that used to push the control out of its own card.
      className={`flex flex-wrap items-center gap-2 min-h-8 px-2 py-1 rounded-xl border border-border bg-subtle ${
        disabled ? "opacity-50" : ""
      }`}
    >
      <QuarterButton left onClick={() => onChange(turn(degrees - 90))} disabled={disabled} />
      <QuarterButton onClick={() => onChange(turn(degrees + 90))} disabled={disabled} />

      <div className="w-px h-4 bg-border" />

      {/* The straighten track. Ticks every 5°, and a taller one at level. */}
      <div className="relative flex-1 min-w-[48px] h-6">
        <div aria-hidden="true" className="fine-ticks absolute left-0 right-0 top-2 h-2" />
        <div
          aria-hidden="true"
          className="absolute left-1/2 top-[3px] -ml-px w-px h-[18px] bg-muted-foreground/55"
        />
        <input
          type="range"
          className="fine-range"
          min={-FINE_RANGE}
          max={FINE_RANGE}
          step={0.5}
          value={fine}
          disabled={disabled}
          onChange={(event) => setFine(Number(event.target.value))}
          title={`Straighten · ±${FINE_RANGE}°`}
          aria-label="Straighten"
          aria-valuetext={`${fine}° off the nearest quarter turn`}
        />
      </div>

      {/* Typeable, like Lightroom's: an angle argued over cannot always be dragged
          to, and the whole rotation is the number worth showing. */}
      <input
        type="text"
        inputMode="decimal"
        value={typing ?? `${Number(degrees.toFixed(1))}°`}
        disabled={disabled}
        onChange={(event) => setTyping(event.target.value)}
        onBlur={(event) => commitTyped(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
          if (event.key === "Escape") setTyping(null);
        }}
        title="Whole rotation"
        aria-label="Rotation in degrees"
        className={`w-[52px] shrink-0 h-[22px] px-1 rounded-lg border border-transparent bg-transparent
          text-right font-mono tabular-nums text-[11px]
          enabled:hover:border-border enabled:hover:bg-card
          focus:border-border focus:bg-card outline-none
          ${rotated ? "text-primary" : "text-muted-foreground"}`}
      />

      <button
        type="button"
        onClick={() => onChange(0)}
        disabled={disabled}
        title="Back to upright"
        // Held rather than unmounted, so nothing shifts when it appears.
        className={`${ICON_BTN} h-[22px] px-1.5 text-[11px] ${rotated ? "visible" : "invisible"}`}
      >
        reset
      </button>
    </div>
  );
}

/**
 * The same tokens as Tailwind scale names.
 *
 * Every colour resolves to a `--vv-*` custom property rather than a hex, so a
 * Tailwind build and a plain-CSS build theme identically — and switching theme
 * stays one attribute on <html> instead of a rebuild.
 *
 * Usage:
 *   // tailwind.config.js
 *   module.exports = { presets: [require("./design/tailwind.preset.js")] };
 *
 * The five themes live in design/tokens.css; nothing here needs to know how
 * many there are.
 */
const token = (name) => `var(--vv-${name})`;

module.exports = {
  theme: {
    extend: {
      colors: {
        bg: token("bg"),
        surface: token("surface"),
        sunken: token("sunken"),
        hover: token("hover"),
        line: { DEFAULT: token("border"), strong: token("border-strong") },
        ink: { DEFAULT: token("text"), muted: token("muted"), faint: token("faint") },
        accent: {
          DEFAULT: token("accent"),
          hover: token("accent-hover"),
          fg: token("accent-fg"),
          subtle: token("accent-subtle"),
          border: token("accent-border"),
        },
        // Status. Fixed across every theme: their job is to mean the same thing
        // whatever ground they sit on. Never use them decoratively.
        ok: { DEFAULT: token("ok"), bg: token("ok-bg"), border: token("ok-border") },
        warn: { DEFAULT: token("warn"), bg: token("warn-bg"), border: token("warn-border") },
        bad: { DEFAULT: token("bad"), bg: token("bad-bg"), border: token("bad-border") },
        scrim: token("scrim"),
      },

      fontFamily: {
        sans: ["IBM Plex Sans", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["IBM Plex Mono", "ui-monospace", "SFMono-Regular", "monospace"],
      },

      fontSize: {
        "2xs": ["9.5px", { lineHeight: "1.3" }],
        xs: ["11px", { lineHeight: "1.45" }],
        sm: ["12px", { lineHeight: "1.5" }],
        base: ["13px", { lineHeight: "1.5" }],
        lg: ["15px", { lineHeight: "1.25" }],
        xl: ["19px", { lineHeight: "1.25", letterSpacing: "-0.01em" }],
        "2xl": ["26px", { lineHeight: "1.15", letterSpacing: "-0.02em" }],
        "3xl": ["34px", { lineHeight: "1.05", letterSpacing: "-0.02em" }],
      },

      spacing: {
        1: "4px",
        2: "6px",
        3: "8px",
        4: "12px",
        5: "16px",
        6: "20px",
      },

      borderRadius: {
        sm: "4px",
        DEFAULT: "6px",
        md: "6px",
        lg: "10px",
        pill: "999px",
      },

      boxShadow: {
        sm: "0 1px 2px rgba(16,22,28,.06)",
        md: "0 2px 8px rgba(16,22,28,.08)",
        // The mark on a cell that differs from the query. An inset rule, not a
        // fill: see the note on .vv-diff in system.css.
        diff: "inset 2px 0 0 var(--vv-accent)",
      },

      height: {
        chip: "22px",
        control: "32px",
        "control-sm": "28px",
        button: "34px",
        row: "34px",
        head: "44px",
      },

      // The working layout: fixed controls column, evidence taking the rest.
      // `minmax(0,1fr)` and not `1fr`, or a 55-column table pushes the grid
      // past the viewport instead of scrolling inside it.
      gridTemplateColumns: {
        work: "minmax(300px, 340px) minmax(0, 1fr)",
        "work-wide": "minmax(320px, 380px) minmax(0, 1fr)",
      },

      maxWidth: { app: "1680px", prose: "70ch" },

      transitionDuration: { DEFAULT: "120ms" },
    },
  },
};

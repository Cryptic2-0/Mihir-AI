/**
 * The five themes, and the variables they set.
 *
 * The theme choice has not been made. All five are complete; picking one is a
 * click in the header, and shipping with one is deleting the other four from
 * this array. Nothing else in the app names a colour, so that is the whole
 * cost of the decision — and reskinning to Shyam Steel brand colours later is
 * an edit to this file and no other.
 *
 * The verdict colours are deliberately absent: they live in app.css because
 * they must mean the same thing under every theme.
 */
export const THEMES = [
  {
    id: "mill",
    name: "Mill",
    title: "Mill — steel grey, blue-steel accent",
    v: {
      bg: "#f4f6f8",
      surface: "#ffffff",
      sunken: "#eaeef2",
      hover: "#f1f4f7",
      border: "#dfe5ea",
      borderStrong: "#c2cbd4",
      text: "#12171c",
      muted: "#58636e",
      faint: "#8894a0",
      accent: "#2f6fed",
      accentHover: "#2459c9",
      accentFg: "#ffffff",
      accentSubtle: "#e9f0ff",
      accentBorder: "#bcd2fb",
    },
  },
  {
    id: "foundry",
    name: "Foundry",
    title: "Foundry — kraft ground, rust accent",
    v: {
      bg: "#f7f3ec",
      surface: "#fffdf9",
      sunken: "#efe8dd",
      hover: "#f6f1e8",
      border: "#e4dbcb",
      borderStrong: "#cbbda6",
      text: "#1e1a15",
      muted: "#6a6053",
      faint: "#9b9184",
      accent: "#9c4221",
      accentHover: "#7d3419",
      accentFg: "#fffdf9",
      accentSubtle: "#f9eae0",
      accentBorder: "#e6c4ab",
    },
  },
  {
    id: "ledger",
    name: "Ledger",
    title: "Ledger — audit paper, ink navy accent",
    v: {
      bg: "#f5f5f3",
      surface: "#ffffff",
      sunken: "#ebebe7",
      hover: "#f2f2ef",
      border: "#e0e0da",
      borderStrong: "#c4c4bc",
      text: "#14161a",
      muted: "#5a5f66",
      faint: "#8a9098",
      accent: "#1f3d7a",
      accentHover: "#16305f",
      accentFg: "#ffffff",
      accentSubtle: "#e8edf8",
      accentBorder: "#c2cee8",
    },
  },
  {
    id: "survey",
    name: "Survey",
    title: "Survey — field green, surveyor teal accent",
    v: {
      bg: "#f0f5f4",
      surface: "#ffffff",
      sunken: "#e5eeec",
      hover: "#edf4f3",
      border: "#d9e6e3",
      borderStrong: "#bacfca",
      text: "#101a19",
      muted: "#506661",
      faint: "#849692",
      accent: "#0d7d6e",
      accentHover: "#096255",
      accentFg: "#ffffff",
      accentSubtle: "#e0f4f0",
      accentBorder: "#a9ded4",
    },
  },
  {
    id: "signal",
    name: "Signal",
    title: "Signal — telemetry white, indigo accent",
    v: {
      bg: "#f6f6fa",
      surface: "#ffffff",
      sunken: "#eeeef5",
      hover: "#f3f3f9",
      border: "#e3e3ee",
      borderStrong: "#c6c6d8",
      text: "#14141f",
      muted: "#5a5a70",
      faint: "#8a8aa0",
      accent: "#5b45d6",
      accentHover: "#4834b4",
      accentFg: "#ffffff",
      accentSubtle: "#eeeaff",
      accentBorder: "#cbc0f7",
    },
  },
];

// Shyam Steel orange theme — matches the buildyn-crm design system
THEMES.unshift({
  id: "shyam",
  name: "Shyam",
  title: "Shyam Steel — orange accent",
  v: {
    bg: "#f8fafc",
    surface: "#ffffff",
    sunken: "#f1f5f9",
    hover: "#f8fafc",
    border: "#e2e8f0",
    borderStrong: "#cbd5e1",
    text: "#0f172a",
    muted: "#64748b",
    faint: "#94a3b8",
    accent: "#ea580c",
    accentHover: "#c2410c",
    accentFg: "#ffffff",
    accentSubtle: "#fff7ed",
    accentBorder: "#fed7aa",
  },
});

export const DEFAULT_THEME = "shyam";

export function themeById(id) {
  return THEMES.find((theme) => theme.id === id) || THEMES[0];
}

/** The theme, as the custom properties every component reads. */
export function themeVars(id) {
  const v = themeById(id).v;
  return {
    "--vv-bg": v.bg,
    "--vv-surface": v.surface,
    "--vv-sunken": v.sunken,
    "--vv-hover": v.hover,
    "--vv-border": v.border,
    "--vv-border-strong": v.borderStrong,
    "--vv-text": v.text,
    "--vv-muted": v.muted,
    "--vv-faint": v.faint,
    "--vv-accent": v.accent,
    "--vv-accent-hover": v.accentHover,
    "--vv-accent-fg": v.accentFg,
    "--vv-accent-subtle": v.accentSubtle,
    "--vv-accent-border": v.accentBorder,
  };
}

export const MONO = "'IBM Plex Mono', ui-monospace, monospace";

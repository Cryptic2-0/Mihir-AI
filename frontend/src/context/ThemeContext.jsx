/**
 * The six palettes, and light or dark.
 *
 * Ported from the CRM console's ThemeContext so the two products offer the same
 * six choices under the same labels. A palette is one hue and its lighter
 * sibling; everything else on screen is the neutral scale in index.css.
 *
 * `primary` is the light-mode value and `accent` the dark-mode one — the same
 * direction shadcn's own presets move in, because a hue picked to sit on white
 * is too dark to read on near-black. `light` is the tint used where a fill has
 * to stay behind text.
 *
 * These are written as inline custom properties on <html>, which beats both the
 * `:root` and the `.dark` rule in index.css. That is on purpose: one writer
 * decides `--primary` from the palette and the mode together, rather than two
 * systems arguing about specificity.
 */
import { createContext, useContext, useEffect, useMemo, useState } from "react";

export const THEMES = [
  {
    name: "orange",
    label: "Shyam Orange",
    primary: "#ea580c",
    primaryDark: "#c2410c",
    primaryLight: "#fed7aa",
    accent: "#f97316",
    accentLight: "#fff7ed",
  },
  {
    name: "blue",
    label: "Royal Blue",
    primary: "#2563eb",
    primaryDark: "#1d4ed8",
    primaryLight: "#bfdbfe",
    accent: "#3b82f6",
    accentLight: "#eff6ff",
  },
  {
    name: "emerald",
    label: "Emerald",
    primary: "#059669",
    primaryDark: "#047857",
    primaryLight: "#a7f3d0",
    accent: "#10b981",
    accentLight: "#ecfdf5",
  },
  {
    name: "violet",
    label: "Royal Violet",
    primary: "#7c3aed",
    primaryDark: "#6d28d9",
    primaryLight: "#ddd6fe",
    accent: "#8b5cf6",
    accentLight: "#f5f3ff",
  },
  {
    name: "rose",
    label: "Rose Pink",
    primary: "#e11d48",
    primaryDark: "#be123c",
    primaryLight: "#fecdd3",
    accent: "#f43f5e",
    accentLight: "#fff1f2",
  },
  {
    name: "slate",
    label: "Slate Dark",
    primary: "#475569",
    primaryDark: "#334155",
    primaryLight: "#cbd5e1",
    accent: "#64748b",
    accentLight: "#f8fafc",
  },
];

export const DEFAULT_THEME = THEMES[0].name;

const STORAGE_KEY = "vv.theme";

export function themeByName(name) {
  return THEMES.find((entry) => entry.name === name) || THEMES[0];
}

/**
 * Text that can be read on `hex`, chosen rather than assumed.
 *
 * Six hues twice over is twelve fills, and white is not legible on all of them —
 * Emerald and Slate need near-black, Royal Violet needs white. WCAG relative
 * luminance decides it, so a palette added later gets the right answer for free.
 */
function readableOn(hex) {
  const channels = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16) / 255);
  const [r, g, b] = channels.map((c) =>
    c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  );
  const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  // Contrast against white is 1.05/(L+0.05); against near-black, (L+0.05)/0.05.
  return 1.05 / (luminance + 0.05) >= (luminance + 0.05) / 0.05 ? "#ffffff" : "#0a0a0a";
}

/** The tokens a palette owns, for a given mode. Everything else is neutral.
 *
 *  Dark mode takes the lighter sibling: a hue picked to sit on white is too dark
 *  to read on near-black, and `text-primary` has to stay legible as well as
 *  `bg-primary`. The ring is the other one of the pair, so a focused control is
 *  distinguishable from a filled one. */
function paletteVars(theme, dark) {
  const hue = dark ? theme.accent : theme.primary;
  return {
    "--primary": hue,
    "--primary-foreground": readableOn(hue),
    "--ring": dark ? theme.primary : theme.accent,
    "--sidebar-primary": hue,
    "--sidebar-primary-foreground": readableOn(hue),
    "--sidebar-ring": dark ? theme.primary : theme.accent,
  };
}

const ThemeContext = createContext(null);

function loadSaved() {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

export function ThemeProvider({ children }) {
  const saved = useMemo(loadSaved, []);
  const [themeName, setThemeName] = useState(() => themeByName(saved.theme).name);
  const [dark, setDark] = useState(() => !!saved.dark);

  const theme = themeByName(themeName);

  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", dark);
    // `colorScheme` is what makes the form controls this app leans on — date
    // pickers, number spinners, the native range track — draw dark too.
    root.style.colorScheme = dark ? "dark" : "light";
    const vars = paletteVars(theme, dark);
    for (const [name, value] of Object.entries(vars)) {
      root.style.setProperty(name, value);
    }
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ theme: theme.name, dark })
    );
  }, [theme, dark]);

  const value = useMemo(
    () => ({
      theme,
      themes: THEMES,
      setTheme: (name) => setThemeName(themeByName(name).name),
      dark,
      setDark,
      toggleDark: () => setDark((on) => !on),
    }),
    [theme, dark]
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  const context = useContext(ThemeContext);
  if (!context) throw new Error("useTheme must be used within ThemeProvider");
  return context;
}

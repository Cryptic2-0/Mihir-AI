import { createContext, useContext, useState, useEffect, type ReactNode } from 'react';

export interface ThemePalette {
  name: string;
  label: string;
  primary: string;
  primaryDark: string;
  primaryLight: string;
  accent: string;
  accentLight: string;
  gradient: string;
  gradientSubtle: string;
}

export const THEMES: ThemePalette[] = [
  {
    name: 'orange',
    label: 'Shyam Orange',
    primary: '#ea580c',
    primaryDark: '#c2410c',
    primaryLight: '#fed7aa',
    accent: '#f97316',
    accentLight: '#fff7ed',
    gradient: 'linear-gradient(135deg, #ea580c 0%, #f97316 100%)',
    gradientSubtle: 'linear-gradient(135deg, #fff7ed 0%, #fef3c7 100%)',
  },
  {
    name: 'blue',
    label: 'Royal Blue',
    primary: '#2563eb',
    primaryDark: '#1d4ed8',
    primaryLight: '#bfdbfe',
    accent: '#3b82f6',
    accentLight: '#eff6ff',
    gradient: 'linear-gradient(135deg, #1e40af 0%, #3b82f6 100%)',
    gradientSubtle: 'linear-gradient(135deg, #eff6ff 0%, #dbeafe 100%)',
  },
  {
    name: 'emerald',
    label: 'Emerald',
    primary: '#059669',
    primaryDark: '#047857',
    primaryLight: '#a7f3d0',
    accent: '#10b981',
    accentLight: '#ecfdf5',
    gradient: 'linear-gradient(135deg, #047857 0%, #10b981 100%)',
    gradientSubtle: 'linear-gradient(135deg, #ecfdf5 0%, #d1fae5 100%)',
  },
  {
    name: 'violet',
    label: 'Royal Violet',
    primary: '#7c3aed',
    primaryDark: '#6d28d9',
    primaryLight: '#ddd6fe',
    accent: '#8b5cf6',
    accentLight: '#f5f3ff',
    gradient: 'linear-gradient(135deg, #6d28d9 0%, #8b5cf6 100%)',
    gradientSubtle: 'linear-gradient(135deg, #f5f3ff 0%, #ede9fe 100%)',
  },
  {
    name: 'rose',
    label: 'Rose Pink',
    primary: '#e11d48',
    primaryDark: '#be123c',
    primaryLight: '#fecdd3',
    accent: '#f43f5e',
    accentLight: '#fff1f2',
    gradient: 'linear-gradient(135deg, #be123c 0%, #f43f5e 100%)',
    gradientSubtle: 'linear-gradient(135deg, #fff1f2 0%, #ffe4e6 100%)',
  },
  {
    name: 'slate',
    label: 'Slate Dark',
    primary: '#475569',
    primaryDark: '#334155',
    primaryLight: '#cbd5e1',
    accent: '#64748b',
    accentLight: '#f8fafc',
    gradient: 'linear-gradient(135deg, #1e293b 0%, #475569 100%)',
    gradientSubtle: 'linear-gradient(135deg, #f8fafc 0%, #f1f5f9 100%)',
  },
];

interface ThemeState {
  theme: ThemePalette;
  setTheme: (name: string) => void;
  showPalette: boolean;
  togglePalette: () => void;
}

const ThemeContext = createContext<ThemeState | undefined>(undefined);

function applyThemeVars(theme: ThemePalette) {
  const root = document.documentElement;
  root.style.setProperty('--color-primary', theme.primary);
  root.style.setProperty('--color-primary-dark', theme.primaryDark);
  root.style.setProperty('--color-primary-light', theme.primaryLight);
  root.style.setProperty('--color-accent', theme.accent);
  root.style.setProperty('--color-accent-light', theme.accentLight);
  root.style.setProperty('--gradient-primary', theme.gradient);
  root.style.setProperty('--gradient-subtle', theme.gradientSubtle);
  // Fraud screens use semantic Tailwind tokens and a few inline CSS variables.
  // Keep those aliases on the same palette so the migrated module follows the
  // console theme without creating a circular --primary/--color-primary mapping.
  root.style.setProperty('--primary', theme.primary);
  root.style.setProperty('--ring', theme.accent);
  root.style.setProperty('--sidebar-primary', theme.primary);
  root.style.setProperty('--sidebar-ring', theme.accent);
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<ThemePalette>(() => {
    const saved = localStorage.getItem('apnaghar-theme');
    const found = THEMES.find((t) => t.name === saved);
    return found || THEMES[0];
  });
  const [showPalette, setShowPalette] = useState(false);

  useEffect(() => {
    applyThemeVars(theme);
  }, [theme]);

  const setTheme = (name: string) => {
    const found = THEMES.find((t) => t.name === name);
    if (found) {
      setThemeState(found);
      localStorage.setItem('apnaghar-theme', name);
    }
  };

  const togglePalette = () => setShowPalette((p) => !p);

  return (
    <ThemeContext.Provider value={{ theme, setTheme, showPalette, togglePalette }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error('useTheme must be used within ThemeProvider');
  return ctx;
}

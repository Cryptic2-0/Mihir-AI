import { createContext, useContext, useMemo, useState, type ReactNode } from 'react';

// Lets a page collapse the sticky top header when ITS OWN content scrolls, to reclaim that
// strip of vertical space (e.g. a dense table). Defaults to always-visible, so every page
// that never touches this context behaves exactly as before — only a page that explicitly
// calls setTopHeaderHidden opts in, and it must reset to false on unmount (see
// useAutoHideTopHeader below) so leaving that page doesn't leave the header hidden elsewhere.
interface ChromeVisibilityContextValue {
  topHeaderHidden: boolean;
  setTopHeaderHidden: (hidden: boolean) => void;
}

const ChromeVisibilityContext = createContext<ChromeVisibilityContextValue | null>(null);

export function ChromeVisibilityProvider({ children }: { children: ReactNode }) {
  const [topHeaderHidden, setTopHeaderHidden] = useState(false);
  // Without this, the Provider re-renders with a brand-new value object on every render (even
  // ones unrelated to topHeaderHidden), which re-renders every consumer — including the layout
  // chrome around a page's own fast-scrolling table — on every one of those renders.
  const value = useMemo(() => ({ topHeaderHidden, setTopHeaderHidden }), [topHeaderHidden]);
  return (
    <ChromeVisibilityContext.Provider value={value}>
      {children}
    </ChromeVisibilityContext.Provider>
  );
}

export function useChromeVisibility(): ChromeVisibilityContextValue {
  const ctx = useContext(ChromeVisibilityContext);
  if (!ctx) throw new Error('useChromeVisibility must be used within ChromeVisibilityProvider');
  return ctx;
}

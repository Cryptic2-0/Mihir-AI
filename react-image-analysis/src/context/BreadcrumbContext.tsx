import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';

// Lets a page publish a readable breadcrumb trail (e.g. "Dealer Onboarding › Samanwita
// Pvt. Ltd.") to the top header — including things the header can't derive from the URL,
// like an aggregate's label or a loaded record's title. "Console" is always prepended by
// the header, so pages provide only the trail after it.
export interface Crumb {
  label: string;
  to?: string; // clickable (parent crumbs); the last/current crumb is usually plain
}

interface BreadcrumbState {
  crumbs: Crumb[];
  setCrumbs: (c: Crumb[]) => void;
}

const BreadcrumbContext = createContext<BreadcrumbState | undefined>(undefined);

export function BreadcrumbProvider({ children }: { children: ReactNode }) {
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const value = useMemo(() => ({ crumbs, setCrumbs }), [crumbs]);
  return <BreadcrumbContext.Provider value={value}>{children}</BreadcrumbContext.Provider>;
}

export function useBreadcrumbs(): BreadcrumbState {
  return useContext(BreadcrumbContext) ?? { crumbs: [], setCrumbs: () => {} };
}

// Publish a page's breadcrumb trail; clears it on unmount so the next page starts clean.
// Pass a `key` (e.g. the record title + id) so it re-publishes when the content changes.
export function usePageBreadcrumbs(crumbs: Crumb[], key: string): void {
  const { setCrumbs } = useBreadcrumbs();
  useEffect(() => {
    setCrumbs(crumbs);
    return () => setCrumbs([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
}

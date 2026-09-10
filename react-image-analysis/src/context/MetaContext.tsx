import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import type { AllMeta } from '@/types';
import { getMeta } from '@/api/console';

interface MetaState { meta: AllMeta | null; error: string | null; reload: () => void; }
const Ctx = createContext<MetaState | undefined>(undefined);

export function MetaProvider({ children }: { children: ReactNode }) {
  const [meta, setMeta] = useState<AllMeta | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = () => {
    getMeta().then(setMeta).catch((e) => setError(e.message));
  };
  useEffect(reload, []);
  return <Ctx.Provider value={{ meta, error, reload }}>{children}</Ctx.Provider>;
}

export function useMeta(): MetaState {
  const c = useContext(Ctx);
  if (!c) throw new Error('useMeta must be used within MetaProvider');
  return c;
}

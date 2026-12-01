import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { createMongoAbility, type MongoAbility } from '@casl/ability';
import { AbilityProvider as CaslAbilityProvider, Can as CaslCan } from '@casl/react';
import client from '@/api/client';
import { useAuth } from '@/context/AuthContext';

// The signed-in employee's abilities, fetched from /authz/me — the SAME grants the backend
// guard enforces, so the UI hides exactly what the API would refuse. The endpoint returns a
// list of "module:action" strings (e.g. "dealer:LIST"); we build the CASL ability from them
// with the same engine (core.authz) the backend uses. Subjects are module keys (aggregate
// names like 'dealer', or coarse keys like 'REFERENCE_DATA'); actions are LIST/VIEW/CREATE/EDIT/DELETE.

export type AppAbility = MongoAbility<[string, string]>;

// Deny-all until /authz/me resolves, so gated UI never flashes before grants load.
const emptyAbility = (): AppAbility => createMongoAbility<AppAbility>([]);

const abilityFromGrants = (grants: string[], isSuperAdmin = false): AppAbility => {
  // A SUPER_ADMIN gets an empty grant list and isSuperAdmin: true from /authz/me, and
  // passes everything, as in the CRM panel's own copy of this context.
  if (isSuperAdmin) return createMongoAbility<AppAbility>([{ action: 'manage', subject: 'all' }]);
  return createMongoAbility<AppAbility>(
    grants
      .map((g) => g.split(':'))
      .filter(([subject, action]) => subject && action)
      .map(([subject, action]) => ({ action, subject })),
  );
};

interface AbilityState { ability: AppAbility; ready: boolean }
const StateCtx = createContext<AbilityState | undefined>(undefined);

export function AbilityProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const [ability, setAbility] = useState<AppAbility>(emptyAbility);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!user) { setAbility(emptyAbility()); setReady(false); return; }
    let alive = true;
    let attempt = 0;
    const MAX_ATTEMPTS = 6;
    setReady(false);

    const fetchGrants = () => {
      client.get<{ error: boolean; result: { grants: string[]; isSuperAdmin?: boolean } }>('/authz/me')
        .then(({ data }) => {
          if (!alive) return;
          setAbility(abilityFromGrants(data?.result?.grants ?? [], data?.result?.isSuperAdmin));
          setReady(true);
        })
        .catch(() => {
          if (!alive) return;
          attempt += 1;
          // A transient failure (e.g. the API restarting) must NOT permanently blank the
          // menu: retry with backoff, keeping deny-all meanwhile so nothing gated leaks.
          // Only after several failed attempts do we settle on deny-all (fail closed).
          if (attempt < MAX_ATTEMPTS) {
            setTimeout(() => { if (alive) fetchGrants(); }, Math.min(1000 * attempt, 5000));
          } else {
            setAbility(emptyAbility());
            setReady(true);
          }
        });
    };
    fetchGrants();
    return () => { alive = false; };
  }, [user]);

  return (
    <StateCtx.Provider value={{ ability, ready }}>
      <CaslAbilityProvider value={ability}>{children}</CaslAbilityProvider>
    </StateCtx.Provider>
  );
}

// <Can I="EDIT" a="dealer">…</Can> — renders children only when the ability allows it.
export const Can = CaslCan as unknown as (props: {
  I: string; a: string; not?: boolean; passThrough?: boolean; children: ReactNode;
}) => React.ReactElement | null;

// Hook for imperative checks: const { can } = useAbility(); can('CREATE', 'dealer').
export function useAbility(): { can: (action: string, subject: string) => boolean; ready: boolean } {
  const s = useContext(StateCtx);
  if (!s) throw new Error('useAbility must be used within AbilityProvider');
  return { can: (action, subject) => s.ability.can(action, subject), ready: s.ready };
}

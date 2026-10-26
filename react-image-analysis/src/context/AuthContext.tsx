import { createContext, useContext, useState, useCallback, type ReactNode } from 'react';
import { casLogin, casLogout, CasAuthError, type CasSession, type CasUser } from '@/api/cas';

// Real auth against CAS (see api/cas.ts). Replaces the earlier mock. The console
// is employee-only: a valid token for a dealer or customer is rejected here even
// though CAS would happily authenticate it.
const REQUIRED_USER_TYPE = 'EMPLOYEE';
const ADMIN_ROLES = new Set(['ADMIN', 'SUPER_ADMIN']);
const STORAGE_KEY = 'console-crm-auth';
// The last username to prefill on the login screen, saved only when "Keep me signed
// in" is ticked. Never the password — storing a raw password in the browser is unsafe.
const REMEMBER_USER_KEY = 'console-crm-remember-user';

interface StoredSession {
  token: string;
  refreshToken?: string;
  expiresAt: number;
  user: CasUser;
}

interface AuthState {
  user: CasUser | null;
  token: string | null;
  // Resolves on success; throws CasAuthError (with mfaRequired) on failure so the
  // login screen can reveal a TOTP field and retry.
  signIn: (identifier: string, password: string, totp?: string, remember?: boolean) => Promise<void>;
  signOut: () => void;
}

const Ctx = createContext<AuthState | undefined>(undefined);

function parseSession(raw: string | null): StoredSession | null {
  if (!raw) return null;
  try {
    const s = JSON.parse(raw) as StoredSession;
    // Drop an expired session on load so a stale token never gates the console.
    if (s.expiresAt && s.expiresAt <= Date.now()) return null;
    if (!s.token || !s.user || s.user.userType !== REQUIRED_USER_TYPE ||
        !ADMIN_ROLES.has(s.user.roleKey ?? '')) return null;
    return s;
  } catch {
    return null;
  }
}

// "Keep me signed in" writes the session to localStorage (survives a browser
// restart); without it the session lives in sessionStorage (cleared when the tab or
// browser closes). Read prefers the persistent copy, then the session-only one.
function load(): StoredSession | null {
  return parseSession(localStorage.getItem(STORAGE_KEY)) ?? parseSession(sessionStorage.getItem(STORAGE_KEY));
}

// The saved username to prefill the login form (empty string when nothing was saved).
export function rememberedUsername(): string {
  try {
    return localStorage.getItem(REMEMBER_USER_KEY) ?? '';
  } catch {
    return '';
  }
}

// Read the current token without React state — the axios interceptor needs it at
// request time, outside the component tree.
export function currentToken(): string | null {
  return load()?.token ?? null;
}

export function currentUser(): CasUser | null {
  return load()?.user ?? null;
}

// Remove everything tied to the signed-in user from local storage. Deliberately
// KEEPS 'apnaghar-theme' (a UI preference) and the CAS device id (identifies the
// browser, not the user) — clearing those would be surprising, not a security win.
function clearStoredSession(): void {
  localStorage.removeItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
  // Keep REMEMBER_USER_KEY: signing out shouldn't forget who was here — the username
  // still prefills next time. It's cleared only by unticking "Keep me signed in".
}

// The login screen's real URL. These are full navigations, not router pushes, so
// they bypass the router's basename and have to carry Vite's base themselves:
// deployed the app lives at /image-analysis/, and a bare '/login' would leave it
// for whatever answers /login at the console's domain root. '/login' in dev,
// where base is '/'.
const LOGIN_URL = `${import.meta.env.BASE_URL.replace(/\/+$/, '')}/login`;

// Clear the session and bounce to the login screen. Exported so the axios 401
// handler can trigger it from outside React.
export function forceSignOut(): void {
  clearStoredSession();
  // Full navigation rather than a router push: this runs from the axios layer,
  // and a hard reset is the safest way to drop all in-memory authed state.
  if (!window.location.pathname.startsWith(LOGIN_URL)) {
    window.location.assign(LOGIN_URL);
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<StoredSession | null>(() => load());

  const signIn = useCallback(async (identifier: string, password: string, totp?: string, remember = true) => {
    const result: CasSession = await casLogin(identifier, password, totp);
    if (result.user.userType !== REQUIRED_USER_TYPE) {
      // Authenticated, but not an employee — this console is not for them.
      throw new CasAuthError('This console is for employees only. Use the app your account is registered for.');
    }
    if (!ADMIN_ROLES.has(result.user.roleKey ?? '')) {
      throw new CasAuthError('This console requires a CAS administrator or super administrator account.');
    }
    const stored: StoredSession = {
      token: result.token,
      refreshToken: result.refreshToken,
      expiresAt: result.expiresAt,
      user: result.user,
    };
    // Keep me signed in → persist across restarts (localStorage); otherwise keep it to
    // the browser session (sessionStorage). Write one, clear the other so there's never
    // a stale duplicate. Save the username (never the password) for next time's prefill.
    const primary = remember ? localStorage : sessionStorage;
    const secondary = remember ? sessionStorage : localStorage;
    primary.setItem(STORAGE_KEY, JSON.stringify(stored));
    secondary.removeItem(STORAGE_KEY);
    if (remember) localStorage.setItem(REMEMBER_USER_KEY, identifier);
    else localStorage.removeItem(REMEMBER_USER_KEY);
    setSession(stored);
  }, []);

  const signOut = useCallback(() => {
    // Tell CAS first (best-effort, keepalive) so it can invalidate the token later;
    // then clear locally regardless of the result.
    const token = session?.token;
    if (token) void casLogout(token);
    clearStoredSession();
    setSession(null);
    // Hard navigation (not a router push) so ALL in-memory authed state is dropped:
    // React contexts (meta/options), cached workspace lists, and the axios client's
    // request queue. A soft sign-out would carry that into the next login.
    window.location.assign(LOGIN_URL);
  }, [session]);

  return (
    <Ctx.Provider value={{ user: session?.user ?? null, token: session?.token ?? null, signIn, signOut }}>
      {children}
    </Ctx.Provider>
  );
}

export function useAuth(): AuthState {
  const c = useContext(Ctx);
  if (!c) throw new Error('useAuth must be used within AuthProvider');
  return c;
}

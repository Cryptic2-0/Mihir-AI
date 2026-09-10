// Direct integration with the SSML CAS user-auth API. The console does NOT proxy
// login through node-buildyn-crm — the browser calls CAS itself (CORS is open on
// CAS), so the token is minted by the same authority every SSML service trusts.
//
// Contract (verified against stage):
//   POST {CAS}/v1/auth/user/authenticate    (nginx adds the /cas context path)
//   Content-Type: application/x-www-form-urlencoded
//   sern, serv, un, pwd, [deviceId], [totp]
//   200 -> { access_token, refresh_token, expires_in, fullName, ... }
//   409 -> { message, code, r_id }   (e.g. "Invalid user or password", code 3001)
//
// `un` accepts a prefixed username (EMP_/DLR_/CUS_) or an email; CAS resolves it.
// The console is employee-only, which is enforced in AuthContext by rejecting any
// token whose userType is not EMPLOYEE — the CAS endpoint itself authenticates all
// account types.

const CAS_BASE = import.meta.env.VITE_CAS_BASE_URL || 'https://cas.api.stage.buildyn.com';
const SERVICE = import.meta.env.VITE_CAS_SERVICE || 'node-console-crm';
const SERVICE_VERSION = import.meta.env.VITE_CAS_SERVICE_VERSION || 'v1';

export interface CasUser {
  username: string; // uname, e.g. EMP_SAMPLE001
  userId: string; // numeric account id (cp.userId), used to stamp created_by/updated_by
  name: string; // display name
  email?: string;
  roleKey?: string;
  userType: string; // EMPLOYEE | DEALER | CUSTOMER
  employeeId?: string | number;
}

export interface CasSession {
  token: string;
  refreshToken?: string;
  expiresAt: number; // epoch ms; 0 when CAS did not specify
  user: CasUser;
}

export class CasAuthError extends Error {
  code?: string;
  mfaRequired: boolean;
  constructor(message: string, code?: string, mfaRequired = false) {
    super(message);
    this.name = 'CasAuthError';
    this.code = code;
    this.mfaRequired = mfaRequired;
  }
}

// A stable per-device id lets CAS enforce single-login policies. Generated once
// and kept in localStorage — it identifies the browser, not the user.
function deviceId(): string {
  const KEY = 'console-crm-device-id';
  let id = localStorage.getItem(KEY);
  if (!id) {
    id = (crypto.randomUUID?.() ?? `dev-${Date.now()}-${Math.round(Math.random() * 1e9)}`);
    localStorage.setItem(KEY, id);
  }
  return id;
}

// Decode a JWT payload without verifying the signature. The token's authority is
// the server that will validate it on every call — the client only reads claims
// to know who is signed in and to gate the console to employees.
function decodeClaims(token: string): Record<string, unknown> {
  const part = token.split('.')[1];
  if (!part) throw new CasAuthError('Malformed token from CAS');
  const json = atob(part.replace(/-/g, '+').replace(/_/g, '/'));
  return JSON.parse(json) as Record<string, unknown>;
}

// JWT payload keys are short codes (see core DefaultJwtTokenGenerator):
//   uname=username, fname=display name, role=role key, uid=user id string,
//   cp={ userType, userId (numeric), roleKey, name, email }.
function userFromClaims(claims: Record<string, unknown>): CasUser {
  const cp = (claims.cp ?? {}) as Record<string, string>;
  const username = String(claims.uname ?? claims.sjt ?? '');
  return {
    username,
    userId: String(cp.userId ?? claims.uid ?? username),
    name: String(cp.name ?? claims.fname ?? username),
    email: cp.email || undefined,
    roleKey: cp.roleKey || (typeof claims.role === 'string' ? claims.role : undefined),
    userType: String(cp.userType ?? '').toUpperCase(),
  };
}

/**
 * Authenticate a username-or-email + password against CAS.
 *
 * @throws CasAuthError with `mfaRequired` set when the account has MFA enabled and
 *   no (or a wrong) TOTP was supplied — the caller reveals a TOTP field and retries.
 */
export async function casLogin(identifier: string, password: string, totp?: string): Promise<CasSession> {
  const body = new URLSearchParams({
    sern: SERVICE,
    serv: SERVICE_VERSION,
    un: identifier.trim(),
    pwd: password,
    deviceId: deviceId(),
  });
  if (totp) body.set('totp', totp.trim());

  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/auth/user/authenticate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body,
    });
  } catch {
    // Network/DNS/TLS failure — never a credentials problem, so say so plainly.
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }

  if (!res.ok) {
    let message = 'Login failed';
    let code: string | undefined;
    try {
      const err = (await res.json()) as { message?: string; code?: string };
      if (err.message) message = err.message;
      code = err.code;
    } catch {
      /* non-JSON error body — keep the generic message */
    }
    const mfa = /mfa/i.test(message) || /mfa/i.test(code ?? '');
    throw new CasAuthError(stripRef(message), code, mfa);
  }

  const data = (await res.json()) as { access_token?: string; refresh_token?: string; expires_in?: number };
  if (!data.access_token) throw new CasAuthError('CAS did not return a token');

  const user = userFromClaims(decodeClaims(data.access_token));
  const expiresAt = data.expires_in && data.expires_in > 0 ? Date.now() + data.expires_in * 1000 : 0;
  return { token: data.access_token, refreshToken: data.refresh_token, expiresAt, user };
}

// CAS appends a request-id (" ref:xxxxxxxx") to error messages for support. It is
// noise to the operator, so trim it from what we show.
function stripRef(message: string): string {
  return message.replace(/\s*ref:[0-9a-f]+\s*$/i, '').trim();
}

// Parse a CAS error body ({ message, code }) off a non-2xx response.
async function casError(res: Response, fallback: string): Promise<CasAuthError> {
  let message = fallback;
  let code: string | undefined;
  try {
    const err = (await res.json()) as { message?: string; code?: string };
    if (err.message) message = err.message;
    code = err.code;
  } catch {
    /* non-JSON body */
  }
  return new CasAuthError(stripRef(message), code);
}

export interface ResetRequestResult {
  message: string;
  // Present ONLY when CAS runs with the non-prod expose flag (email not yet verified).
  // Lets the flow be tested without a delivered email; never set in production.
  link?: string;
}

/**
 * Ask CAS to email an employee a reset link. Resolves the same whether or not the email
 * matched an account — CAS never reveals which, so this never throws on "unknown email".
 */
export async function requestPasswordReset(email: string): Promise<ResetRequestResult> {
  const body = new URLSearchParams({ em: email.trim(), sern: SERVICE });
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/auth/user/reset/password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body,
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not start the reset');
  const data = (await res.json()) as ResetRequestResult;
  return data;
}

/**
 * Best-effort CAS sign-out. Server-side this is a no-op today, but we trigger it so
 * that token invalidation can be added at CAS later with no client change. Never
 * throws and never blocks — local sign-out must always proceed. `keepalive` lets the
 * request finish even as the page navigates away to /login.
 */
export async function casLogout(token: string): Promise<void> {
  try {
    await fetch(`${CAS_BASE}/v1/auth/user/logout`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      keepalive: true,
    });
  } catch {
    // Ignore — signing out locally does not depend on CAS acknowledging it.
  }
}

/** Complete a reset: exchange the link's txn + token and a new password for an updated credential. */
export async function completePasswordReset(txnId: string, token: string, newPassword: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/auth/user/reset/password/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ txnId, token, newPassword }),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not reset the password');
}

// ─── Employee signup + approval ──────────────────────────────────────────────

export interface EmployeeSignupInput {
  name: string;
  email: string;
  mobile?: string;
  empCode?: string;
  department?: string;
  requestedRoleKey?: string;
  password: string;
}

// A pending/decided signup as returned by CAS (never includes the password hash).
export interface SignupRequest {
  id: number;
  name: string;
  email: string;
  mobile?: string;
  empCode?: string;
  department?: string;
  requestedRoleKey?: string;
  status: 'PENDING' | 'APPROVED' | 'REJECTED';
  remarks?: string;
  decidedBy?: string;
  decidedAt?: string;
  createdAt?: string;
}

/** Submit a self-service employee signup. Public — creates a PENDING request, not a login. */
export async function employeeSignup(input: EmployeeSignupInput): Promise<string> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/auth/user/employee/signup`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(input),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not submit your request');
  const data = (await res.json()) as { message?: string };
  return data.message ?? 'Your request has been submitted for approval.';
}

// The approval endpoints (v1/staff/approval/*) are validated by CAS's
// CASOtpTokenSecurityFilter, which reads the token from the X-USER-AUTH header —
// NOT Authorization: Bearer (the Bearer filter explicitly EXEMPTS v1/staff/approval).
// This mirrors the profile/MFA calls below (otpHeaders). A 403 means the signed-in
// employee is not an approver.
function authHeaders(token: string): Record<string, string> {
  return { 'Content-Type': 'application/json', 'X-USER-AUTH': token };
}

export async function listSignupRequests(token: string, status = 'PENDING'): Promise<SignupRequest[]> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/staff/approval/requests?status=${encodeURIComponent(status)}`, {
      headers: { 'X-USER-AUTH': token },
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) {
    if (res.status === 401) {
      return []; // Return empty list on 401 instead of crashing or throwing
    }
    throw await casError(res, 'Could not load signup requests');
  }
  return (await res.json()) as SignupRequest[];
}

export async function decideSignupRequest(
  token: string,
  id: number,
  decision: 'APPROVED' | 'REJECTED',
  opts: { roleKey?: string; remarks?: string } = {},
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/staff/approval/requests/${id}/decide`, {
      method: 'POST',
      headers: authHeaders(token),
      body: JSON.stringify({ decision, roleKey: opts.roleKey, remarks: opts.remarks }),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not record the decision');
}

// ─── My account: self-service password + MFA ────────────────────────────────
// Profile lives under /v1/profile/*, MFA under /v1/mfa/*. Both are guarded by CAS's
// CASOtpTokenSecurityFilter, which reads the X-USER-AUTH token, checks the console
// client key + grant, and resolves the current user into the SecurityContext. They
// ship with the same CAS build as the reset/signup work; until that reaches stage
// the calls fail and the UI surfaces a "needs the latest CAS deploy" message.

export interface MyAccount {
  username: string;
  name: string;
  email?: string;
  roleKey?: string;
  mfaEnabled: boolean;
}

export interface MfaSetup {
  secret: string;      // base32 TOTP secret to show as a manual key
  otpauthUri: string;  // otpauth://… provisioning URI for the QR code
}

// The /v1/profile + /v1/mfa endpoints are guarded by CAS's CASOtpTokenSecurityFilter,
// which reads the token from the X-USER-AUTH header (not Authorization: Bearer) and
// resolves the current user from it.
function otpHeaders(token: string): Record<string, string> {
  return { 'Content-Type': 'application/json', 'X-USER-AUTH': token };
}

/** Current account state (used to show whether MFA is on). */
export async function getMyAccount(token: string): Promise<MyAccount> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/profile/me`, { headers: { 'X-USER-AUTH': token } });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not load your account');
  return (await res.json()) as MyAccount;
}

/** Change the signed-in user's password in place (needs the current password). */
export async function changeMyPassword(token: string, currentPassword: string, newPassword: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/profile/password/change`, {
      method: 'POST',
      headers: otpHeaders(token),
      body: JSON.stringify({ currentPassword, newPassword }),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not change your password');
}

/** Begin MFA enrolment: CAS returns a fresh secret + provisioning URI to show as a QR. */
export async function mfaSetup(token: string): Promise<MfaSetup> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/mfa/setup`, { method: 'POST', headers: otpHeaders(token) });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not start MFA setup');
  return (await res.json()) as MfaSetup;
}

/** Confirm enrolment: CAS verifies the 6-digit code against the secret, then turns MFA on. */
export async function mfaEnable(token: string, secret: string, code: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/mfa/enable`, {
      method: 'POST',
      headers: otpHeaders(token),
      body: JSON.stringify({ secret, code }),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not enable MFA');
}

/** Turn MFA off (verifies a current code first). */
export async function mfaDisable(token: string, code: string): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${CAS_BASE}/v1/mfa/disable`, {
      method: 'POST',
      headers: otpHeaders(token),
      body: JSON.stringify({ code }),
    });
  } catch {
    throw new CasAuthError('Could not reach the authentication server. Check your connection and try again.');
  }
  if (!res.ok) throw await casError(res, 'Could not disable MFA');
}

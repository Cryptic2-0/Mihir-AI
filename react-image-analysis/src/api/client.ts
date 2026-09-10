import axios from 'axios';
import { currentToken, forceSignOut } from '@/context/AuthContext';

// Relative by default, which is what we want when CloudFront fronts both the S3
// bucket and the API (a /console-api/* behaviour pointing at the ALB origin) —
// same-origin, so no CORS. Set VITE_API_BASE_URL at build time to call the API
// on its own domain instead; the backend's CORS_ALLOWED_ORIGINS must then list
// this panel's origin.
const baseURL = import.meta.env.VITE_API_BASE_URL || '/console-api';

const client = axios.create({ baseURL });

// Carry the CAS session on every request via the Authorization header ONLY. The
// token already carries the acting employee's identity AND role in its `cp` claim
// (cp.userId / cp.name / cp.roleKey / cp.organizationId), so the backend derives
// created_by / updated_by and the role straight from it (see node-buildyn-crm/src/auth.ts).
// We deliberately send no X-User-Role / X-Org-Id / X-Console-User(-Id): a client-set role
// header is spoofable, and non-standard headers trip the CORS preflight.
client.interceptors.request.use((config) => {
  const token = currentToken();
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`);
  }
  return config;
});

// Response interceptor. A 401 (bad/expired session) is NOT auto-signed-out here — the
// panel prefers to let the call site decide. A 403 (authorized session, but the action
// isn't permitted) must likewise never sign the user out: a denial is not an expired
// session. The UI hides what the user can't do via AbilityContext, so a 403 reaching here
// is the belt-and-braces case — surfaced as a rejection for the caller, plus a window
// event any global toast can listen for, but the session is left intact.
client.interceptors.response.use(
  (res) => res,
  (error) => {
    if (error?.response?.status === 403 && typeof window !== 'undefined') {
      const msg = error.response?.data?.msg || 'You are not authorized for this action.';
      window.dispatchEvent(new CustomEvent('authz-forbidden', { detail: msg }));
    }
    // Services answer failures with { error, result, msg, code }. Axios ignores that and
    // leaves `message` as "Request failed with status code 409", so a call site rendering
    // `e.message` shows the status instead of "This request has already been processed."
    // Promote the server's own wording — it is the only text worth showing a user.
    const serverMsg = error?.response?.data?.msg;
    if (serverMsg && typeof serverMsg === 'string') error.message = serverMsg;
    return Promise.reject(error);
  },
);

export default client;

import { useEffect, useState, type FormEvent } from 'react';
import { useAuth } from '@/context/AuthContext';
import { useTheme } from '@/context/ThemeContext';
import { titleCase } from '@/lib/fields';
import PasswordInput from '@/shared/ui/PasswordInput';
import SourceTag from '@/shared/ui/SourceTag';
import {
  requestPasswordReset,
  changeMyPassword,
  getMyAccount,
  mfaSetup,
  mfaEnable,
  mfaDisable,
  type MfaSetup,
} from '@/api/cas';
import {
  HiOutlineUserCircle,
  HiOutlineLockClosed,
  HiOutlineShieldCheck,
  HiOutlineEnvelope,
  HiOutlineCheckCircle,
  HiOutlineCog6Tooth,
} from 'react-icons/hi2';

const MIN_LEN = 8;

// Self-service account settings for the signed-in employee: password + MFA, with
// room for more preferences later. Password reset-by-email works today; the
// in-place change and MFA enrolment call /v1/account/* (live after the next CAS deploy).
export default function Account() {
  const { user, token } = useAuth();
  const { theme } = useTheme();

  if (!user || !token) return <p className="text-gray-500">Loading…</p>;

  return (
    <div className="max-w-2xl space-y-6">
      <div className="flex items-center gap-2">
        <HiOutlineCog6Tooth className="w-6 h-6" style={{ color: theme.primary }} />
        <h1 className="text-2xl font-bold text-slate-900">Account settings</h1>
        <SourceTag api="cas-api" className="ml-1" />
      </div>

      {/* Profile summary */}
      <section className="bg-white rounded-2xl shadow-sm border border-slate-200/70 p-5">
        <div className="flex items-center gap-3">
          <div
            className="w-12 h-12 rounded-full flex items-center justify-center text-white text-lg font-bold shrink-0"
            style={{ background: theme.primary }}
          >
            {(user.name || user.username).trim().charAt(0).toUpperCase()}
          </div>
          <div className="min-w-0">
            <p className="font-semibold text-slate-900">{user.name || user.username}</p>
            <p className="text-xs text-slate-500 font-mono truncate">
              {user.username}
              {user.roleKey ? ` • ${titleCase(user.roleKey)}` : ''}
            </p>
            {user.email && <p className="text-xs text-slate-400 truncate">{user.email}</p>}
          </div>
        </div>
      </section>

      <PasswordSection email={user.email} token={token} />
      <MfaSection token={token} />

      {/* Future settings */}
      <section className="bg-white rounded-2xl shadow-sm border border-slate-200/70 p-5">
        <div className="flex items-center gap-2 text-slate-500">
          <HiOutlineCog6Tooth className="w-5 h-5" />
          <h2 className="font-semibold text-slate-700">More preferences</h2>
        </div>
        <p className="text-sm text-slate-400 mt-1">
          Notification preferences, sessions/devices, and other settings will appear here.
        </p>
      </section>
    </div>
  );
}

function Banner({ kind, children }: { kind: 'ok' | 'err'; children: React.ReactNode }) {
  const cls =
    kind === 'ok'
      ? 'text-emerald-700 bg-emerald-50 border-emerald-100'
      : 'text-red-600 bg-red-50 border-red-100';
  return <p className={`text-xs rounded-lg px-3 py-2 border ${cls}`}>{children}</p>;
}

function PasswordSection({ email, token }: { email?: string; token: string }) {
  const { theme } = useTheme();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkMsg, setLinkMsg] = useState<string | null>(null);

  const change = async (e: FormEvent) => {
    e.preventDefault();
    setMsg(null);
    if (next.length < MIN_LEN) return setMsg({ kind: 'err', text: `New password must be at least ${MIN_LEN} characters.` });
    if (next !== confirm) return setMsg({ kind: 'err', text: 'The two new passwords do not match.' });
    setBusy(true);
    try {
      await changeMyPassword(token, current, next);
      setMsg({ kind: 'ok', text: 'Password updated.' });
      setCurrent(''); setNext(''); setConfirm('');
    } catch (err) {
      setMsg({ kind: 'err', text: err instanceof Error ? err.message : 'Could not change your password' });
    } finally {
      setBusy(false);
    }
  };

  const sendLink = async () => {
    if (!email) return;
    setLinkMsg(null);
    setLinkBusy(true);
    try {
      const res = await requestPasswordReset(email);
      setLinkMsg(res.message || 'Reset link sent to your registered email.');
    } catch (err) {
      setLinkMsg(err instanceof Error ? err.message : 'Could not send the reset link');
    } finally {
      setLinkBusy(false);
    }
  };

  return (
    <section className="bg-white rounded-2xl shadow-sm border border-slate-200/70 p-5 space-y-4">
      <div className="flex items-center gap-2 text-slate-900">
        <HiOutlineLockClosed className="w-5 h-5" style={{ color: theme.primary }} />
        <h2 className="font-semibold">Password</h2>
      </div>

      <form onSubmit={change} className="space-y-3">
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1">Current password</label>
          <PasswordInput autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">New password</label>
            <PasswordInput autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} placeholder={`Min ${MIN_LEN} chars`} required />
          </div>
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">Confirm new</label>
            <PasswordInput autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required />
          </div>
        </div>
        {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
        <button
          type="submit"
          disabled={busy}
          className="px-4 py-2 rounded-lg text-sm font-medium text-white disabled:opacity-50"
          style={{ background: theme.primary }}
        >
          {busy ? 'Updating…' : 'Update password'}
        </button>
      </form>

      <div className="border-t border-slate-100 pt-3">
        <p className="text-xs text-slate-500 mb-2">Forgot your current password? Get a reset link by email instead.</p>
        <button
          type="button"
          onClick={sendLink}
          disabled={linkBusy || !email}
          className="inline-flex items-center gap-1.5 text-sm font-medium disabled:opacity-50"
          style={{ color: theme.primary }}
        >
          <HiOutlineEnvelope className="w-4 h-4" />
          {linkBusy ? 'Sending…' : `Email me a reset link${email ? ` (${email})` : ''}`}
        </button>
        {linkMsg && <p className="text-xs text-emerald-700 mt-2">{linkMsg}</p>}
      </div>
    </section>
  );
}

function MfaSection({ token }: { token: string }) {
  const { theme } = useTheme();
  const [enabled, setEnabled] = useState<boolean | null>(null);
  // The profile/MFA endpoints ship with a CAS update; until stage has it, the status
  // probe fails. Treat that as "not available yet" rather than surfacing a raw error.
  const [unavailable, setUnavailable] = useState(false);
  const [setup, setSetup] = useState<MfaSetup | null>(null);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  useEffect(() => {
    getMyAccount(token)
      .then((a) => setEnabled(a.mfaEnabled))
      .catch(() => setUnavailable(true));
  }, [token]);

  const begin = async () => {
    setMsg(null);
    setBusy(true);
    try {
      setSetup(await mfaSetup(token));
    } catch (err) {
      setMsg({ kind: 'err', text: err instanceof Error ? err.message : 'Could not start MFA setup' });
    } finally {
      setBusy(false);
    }
  };

  const confirm = async (e: FormEvent) => {
    e.preventDefault();
    if (!setup) return;
    setMsg(null);
    setBusy(true);
    try {
      await mfaEnable(token, setup.secret, code.trim());
      setEnabled(true);
      setSetup(null);
      setCode('');
      setMsg({ kind: 'ok', text: 'Two-factor authentication is now on.' });
    } catch (err) {
      setMsg({ kind: 'err', text: err instanceof Error ? err.message : 'Could not enable MFA' });
    } finally {
      setBusy(false);
    }
  };

  const turnOff = async () => {
    const c = window.prompt('Enter a current 6-digit code from your authenticator to turn MFA off:');
    if (!c) return;
    setMsg(null);
    setBusy(true);
    try {
      await mfaDisable(token, c.trim());
      setEnabled(false);
      setMsg({ kind: 'ok', text: 'Two-factor authentication is off.' });
    } catch (err) {
      setMsg({ kind: 'err', text: err instanceof Error ? err.message : 'Could not disable MFA' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="bg-white rounded-2xl shadow-sm border border-slate-200/70 p-5 space-y-4">
      <div className="flex items-center gap-2 text-slate-900">
        <HiOutlineShieldCheck className="w-5 h-5" style={{ color: theme.primary }} />
        <h2 className="font-semibold">Two-factor authentication (MFA)</h2>
        {enabled !== null && (
          <span
            className={`ml-auto text-[11px] font-semibold px-2 py-0.5 rounded-full border ${
              enabled ? 'text-emerald-700 bg-emerald-50 border-emerald-200' : 'text-slate-500 bg-slate-50 border-slate-200'
            }`}
          >
            {enabled ? 'On' : 'Off'}
          </span>
        )}
      </div>

      {unavailable ? (
        <>
          <p className="text-sm text-slate-600">
            Add a second step at sign-in using an authenticator app. Recommended for Head-Office and admin accounts.
          </p>
          <p className="text-xs rounded-lg px-3 py-2 border text-amber-700 bg-amber-50 border-amber-100">
            Two-factor setup will be available after the next platform update.
          </p>
          <button
            type="button"
            disabled
            className="px-4 py-2 rounded-lg text-sm font-medium text-white opacity-50 cursor-not-allowed"
            style={{ background: theme.primary }}
          >
            <HiOutlineUserCircle className="inline w-4 h-4 mr-1" />
            Set up MFA
          </button>
        </>
      ) : enabled ? (
        <>
          <p className="text-sm text-slate-600">
            An authenticator app code is required at every sign-in. Keep your recovery method safe.
          </p>
          <button
            type="button"
            onClick={turnOff}
            disabled={busy}
            className="text-sm font-medium text-red-600 hover:text-red-700 disabled:opacity-50"
          >
            Turn off MFA
          </button>
        </>
      ) : setup ? (
        <form onSubmit={confirm} className="space-y-3">
          <p className="text-sm text-slate-600">
            Add this secret to your authenticator app (Google Authenticator, Authy…), then enter the 6-digit code it shows.
          </p>
          <div className="rounded-lg bg-slate-50 border border-slate-200 p-3">
            <p className="text-[11px] uppercase tracking-wide text-slate-400 mb-1">Manual key</p>
            <p className="font-mono text-sm break-all text-slate-800 select-all">{setup.secret}</p>
            <a href={setup.otpauthUri} className="text-[11px] text-slate-400 underline break-all">otpauth link</a>
          </div>
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">6-digit code</label>
            <input
              inputMode="numeric"
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
              className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm tracking-widest"
              required
            />
          </div>
          {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
          <div className="flex items-center gap-2">
            <button type="submit" disabled={busy} className="px-4 py-2 rounded-lg text-sm font-medium text-white disabled:opacity-50" style={{ background: theme.primary }}>
              <HiOutlineCheckCircle className="inline w-4 h-4 mr-1" />
              {busy ? 'Verifying…' : 'Verify & enable'}
            </button>
            <button type="button" onClick={() => { setSetup(null); setMsg(null); }} className="px-3 py-2 text-sm text-slate-500 hover:text-slate-700">
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="text-sm text-slate-600">
            Add a second step at sign-in using an authenticator app. Recommended for Head-Office and admin accounts.
          </p>
          {msg && <Banner kind={msg.kind}>{msg.text}</Banner>}
          <button
            type="button"
            onClick={begin}
            disabled={busy || enabled === null}
            className="px-4 py-2 rounded-lg text-sm font-medium text-white disabled:opacity-50"
            style={{ background: theme.primary }}
          >
            <HiOutlineUserCircle className="inline w-4 h-4 mr-1" />
            {busy ? 'Starting…' : 'Set up MFA'}
          </button>
        </>
      )}
    </section>
  );
}

import { useState, type FormEvent } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import { useTheme } from '@/context/ThemeContext';
import { useAuth, rememberedUsername } from '@/context/AuthContext';
import { CasAuthError, requestPasswordReset } from '@/api/cas';
import SourceTag from '@/shared/ui/SourceTag';
import PasswordInput from '@/shared/ui/PasswordInput';
import { HiOutlineShieldCheck, HiOutlineUserCircle, HiArrowRight, HiOutlineLockClosed, HiOutlineEnvelope, HiArrowLeft } from 'react-icons/hi2';

// The buildyn microsite (estimate + chatbot) — the customer-facing entry. Both
// apps share this branded screen, so each links to the other. VITE_MICROSITE_URL
// is injected per environment by the deploy config (frontendDeployConfig):
//   stage → https://microsite.stage.buildyn.com, prod → the prod microsite domain.
// Fallback is the local dev server when it's unset (local dev).
const MICROSITE_URL = import.meta.env.VITE_MICROSITE_URL || 'http://localhost:5173';

export default function Login() {
  const { theme } = useTheme();
  const { signIn } = useAuth();
  const navigate = useNavigate();

  const [mode, setMode] = useState<'signin' | 'forgot'>('signin');
  const [identifier, setIdentifier] = useState(() => rememberedUsername());
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(true);
  const [totp, setTotp] = useState('');
  const [mfaRequired, setMfaRequired] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Forgot-password sub-flow state.
  const [resetEmail, setResetEmail] = useState('');
  const [resetSent, setResetSent] = useState(false);
  const [resetMessage, setResetMessage] = useState('');
  const [resetError, setResetError] = useState<string | null>(null);
  const [resetBusy, setResetBusy] = useState(false);
  const [devLink, setDevLink] = useState<string | null>(null); // only set when CAS exposes it (non-prod)

  const openForgot = () => {
    // Prefill from whatever they typed as the identifier, if it looks like an email.
    setResetEmail(identifier.includes('@') ? identifier : '');
    setResetSent(false);
    setResetError(null);
    setDevLink(null);
    setMode('forgot');
  };

  const sendReset = async (e: FormEvent) => {
    e.preventDefault();
    setResetError(null);
    setResetBusy(true);
    try {
      const res = await requestPasswordReset(resetEmail);
      setResetSent(true);
      setResetMessage(res.message || 'Reset password link sent to your registered email.');
      setDevLink(res.link ?? null);
    } catch (err) {
      setResetError(err instanceof Error ? err.message : 'Could not send the reset link');
    } finally {
      setResetBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await signIn(identifier, password, mfaRequired ? totp : undefined, remember);
      navigate('/');
    } catch (err) {
      if (err instanceof CasAuthError && err.mfaRequired) {
        // Reveal the TOTP field and let them complete the same submit.
        setMfaRequired(true);
        setError(totp ? 'That code was not accepted. Try the current code.' : 'Enter the 6-digit code from your authenticator app.');
      } else {
        setError(err instanceof Error ? err.message : 'Login failed');
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-gray-100 p-6">
      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div className="inline-flex items-center gap-2">
            <div className="text-white font-bold text-xl px-3 py-2 rounded-xl" style={{ background: theme.gradient }}>B</div>
            <span className="text-2xl font-bold text-gray-900">Buildyn</span>
          </div>
          <p className="text-sm text-gray-500 mt-2">by Shyam Steel — operations console</p>
        </div>

        {mode === 'forgot' ? (
          <div className="bg-white rounded-2xl shadow p-6 space-y-4">
            <div className="flex items-center gap-2 text-gray-900">
              <HiOutlineEnvelope className="w-5 h-5" style={{ color: theme.primary }} />
              <h1 className="font-semibold">Reset your password</h1>
            </div>

            {resetSent ? (
              <>
                <p className="text-sm text-gray-600">{resetMessage} It expires in 30 minutes.</p>
                {devLink && (
                  <p className="text-xs text-amber-700 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2 break-all">
                    Dev mode — email delivery not confirmed. Reset link:{' '}
                    <a href={devLink} className="underline font-medium">{devLink}</a>
                  </p>
                )}
                <div className="flex items-center justify-between text-sm">
                  <button type="button" onClick={() => setMode('signin')} className="flex items-center gap-1 text-gray-500 hover:text-gray-800">
                    <HiArrowLeft className="w-4 h-4" /> Back to sign in
                  </button>
                  <button type="button" onClick={sendReset} disabled={resetBusy} className="font-medium disabled:opacity-50" style={{ color: theme.primary }}>
                    {resetBusy ? 'Resending…' : 'Resend link'}
                  </button>
                </div>
              </>
            ) : (
              <form onSubmit={sendReset} className="space-y-4">
                <p className="text-sm text-gray-600">Enter your work email and we'll send a link to set a new password.</p>
                <div>
                  <label htmlFor="resetEmail" className="block text-xs font-medium text-gray-500 mb-1">Work email</label>
                  <input
                    id="resetEmail"
                    type="email"
                    autoFocus
                    autoComplete="email"
                    value={resetEmail}
                    onChange={(e) => setResetEmail(e.target.value)}
                    placeholder="you@company.com"
                    className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm"
                    required
                  />
                </div>
                {resetError && (
                  <p className="text-xs text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">{resetError}</p>
                )}
                <button
                  type="submit"
                  disabled={resetBusy}
                  className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg text-sm font-medium text-white disabled:opacity-50"
                  style={{ background: theme.primary }}
                >
                  <HiOutlineEnvelope className="w-4 h-4" />
                  {resetBusy ? 'Sending…' : 'Send reset link'}
                </button>
                <button type="button" onClick={() => setMode('signin')} className="w-full flex items-center justify-center gap-1 text-sm text-gray-500 hover:text-gray-800">
                  <HiArrowLeft className="w-4 h-4" /> Back to sign in
                </button>
              </form>
            )}
          </div>
        ) : (
        <form onSubmit={submit} className="bg-white rounded-2xl shadow p-6 space-y-4">
          <div className="flex items-center gap-2 text-gray-900">
            <HiOutlineShieldCheck className="w-5 h-5" style={{ color: theme.primary }} />
            <h1 className="font-semibold">Employee sign in</h1>
            <SourceTag api="cas-api" className="ml-auto" />
          </div>

          <div>
            <label htmlFor="identifier" className="block text-xs font-medium text-gray-500 mb-1">Username or email</label>
            <input
              id="identifier"
              autoFocus
              autoComplete="username"
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder="EMP_… or you@company.com"
              className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm"
              required
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-xs font-medium text-gray-500 mb-1">Password</label>
            <PasswordInput
              id="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>

          {mfaRequired && (
            <div>
              <label htmlFor="totp" className="block text-xs font-medium text-gray-500 mb-1">Authenticator code</label>
              <input
                id="totp"
                inputMode="numeric"
                autoComplete="one-time-code"
                value={totp}
                onChange={(e) => setTotp(e.target.value)}
                placeholder="6-digit code"
                className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm tracking-widest"
                required
              />
            </div>
          )}

          <label className="flex items-center gap-2 text-sm text-gray-600 select-none cursor-pointer">
            <input
              type="checkbox"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              className="w-4 h-4 rounded border-gray-300 cursor-pointer"
              style={{ accentColor: theme.primary }}
            />
            Keep me signed in on this device
          </label>

          {error && (
            <p className="text-xs text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">{error}</p>
          )}

          <button
            type="submit"
            disabled={busy}
            className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg text-sm font-medium text-white disabled:opacity-50"
            style={{ background: theme.primary }}
          >
            <HiOutlineLockClosed className="w-4 h-4" />
            {busy ? 'Signing in…' : 'Sign in'}
          </button>

          <div className="flex items-center justify-between text-xs">
            <Link to="/signup" className="text-gray-500 hover:text-gray-800">Request access</Link>
            <button type="button" onClick={openForgot} className="text-gray-500 hover:text-gray-800">
              Forgot password?
            </button>
          </div>
        </form>
        )}

        <button
          onClick={() => { window.location.href = MICROSITE_URL; }}
          className="group w-full mt-3 bg-white rounded-2xl shadow p-4 flex items-center gap-3 hover:shadow-md transition text-left"
        >
          <div className="p-2.5 rounded-xl" style={{ background: theme.accentLight, color: theme.primary }}>
            <HiOutlineUserCircle className="w-5 h-5" />
          </div>
          <div className="flex-1">
            <p className="font-semibold text-gray-900 text-sm">Are you a customer?</p>
            <p className="text-xs text-gray-500">Get instant estimates &amp; chat with the assistant</p>
          </div>
          <HiArrowRight className="w-5 h-5 text-gray-300 group-hover:text-gray-500" />
        </button>
      </div>
    </div>
  );
}

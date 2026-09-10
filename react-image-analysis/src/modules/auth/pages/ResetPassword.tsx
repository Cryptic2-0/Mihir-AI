import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams, Link } from 'react-router-dom';
import { useTheme } from '@/context/ThemeContext';
import { completePasswordReset } from '@/api/cas';
import { HiOutlineLockClosed, HiOutlineCheckCircle } from 'react-icons/hi2';
import SourceTag from '@/shared/ui/SourceTag';
import PasswordInput from '@/shared/ui/PasswordInput';

const MIN_LEN = 8; // must match CAS DefaultResetPasswordService.MIN_PASSWORD_LEN

// Landing page for the emailed reset link: /reset-password?txn=…&token=…
// Reads the link's credentials from the query string, takes a new password, and
// completes the reset against CAS. This route is public (no session required).
export default function ResetPassword() {
  const { theme } = useTheme();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const txnId = params.get('txn') ?? '';
  const token = params.get('token') ?? '';

  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  const badLink = !txnId || !token;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password.length < MIN_LEN) {
      setError(`Password must be at least ${MIN_LEN} characters.`);
      return;
    }
    if (password !== confirm) {
      setError('The two passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      await completePasswordReset(txnId, token, password);
      setDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reset the password');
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

        <div className="bg-white rounded-2xl shadow p-6 space-y-4">
          {done ? (
            <div className="text-center space-y-3">
              <HiOutlineCheckCircle className="w-10 h-10 mx-auto" style={{ color: theme.primary }} />
              <h1 className="font-semibold text-gray-900">Password updated</h1>
              <p className="text-sm text-gray-600">You can now sign in with your new password.</p>
              <button
                onClick={() => navigate('/login')}
                className="w-full px-4 py-2.5 rounded-lg text-sm font-medium text-white"
                style={{ background: theme.primary }}
              >
                Go to sign in
              </button>
            </div>
          ) : badLink ? (
            <div className="text-center space-y-3">
              <h1 className="font-semibold text-gray-900">This link is incomplete</h1>
              <p className="text-sm text-gray-600">The reset link looks broken or has expired. Request a new one from the sign-in page.</p>
              <Link to="/login" className="inline-block text-sm font-medium" style={{ color: theme.primary }}>Back to sign in</Link>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <div className="flex items-center gap-2 text-gray-900">
                <HiOutlineLockClosed className="w-5 h-5" style={{ color: theme.primary }} />
                <h1 className="font-semibold">Choose a new password</h1>
                <SourceTag api="cas-api" className="ml-auto" />
              </div>

              <div>
                <label htmlFor="password" className="block text-xs font-medium text-gray-500 mb-1">New password</label>
                <PasswordInput
                  id="password"
                  autoFocus
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={`At least ${MIN_LEN} characters`}
                  required
                />
              </div>

              <div>
                <label htmlFor="confirm" className="block text-xs font-medium text-gray-500 mb-1">Confirm password</label>
                <PasswordInput
                  id="confirm"
                  autoComplete="new-password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  required
                />
              </div>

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
                {busy ? 'Updating…' : 'Update password'}
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}

import { useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useTheme } from '@/context/ThemeContext';
import { employeeSignup } from '@/api/cas';
import { HiOutlineUserPlus, HiOutlineCheckCircle, HiArrowLeft } from 'react-icons/hi2';
import SourceTag from '@/shared/ui/SourceTag';
import PasswordInput from '@/shared/ui/PasswordInput';

const MIN_LEN = 8;

// Public self-service employee signup. Creates a PENDING request in CAS — the account
// cannot sign in until a Super Admin or Director approves it. Role is assigned by the
// approver, so it is not collected here.
export default function Signup() {
  const { theme } = useTheme();
  const navigate = useNavigate();

  const [form, setForm] = useState({
    name: '', email: '', mobile: '', empCode: '', department: '', password: '', confirm: '',
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value }));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (form.password.length < MIN_LEN) {
      setError(`Password must be at least ${MIN_LEN} characters.`);
      return;
    }
    if (form.password !== form.confirm) {
      setError('The two passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const message = await employeeSignup({
        name: form.name,
        email: form.email,
        mobile: form.mobile || undefined,
        empCode: form.empCode || undefined,
        department: form.department || undefined,
        password: form.password,
      });
      setDone(message);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not submit your request');
    } finally {
      setBusy(false);
    }
  };

  const field = (key: keyof typeof form, label: string, opts: { type?: string; required?: boolean; placeholder?: string } = {}) => (
    <div>
      <label htmlFor={key} className="block text-xs font-medium text-gray-500 mb-1">
        {label} {opts.required && <span className="text-red-500">*</span>}
      </label>
      {opts.type === 'password' ? (
        <PasswordInput
          id={key}
          value={form[key]}
          onChange={set(key)}
          placeholder={opts.placeholder}
          required={opts.required}
        />
      ) : (
        <input
          id={key}
          type={opts.type ?? 'text'}
          value={form[key]}
          onChange={set(key)}
          placeholder={opts.placeholder}
          required={opts.required}
          className="w-full border border-gray-200 rounded-lg px-3 py-2 text-sm"
        />
      )}
    </div>
  );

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
              <h1 className="font-semibold text-gray-900">Request submitted</h1>
              <p className="text-sm text-gray-600">{done}</p>
              <button
                onClick={() => navigate('/login')}
                className="w-full px-4 py-2.5 rounded-lg text-sm font-medium text-white"
                style={{ background: theme.primary }}
              >
                Back to sign in
              </button>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <div className="flex items-center gap-2 text-gray-900">
                <HiOutlineUserPlus className="w-5 h-5" style={{ color: theme.primary }} />
                <h1 className="font-semibold">Request employee access</h1>
                <SourceTag api="cas-api" className="ml-auto" />
              </div>
              <p className="text-xs text-gray-500">
                A Super Admin or Director will review your request. You'll be able to sign in once it's approved.
              </p>

              {field('name', 'Full name', { required: true })}
              {field('email', 'Work email', { type: 'email', required: true, placeholder: 'you@company.com' })}
              <div className="grid grid-cols-2 gap-3">
                {field('empCode', 'Employee code', { required: true, placeholder: 'e.g. SO123' })}
                {field('mobile', 'Mobile')}
              </div>
              {field('department', 'Department', { placeholder: 'e.g. Sales' })}
              <div className="grid grid-cols-2 gap-3">
                {field('password', 'Password', { type: 'password', required: true, placeholder: `Min ${MIN_LEN} chars` })}
                {field('confirm', 'Confirm', { type: 'password', required: true })}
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
                <HiOutlineUserPlus className="w-4 h-4" />
                {busy ? 'Submitting…' : 'Submit request'}
              </button>
              <Link to="/login" className="flex items-center justify-center gap-1 text-sm text-gray-500 hover:text-gray-800">
                <HiArrowLeft className="w-4 h-4" /> Back to sign in
              </Link>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}

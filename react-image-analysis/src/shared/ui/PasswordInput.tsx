import { useState, type InputHTMLAttributes } from 'react';
import { HiOutlineEye, HiOutlineEyeSlash } from 'react-icons/hi2';

// A password field with a show/hide eye toggle. Drop-in for a plain
// <input type="password">: forwards every standard input prop (id,
// value, onChange, autoComplete, placeholder, required, autoFocus…).
type Props = Omit<InputHTMLAttributes<HTMLInputElement>, 'type'>;

export default function PasswordInput({ className, ...rest }: Props) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="relative">
      <input
        {...rest}
        type={visible ? 'text' : 'password'}
        className={`w-full border border-gray-200 rounded-lg pl-3 pr-10 py-2 text-sm ${className ?? ''}`}
      />
      <button
        type="button"
        onClick={() => setVisible((v) => !v)}
        tabIndex={-1}
        aria-label={visible ? 'Hide password' : 'Show password'}
        title={visible ? 'Hide password' : 'Show password'}
        className="absolute inset-y-0 right-0 flex items-center px-3 text-gray-400 hover:text-gray-600"
      >
        {visible ? <HiOutlineEyeSlash className="w-4 h-4" /> : <HiOutlineEye className="w-4 h-4" />}
      </button>
    </div>
  );
}

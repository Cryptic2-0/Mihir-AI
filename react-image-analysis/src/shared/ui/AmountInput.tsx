import { useEffect, useState, type InputHTMLAttributes } from 'react';

// A numeric field for money/quantities that cannot go negative and cannot be typed with a
// leading zero ("0500"). Every keystroke is sanitised, so a bad value can never be entered —
// as opposed to accepting it and complaining afterwards.
//
// Why it is a text input, not <input type="number">: a native number input reports an EMPTY
// string for partially-invalid content like "-" or "1e5", so a handler cannot see (or strip)
// what the user actually typed. `inputMode="decimal"` still gets the numeric keypad on phones,
// and dropping the spinner arrows suits an amount field anyway.
//
// The value is held as text internally so the box can be empty (meaning "not given" rather
// than a hard 0) and so an in-progress "12." survives until the decimals are typed.

interface Props extends Omit<InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'type'> {
  // null = the box is empty. Callers that need a number can treat null as 0.
  value: number | null;
  onChange: (value: number | null) => void;
  // Decimal places to accept (0 = whole numbers only, e.g. a quantity). Defaults to 2 (paise).
  decimals?: number;
  // Whether a bare 0 is a legal value. Off by default: for an amount, a leading 0 is almost
  // always a typo. Turn it on for fields where zero is meaningful (a 0% tax, say).
  allowZero?: boolean;
}

// Exported so callers can sanitise a value that arrives from somewhere other than typing
// (a paste handler, a bulk import preview, a default pulled from an API).
export function sanitizeAmount(raw: string, decimals = 2, allowZero = false): string {
  const cleaned = raw.replace(decimals > 0 ? /[^\d.]/g : /\D/g, ''); // drops '-', '+', 'e', spaces
  const [head = '', ...tail] = cleaned.split('.');
  const hasDot = decimals > 0 && cleaned.includes('.');
  const intPart = head.replace(/^0+(?=\d)/, ''); // "0500" → "500"; a lone "0" survives
  const decPart = tail.join('').slice(0, decimals); // collapse extra dots, cap the precision
  if (hasDot) return `${intPart || '0'}.${decPart}`; // keep "0.5" typable
  return intPart === '0' && !allowZero ? '' : intPart; // a bare leading 0 clears the box
}

export default function AmountInput({
  value,
  onChange,
  decimals = 2,
  allowZero = false,
  className,
  ...rest
}: Props) {
  const [text, setText] = useState(value == null ? '' : String(value));

  // Re-sync when the parent sets a different value (e.g. auto-filled from a lookup). Compared
  // numerically so a half-typed "12." is not clobbered while it still means the same number.
  useEffect(() => {
    const shown = text === '' ? null : Number(text);
    if (value !== shown) setText(value == null ? '' : String(value));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const handle = (raw: string) => {
    const next = sanitizeAmount(raw, decimals, allowZero);
    setText(next);
    onChange(next === '' ? null : Number(next));
  };

  return (
    <input
      {...rest}
      type="text"
      inputMode={decimals > 0 ? 'decimal' : 'numeric'}
      value={text}
      onChange={(e) => handle(e.target.value)}
      className={className}
    />
  );
}

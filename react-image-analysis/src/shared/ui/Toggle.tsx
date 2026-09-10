// A single toggle switch, used across the console for boolean columns (is_active,
// is_primary, …). Variants:
//   - 'card'   : the full bordered card with label + ENABLED/DISABLED badge + caption.
//   - 'switch' : a compact sliding pill with an optional inline label (list cells).
//   - 'field'  : a compact bordered chip (small switch + label) that packs tightly in
//                a flex-wrap "flags" row on edit forms — much denser than a full field.
interface Props {
  checked: boolean;
  onChange: (next: boolean) => void;
  label?: string;
  description?: string;
  enabledText?: string;
  disabledText?: string;
  variant?: 'card' | 'switch' | 'field';
  size?: 'sm' | 'md'; // 'sm' → compact switch for dense list cells
  disabled?: boolean;
}

export default function Toggle({
  checked,
  onChange,
  label,
  description,
  enabledText = 'Enabled',
  disabledText = 'Disabled',
  variant = 'switch',
  size = 'md',
  disabled = false,
}: Props) {
  const dims =
    size === 'sm'
      ? { track: 'w-8 h-5', knob: 'w-4 h-4', on: 'translate-x-3' }
      : { track: 'w-11 h-6', knob: 'w-5 h-5', on: 'translate-x-5' };
  // The "on" colours follow the active theme palette (CSS vars set in ThemeContext),
  // so the toggle matches the rest of the form when the palette changes.
  const onBg = { backgroundColor: 'var(--color-primary)' };
  const onChip = { backgroundColor: 'var(--color-accent-light)', borderColor: 'var(--color-primary-light)' };
  const onText = { color: 'var(--color-primary-dark)' };
  const pill = (
    <div
      className={`relative ${dims.track} rounded-full transition-colors duration-200 shrink-0 ${checked ? '' : 'bg-slate-300'}`}
      style={checked ? onBg : undefined}
    >
      <div
        className={`absolute top-0.5 left-0.5 ${dims.knob} bg-white rounded-full shadow-md transform transition-transform duration-200 ${
          checked ? dims.on : 'translate-x-0'
        }`}
      />
    </div>
  );

  const toggle = () => {
    if (!disabled) onChange(!checked);
  };

  if (variant === 'switch') {
    return (
      <button
        type="button"
        onClick={toggle}
        disabled={disabled}
        className="inline-flex items-center gap-2.5 select-none disabled:opacity-50"
        aria-pressed={checked}
        title={checked ? enabledText : disabledText}
      >
        {pill}
        {label && <span className="text-sm font-medium text-slate-700">{label}</span>}
      </button>
    );
  }

  // Compact chip: small switch + label inside a subtle border. Packs tightly in a row.
  if (variant === 'field') {
    return (
      <button
        type="button"
        onClick={toggle}
        disabled={disabled}
        aria-pressed={checked}
        title={description || (checked ? enabledText : disabledText)}
        className={`inline-flex items-center gap-2 h-9 pl-2 pr-3 rounded-lg border transition-colors select-none disabled:opacity-50 ${
          checked ? '' : 'bg-slate-50 border-slate-200 hover:bg-slate-100'
        }`}
        style={checked ? onChip : undefined}
      >
        {pill}
        {label && <span className="text-sm font-medium text-slate-600" style={checked ? onText : undefined}>{label}</span>}
      </button>
    );
  }

  return (
    <div
      onClick={toggle}
      className={`inline-flex items-center gap-4 p-3.5 rounded-2xl border transition-all cursor-pointer select-none w-full ${
        checked ? 'shadow-2xs' : 'bg-slate-50 border-slate-200 hover:bg-slate-100/70'
      } ${disabled ? 'opacity-50 pointer-events-none' : ''}`}
      style={checked ? onChip : undefined}
    >
      {pill}
      <div className="flex flex-col min-w-0">
        <div className="flex items-center gap-2">
          <span className="text-xs font-bold text-slate-800">{label}</span>
          <span
            className={`text-[10px] font-bold px-1.5 py-0.2 rounded ${
              checked ? 'bg-emerald-100 text-emerald-700 border border-emerald-200' : 'bg-slate-200 text-slate-600'
            }`}
          >
            {checked ? enabledText.toUpperCase() : disabledText.toUpperCase()}
          </span>
        </div>
        {description && <span className="text-[11px] text-slate-500 font-medium truncate">{description}</span>}
      </div>
    </div>
  );
}

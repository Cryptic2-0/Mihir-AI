import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { DbKey, Option } from '@/types';
import { getOptions } from '@/api/console';
import { useMeta } from '@/context/MetaContext';
import { labelColumnFor } from '@/lib/fields';
import {
  HiOutlineChevronDown,
  HiOutlineMagnifyingGlass,
  HiOutlineCheck,
  HiOutlineTag,
} from 'react-icons/hi2';

interface Props {
  db: DbKey;
  table: string;
  labelColumn?: string;
  value: unknown;
  onChange: (v: string, label?: string) => void;
  required?: boolean;
  id?: string;
  placeholder?: string;
  disabled?: boolean;
  // Hide this option value from the list (e.g. a dealer can't be its own parent).
  excludeValue?: string | number | null;
  // Hide several values at once (e.g. scope codes already claimed by another rule).
  excludeValues?: (string | number)[];
  // Restrict the option list to ONLY these values (e.g. rfq_item_id scoped to this
  // quote's items). When set, options not in this list are dropped after fetch.
  includeValues?: (string | number)[];
  // Compact trigger for inline editors — smaller padding/font to match text inputs.
  compact?: boolean;
  // Server-side filter: "col:val" pairs joined by comma, e.g. "party_type_code:VENDOR".
  filter?: string;
  // Only fetch options after the operator types at least this many characters. Prevents
  // a full-table scan on open for reference tables with thousands of rows (city, pincode).
  // Default 0 = fetch immediately on open.
  minSearchChars?: number;
}

// Where to render the popover, in viewport (fixed) coordinates.
interface MenuPos {
  left: number;
  width: number;
  // Exactly one of `top` / `bottom` is set: `top` when the menu drops below the
  // trigger, `bottom` when it flips above (anchoring the menu's bottom edge just
  // over the trigger, so we never need to know the menu's height in advance).
  top?: number;
  bottom?: number;
  maxHeight: number;
}

export default function Picker({
  db,
  table,
  labelColumn,
  value,
  onChange,
  required,
  id,
  placeholder,
  disabled = false,
  excludeValue,
  excludeValues,
  includeValues,
  compact = false,
  filter,
  minSearchChars = 0,
}: Props) {
  const { meta } = useMeta();
  const [query, setQuery] = useState('');
  const [options, setOptions] = useState<Option[]>([]);
  const [open, setOpen] = useState(false);
  const [selectedLabel, setSelectedLabel] = useState<string>('');
  const [selectedSub, setSelectedSub] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [pos, setPos] = useState<MenuPos | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const refTable = meta?.[db]?.[table];
  const label = labelColumn ?? (refTable ? labelColumnFor(refTable) : undefined);

  // Resolve human-readable label for value
  useEffect(() => {
    if (value === '' || value === null || value === undefined) {
      setSelectedLabel('');
      setSelectedSub('');
      return;
    }
    getOptions(db, table, label, undefined, filter)
      .then((opts) => {
        const hit = opts.find((o) => String(o.value) === String(value));
        setSelectedLabel(hit ? String(hit.label) : String(value));
        setSelectedSub(hit && hit.sublabel != null && hit.sublabel !== '' ? String(hit.sublabel) : '');
      })
      .catch(() => {});
  }, [db, table, label, value, filter]);

  useEffect(() => {
    if (!open) return;
    // Search-gated tables (city, pincode): stay empty until the operator types enough
    // characters. Avoids a full-table scan on open for reference tables with tens of
    // thousands of rows.
    if (minSearchChars > 0 && query.length < minSearchChars) {
      setOptions([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    const h = setTimeout(() => {
      getOptions(db, table, label, query, filter)
        .then(setOptions)
        .catch(() => setOptions([]))
        .finally(() => setLoading(false));
    }, 200);
    return () => clearTimeout(h);
  }, [db, table, label, query, open, filter, minSearchChars]);

  // Position the portaled popover against the trigger's viewport rect. Recomputed
  // on open and while open on scroll/resize, so it tracks the field even inside
  // scrollable, overflow-hidden ancestors (which would otherwise clip an absolute
  // popover — the reason this menu is portaled to <body> with position: fixed).
  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const el = triggerRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const gap = 6;
      const spaceBelow = window.innerHeight - r.bottom;
      const spaceAbove = r.top;
      const dropDown = spaceBelow >= 280 || spaceBelow >= spaceAbove;
      // Cap the menu so it shows ~10 rows and scrolls, instead of ballooning to fill the
      // page (a long reference list would otherwise cover the whole form).
      const CAP = 420;
      if (dropDown) {
        setPos({ left: r.left, width: r.width, top: r.bottom + gap, maxHeight: Math.min(Math.max(160, spaceBelow - gap - 8), CAP) });
      } else {
        setPos({ left: r.left, width: r.width, bottom: window.innerHeight - r.top + gap, maxHeight: Math.min(Math.max(160, spaceAbove - gap - 8), CAP) });
      }
    };
    place();
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [open]);

  // Close on outside click — accounting for the popover living in a portal, so a
  // click inside it is NOT inside the trigger's subtree.
  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      const t = e.target as Node;
      if (triggerRef.current?.contains(t)) return;
      if (menuRef.current?.contains(t)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  const select = (o: Option) => {
    onChange(String(o.value), String(o.label));
    setSelectedLabel(String(o.label));
    setOpen(false);
    setQuery('');
  };

  const hasValue = value !== '' && value !== null && value !== undefined;
  // Options to show, minus any excluded value (e.g. the current dealer can't parent itself).
  const visibleOptions =
    (() => {
      const hidden = new Set((excludeValues ?? []).map(String));
      if (excludeValue !== undefined && excludeValue !== null && excludeValue !== '') {
        hidden.add(String(excludeValue));
      }
      const allowed = includeValues ? new Set(includeValues.map(String)) : null;
      let out = hidden.size ? options.filter((o) => !hidden.has(String(o.value))) : options;
      if (allowed) out = out.filter((o) => allowed.has(String(o.value)));
      return out;
    })();

  return (
    <div className="relative w-full">
      {/* Custom Picker Trigger Box */}
      <button
        id={id}
        ref={triggerRef}
        type="button"
        disabled={disabled}
        onClick={() => {
          if (!disabled) setOpen((prev) => !prev);
        }}
        className={`w-full flex items-center justify-between gap-2 ${compact ? 'h-8 px-2 text-xs rounded' : 'h-10 px-3.5 text-sm rounded-xl shadow-2xs'} bg-white border border-slate-200 hover:border-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500 transition-all text-left ${
          disabled ? 'bg-slate-100 text-slate-400 cursor-not-allowed' : ''
        } ${open ? 'ring-2 ring-amber-500/20 border-amber-500' : ''}`}
      >
        <div className={`flex items-center ${compact ? 'gap-1.5' : 'gap-2'} truncate`}>
          <HiOutlineTag className={`${compact ? 'w-3 h-3' : 'w-4 h-4'} text-amber-500 shrink-0`} />
          {selectedLabel ? (
            <div className="flex items-center gap-2 min-w-0">
              <span className="font-semibold text-slate-800 truncate min-w-0">{selectedLabel}</span>
              {selectedSub && <span className="text-xs text-slate-400 truncate shrink-0 max-w-[40%]">· {selectedSub}</span>}
              {hasValue && (
                <span className="px-1.5 py-0.5 text-[10px] font-mono font-bold bg-amber-100 text-amber-700 rounded border border-amber-200 shrink-0">
                  #{String(value)}
                </span>
              )}
            </div>
          ) : (
            <span className="text-slate-400 font-normal">
              {placeholder || `Select ${table}…`}
            </span>
          )}
        </div>
        <HiOutlineChevronDown
          className={`w-4 h-4 text-slate-400 transition-transform duration-200 ${
            open ? 'rotate-180 text-amber-600' : ''
          }`}
        />
      </button>

      {/* Searchable popover — portaled to <body> with fixed positioning so no
          overflow-hidden / scrollable ancestor can clip it. */}
      {open && !disabled && pos &&
        createPortal(
          <div
            ref={menuRef}
            style={{
              position: 'fixed',
              left: pos.left,
              width: pos.width,
              top: pos.top,
              bottom: pos.bottom,
              maxHeight: pos.maxHeight,
            }}
            className="flex flex-col bg-white border border-slate-200 rounded-2xl shadow-xl z-[100] overflow-hidden animate-in p-2 gap-1.5"
          >
            {/* Search Input Box */}
            <div className="relative shrink-0">
              <HiOutlineMagnifyingGlass className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-400" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={`Search ${table}…`}
                autoFocus
                className="w-full pl-9 pr-3 py-1.5 text-xs border border-slate-200 rounded-xl bg-slate-50 focus:bg-white focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500"
              />
            </div>

            {/* Options List */}
            <div className="min-h-0 flex-1 overflow-y-auto space-y-1 pr-0.5">
              {loading ? (
                <div className="p-3 text-center text-xs text-slate-400 font-medium">
                  Searching options…
                </div>
              ) : visibleOptions.length === 0 ? (
                <div className="p-3 text-center text-xs text-slate-400 font-medium">
                  {minSearchChars > 0 && query.length < minSearchChars
                    ? `Type at least ${minSearchChars} character${minSearchChars === 1 ? '' : 's'} to search…`
                    : 'No matching options found'}
                </div>
              ) : (
                visibleOptions.map((o) => {
                  const isSelected = String(o.value) === String(value);
                  return (
                    <button
                      key={String(o.value)}
                      type="button"
                      onClick={() => select(o)}
                      className={`w-full flex items-center justify-between px-3 py-2 text-xs rounded-xl font-medium transition-all ${
                        isSelected
                          ? 'bg-amber-50 text-amber-900 font-bold border border-amber-200'
                          : 'text-slate-700 hover:bg-slate-100 hover:text-slate-900'
                      }`}
                    >
                      <div className="flex flex-col min-w-0 flex-1 mr-2 text-left">
                        <span className="font-semibold truncate w-full">{String(o.label)}</span>
                        {o.sublabel != null && o.sublabel !== '' && String(o.sublabel) !== String(o.label) && (
                          <span className="text-[10px] font-mono text-slate-400 truncate w-full">{String(o.sublabel)}</span>
                        )}
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <span className="px-1.5 py-0.5 text-[10px] font-mono font-bold bg-slate-100 text-slate-600 rounded">
                          #{String(o.value)}
                        </span>
                        {isSelected && <HiOutlineCheck className="w-4 h-4 text-amber-600 stroke-[2.5]" />}
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}

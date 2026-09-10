import { useEffect, useState, useRef } from 'react';
import { getGeographyRoles, type RoleItem } from '@/api/geography';
import {
  HiOutlineChevronDown,
  HiOutlineUserGroup,
  HiOutlineCheck,
  HiOutlineXMark,
  HiOutlineShieldCheck,
} from 'react-icons/hi2';

interface RoleDropdownProps {
  id?: string;
  value: string | number;
  onChange: (value: string | number, roleItem?: RoleItem) => void;
  required?: boolean;
  className?: string;
  useId?: boolean;
  // Constrain which role keys are offered: `includeKeys` = only these (dealer,
  // customer); `excludeKeys` = all but these (employee excludes dealer/customer roles).
  includeKeys?: string[];
  excludeKeys?: string[];
}

export function RoleDropdown({
  id,
  value,
  onChange,
  required = false,
  className,
  useId = true,
  includeKeys,
  excludeKeys,
}: RoleDropdownProps) {
  const [roles, setRoles] = useState<RoleItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [isOpen, setIsOpen] = useState(false);
  const [search, setSearch] = useState('');
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    getGeographyRoles()
      .then(setRoles)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);

  // Close dropdown on click outside
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const selectedItem = roles.find(
    (r) => r.key === value || r.name === value
  );

  const allowedRoles = roles.filter(
    (r) => (!includeKeys || includeKeys.includes(r.key)) && (!excludeKeys || !excludeKeys.includes(r.key)),
  );
  const filteredRoles = allowedRoles.filter(
    (r) =>
      r.name.toLowerCase().includes(search.toLowerCase().trim()) ||
      r.key.toLowerCase().includes(search.toLowerCase().trim())
  );

  const hasValue = value !== '' && value !== null && value !== undefined;

  return (
    <div ref={dropdownRef} className="relative w-full">
      {/* Autocomplete Input Container */}
      <div className="relative flex items-center">
        <HiOutlineShieldCheck className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-amber-500 pointer-events-none z-10" />
        <input
          id={id}
          type="text"
          disabled={loading}
          value={
            isOpen
              ? search
              : selectedItem
              ? `${selectedItem.name} (${selectedItem.key})`
              : hasValue
              ? String(value)
              : ''
          }
          onFocus={() => {
            setIsOpen(true);
            setSearch('');
          }}
          onChange={(e) => {
            setSearch(e.target.value);
            setIsOpen(true);
            if (!e.target.value.trim()) {
              onChange(''); // Unselect/clear filter on text empty
            }
          }}
          placeholder={loading ? 'Loading roles…' : '👑 Type / Select Role…'}
          className={`w-full pl-9 pr-14 py-2 text-xs bg-white border border-slate-200 rounded-xl hover:border-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500 transition-all font-medium placeholder:text-slate-400 shadow-2xs ${
            isOpen ? 'ring-2 ring-amber-500/20 border-amber-500' : ''
          } ${className ?? ''}`}
        />

        <div className="absolute right-2.5 top-1/2 -translate-y-1/2 flex items-center gap-1">
          {hasValue && (
            <button
              type="button"
              title="Clear / Unselect Role Filter"
              onClick={(e) => {
                e.stopPropagation();
                onChange('');
                setSearch('');
                setIsOpen(false);
              }}
              className="p-1 text-slate-400 hover:text-red-500 rounded-full hover:bg-slate-100 transition-colors"
            >
              <HiOutlineXMark className="w-3.5 h-3.5 stroke-[2.5]" />
            </button>
          )}
          <button
            type="button"
            onClick={() => setIsOpen((prev) => !prev)}
            className="p-0.5 text-slate-400 hover:text-amber-600"
          >
            <HiOutlineChevronDown
              className={`w-4 h-4 transition-transform duration-200 ${
                isOpen ? 'rotate-180 text-amber-600' : ''
              }`}
            />
          </button>
        </div>
      </div>

      {/* Custom Autocomplete Popover Menu */}
      {isOpen && (
        <div className="absolute left-0 right-0 top-full mt-1.5 bg-white border border-slate-200 rounded-2xl shadow-xl z-50 overflow-hidden animate-in p-1.5 space-y-1">
          <div className="max-h-52 overflow-y-auto space-y-1 pr-0.5">
            {/* Unselect / Clear Option */}
            <button
              type="button"
              onClick={() => {
                onChange('');
                setIsOpen(false);
                setSearch('');
              }}
              className="w-full flex items-center justify-between px-3 py-2 text-xs rounded-xl font-medium text-slate-500 hover:bg-amber-50 hover:text-amber-900 transition-all border border-dashed border-slate-200"
            >
              <span className="flex items-center gap-2">
                <HiOutlineXMark className="w-3.5 h-3.5 text-slate-400" />
                <span>— All Roles (Clear Filter) —</span>
              </span>
              {!hasValue && <HiOutlineCheck className="w-4 h-4 text-slate-400" />}
            </button>

            {filteredRoles.length === 0 ? (
              <div className="p-3 text-center text-xs text-slate-400 font-medium">
                No roles matching "{search}"
              </div>
            ) : (
              filteredRoles.map((r) => {
                const isSelected = value === r.key || value === r.name;
                return (
                  <button
                    key={r.key}
                    type="button"
                    onClick={() => {
                      // `role.key` is now the PK (there is no numeric id anymore), so
                      // both branches resolve to the same value.
                      onChange(r.key, r);
                      setIsOpen(false);
                      setSearch('');
                    }}
                    className={`w-full flex items-center justify-between px-3 py-2 text-xs rounded-xl font-medium transition-all ${
                      isSelected
                        ? 'bg-amber-50 text-amber-900 font-bold border border-amber-200'
                        : 'text-slate-700 hover:bg-slate-100 hover:text-slate-900'
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <HiOutlineUserGroup
                        className={`w-3.5 h-3.5 ${isSelected ? 'text-amber-600' : 'text-slate-400'}`}
                      />
                      <span>{r.name}</span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="px-1.5 py-0.5 text-[10px] font-mono font-bold bg-slate-100 text-slate-600 rounded">
                        {r.key}
                      </span>
                      {isSelected && <HiOutlineCheck className="w-4 h-4 text-amber-600 stroke-[2.5]" />}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}

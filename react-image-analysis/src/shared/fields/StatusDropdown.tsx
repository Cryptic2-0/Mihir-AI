import { useEffect, useState, useRef } from 'react';
import { getGeographyStatuses, type StatusOptionItem } from '@/api/geography';
import { HiOutlineChevronDown, HiOutlineCheck } from 'react-icons/hi2';

interface StatusDropdownProps {
  id?: string;
  value: string;
  onChange: (status: string, item?: StatusOptionItem) => void;
  required?: boolean;
  className?: string;
}

export function StatusDropdown({ id, value, onChange, required, className }: StatusDropdownProps) {
  const [statuses, setStatuses] = useState<StatusOptionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [isOpen, setIsOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    getGeographyStatuses()
      .then((list) => setStatuses(list))
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const selected = statuses.find((s) => s.code === value) ?? {
    code: value || 'ACTIVE',
    label: value || 'Active',
    color: 'emerald',
    description: 'Operational status',
  };

  const getColorClasses = (color?: string) => {
    switch (color) {
      case 'emerald':
        return 'bg-emerald-100 text-emerald-800 border-emerald-300';
      case 'amber':
        return 'bg-amber-100 text-amber-800 border-amber-300';
      case 'blue':
        return 'bg-blue-100 text-blue-800 border-blue-300';
      case 'red':
        return 'bg-red-100 text-red-800 border-red-300';
      default:
        return 'bg-slate-100 text-slate-800 border-slate-300';
    }
  };

  return (
    <div ref={dropdownRef} className="relative w-full">
      <button
        id={id}
        type="button"
        disabled={loading}
        onClick={() => setIsOpen((prev) => !prev)}
        className={`w-full flex items-center justify-between gap-2 px-3.5 py-2.5 text-sm bg-white border border-slate-200 rounded-xl hover:border-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500 transition-all text-left shadow-2xs ${
          isOpen ? 'ring-2 ring-amber-500/20 border-amber-500' : ''
        } ${className ?? ''}`}
      >
        <div className="flex items-center gap-2 truncate">
          <span
            className={`px-2 py-0.5 text-xs font-bold rounded-lg border ${getColorClasses(
              selected.color
            )}`}
          >
            {selected.label || selected.code}
          </span>
          <span className="text-slate-400 text-xs truncate hidden sm:inline font-medium">
            {selected.description}
          </span>
        </div>
        <HiOutlineChevronDown
          className={`w-4 h-4 text-slate-400 transition-transform duration-200 ${
            isOpen ? 'rotate-180 text-amber-600' : ''
          }`}
        />
      </button>

      {isOpen && (
        <div className="absolute left-0 right-0 top-full mt-1.5 bg-white border border-slate-200 rounded-2xl shadow-xl z-50 overflow-hidden animate-in p-2 space-y-1">
          {statuses.map((s) => {
            const isSel = value === s.code;
            return (
              <button
                key={s.code}
                type="button"
                onClick={() => {
                  onChange(s.code, s);
                  setIsOpen(false);
                }}
                className={`w-full flex items-center justify-between p-2.5 rounded-xl text-xs transition-all text-left ${
                  isSel
                    ? 'bg-amber-50/80 border border-amber-200 font-bold'
                    : 'hover:bg-slate-50 text-slate-700 hover:text-slate-900'
                }`}
              >
                <div className="flex flex-col gap-0.5">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-2 py-0.5 text-xs font-bold rounded-lg border ${getColorClasses(
                        s.color
                      )}`}
                    >
                      {s.label}
                    </span>
                    <span className="font-mono text-[10px] text-slate-400">{s.code}</span>
                  </div>
                  <span className="text-[11px] text-slate-500 font-normal">{s.description}</span>
                </div>
                {isSel && <HiOutlineCheck className="w-4 h-4 text-amber-600 stroke-[2.5]" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

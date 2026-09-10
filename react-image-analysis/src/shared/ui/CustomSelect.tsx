import React, { useState, useRef, useEffect, useMemo } from 'react';
import { HiChevronDown, HiCheck, HiMagnifyingGlass } from 'react-icons/hi2';

export interface CustomSelectOption {
  value: string | number;
  label: string;
  sublabel?: string;
  icon?: React.ReactNode;
  badge?: string;
}

export interface CustomSelectProps {
  options: CustomSelectOption[];
  value: string | number;
  onChange: (value: string | number) => void;
  placeholder?: string;
  className?: string;
  variant?: 'light' | 'dark';
  size?: 'sm' | 'md' | 'lg';
  disabled?: boolean;
  fullWidth?: boolean;
  // Show a filter input at the top of the dropdown (matches label + sublabel + value).
  // Useful for long lists such as the employee selector.
  searchable?: boolean;
}

export function CustomSelect({
  options,
  value,
  onChange,
  placeholder = 'Select an option',
  className = '',
  variant = 'light',
  size = 'md',
  disabled = false,
  fullWidth = true,
  searchable = false,
}: CustomSelectProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [search, setSearch] = useState('');
  const containerRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  const selectedOption = options.find((opt) => String(opt.value) === String(value));

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Reset the filter and focus the input each time the dropdown opens.
  useEffect(() => {
    if (isOpen && searchable) {
      setSearch('');
      const t = setTimeout(() => searchInputRef.current?.focus(), 0);
      return () => clearTimeout(t);
    }
  }, [isOpen, searchable]);

  const filteredOptions = useMemo(() => {
    const term = search.toLowerCase().trim();
    if (!searchable || !term) return options;
    return options.filter((opt) =>
      `${opt.label} ${opt.sublabel ?? ''} ${opt.value}`.toLowerCase().includes(term),
    );
  }, [options, search, searchable]);

  const handleSelect = (val: string | number) => {
    onChange(val);
    setIsOpen(false);
  };

  const isDark = variant === 'dark';

  const sizeClasses = {
    sm: 'px-2.5 py-1.5 text-xs rounded-xl',
    md: 'px-3 py-2 text-sm rounded-xl',
    lg: 'px-4 py-2.5 text-base rounded-2xl',
  }[size];

  return (
    <div ref={containerRef} className={`relative ${fullWidth ? 'w-full' : 'inline-block'} ${className}`}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => setIsOpen(!isOpen)}
        className={`w-full flex items-center justify-between gap-2 transition-all font-medium border text-left outline-none ${sizeClasses} ${
          isDark
            ? 'bg-slate-800 border-slate-700 text-white hover:bg-slate-750 focus:ring-2 focus:ring-amber-500/50'
            : 'bg-slate-50 hover:bg-white border-slate-200 text-slate-800 focus:bg-white focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500'
        } ${disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'} ${isOpen ? (isDark ? 'ring-2 ring-amber-500/50 border-amber-500 bg-slate-800' : 'ring-2 ring-amber-500/20 border-amber-500 bg-white') : ''}`}
      >
        <span className="truncate flex items-center gap-2">
          {selectedOption?.icon && <span className="shrink-0">{selectedOption.icon}</span>}
          <span className="truncate">{selectedOption ? selectedOption.label : placeholder}</span>
          {selectedOption?.badge && (
            <span className="ml-1 px-1.5 py-0.5 text-[10px] font-bold rounded-md bg-amber-500/20 text-amber-500">
              {selectedOption.badge}
            </span>
          )}
        </span>
        <HiChevronDown
          className={`w-4 h-4 shrink-0 transition-transform duration-200 ${isOpen ? 'rotate-180 text-amber-500' : isDark ? 'text-slate-400' : 'text-slate-400'}`}
        />
      </button>

      {isOpen && (
        <div
          className={`absolute left-0 right-0 mt-1.5 z-50 max-h-64 overflow-y-auto rounded-2xl border shadow-2xl transition-all duration-150 transform origin-top animate-in fade-in zoom-in-95 ${
            isDark
              ? 'bg-slate-900 border-slate-700/80 text-slate-100'
              : 'bg-white border-slate-200 text-slate-800'
          }`}
          style={{ minWidth: '100%' }}
        >
          {searchable && (
            <div
              className={`sticky top-0 z-10 p-1.5 border-b ${
                isDark ? 'bg-slate-900 border-slate-700/80' : 'bg-white border-slate-100'
              }`}
            >
              <div className="relative">
                <HiMagnifyingGlass
                  className={`absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 pointer-events-none ${
                    isDark ? 'text-slate-400' : 'text-slate-400'
                  }`}
                />
                <input
                  ref={searchInputRef}
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && filteredOptions.length > 0) {
                      e.preventDefault();
                      handleSelect(filteredOptions[0].value);
                    }
                  }}
                  placeholder="Search…"
                  className={`w-full pl-8 pr-2.5 py-1.5 text-xs rounded-lg border font-medium outline-none ${
                    isDark
                      ? 'bg-slate-800 border-slate-700 text-white placeholder:text-slate-500 focus:border-amber-500'
                      : 'bg-slate-50 border-slate-200 text-slate-800 placeholder:text-slate-400 focus:border-amber-500 focus:bg-white'
                  }`}
                />
              </div>
            </div>
          )}
          <div className="p-1.5 space-y-0.5">
            {filteredOptions.length === 0 && (
              <div className={`px-3 py-4 text-center text-xs font-medium ${isDark ? 'text-slate-400' : 'text-slate-400'}`}>
                No matches found
              </div>
            )}
            {filteredOptions.map((opt) => {
              const isSelected = String(opt.value) === String(value);
              return (
                <button
                  key={String(opt.value)}
                  type="button"
                  onClick={() => handleSelect(opt.value)}
                  className={`w-full text-left px-3 py-2 text-xs font-medium rounded-xl flex items-center justify-between transition-all ${
                    isSelected
                      ? isDark
                        ? 'bg-amber-500/20 text-amber-300 font-bold border border-amber-500/30'
                        : 'bg-amber-50 text-amber-950 font-bold border border-amber-200'
                      : isDark
                      ? 'hover:bg-slate-800 text-slate-200'
                      : 'hover:bg-slate-100 text-slate-700'
                  }`}
                >
                  <div className="flex items-center gap-2 truncate">
                    {opt.icon && <span className="shrink-0">{opt.icon}</span>}
                    <div className="truncate">
                      <div className="truncate">{opt.label}</div>
                      {opt.sublabel && (
                        <div className={`text-[10px] ${isDark ? 'text-slate-400' : 'text-slate-400'}`}>{opt.sublabel}</div>
                      )}
                    </div>
                  </div>
                  {isSelected && <HiCheck className="w-4 h-4 text-amber-500 shrink-0 ml-2" />}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

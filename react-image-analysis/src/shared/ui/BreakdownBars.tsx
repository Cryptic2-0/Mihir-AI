import { Link } from 'react-router-dom';
import type { ReactNode } from 'react';
import { BarsSkeleton } from './Skeleton';

export interface BarItem {
  label: string;
  value: number;
  to?: string; // deep-link to the filtered list when clicked
  color?: string; // bar color (hex)
}

// A compact "breakdown" panel: a titled list of horizontal bars, each optionally a
// clickable deep-link into the matching filtered workspace list. Bar width ∝ value.
// Every row is individually clickable (unlike a single recharts bar chart).
export function BreakdownBars({
  title,
  items,
  source,
  valueFormat,
  emptyLabel = 'No data',
  maxRows,
  loading,
}: {
  title?: string;
  items: BarItem[];
  source?: ReactNode;
  valueFormat?: (n: number) => string;
  emptyLabel?: string;
  maxRows?: number;
  loading?: boolean;
}) {
  if (loading) return <BarsSkeleton rows={maxRows && maxRows < 6 ? maxRows : 5} />;
  const shown = maxRows ? items.slice(0, maxRows) : items;
  const max = Math.max(1, ...shown.map((i) => i.value));
  const fmt = valueFormat ?? ((n: number) => n.toLocaleString('en-IN'));

  return (
    <div className="bg-white rounded-xl shadow p-5">
      {title && (
        <h3 className="text-sm font-semibold text-gray-700 mb-3 flex items-center justify-between gap-2">
          <span>{title}</span>
          {source}
        </h3>
      )}
      {shown.length === 0 ? (
        <div className="py-6 text-center text-gray-400 text-sm">{emptyLabel}</div>
      ) : (
        <div className="space-y-2.5">
          {shown.map((it, idx) => {
            const pct = Math.round((it.value / max) * 100);
            const inner = (
              <>
                <div className="flex items-center justify-between text-sm mb-1 gap-2">
                  <span className="text-gray-700 truncate">{it.label}</span>
                  <span className="font-semibold text-gray-900 tabular-nums shrink-0">{fmt(it.value)}</span>
                </div>
                <div className="h-2 rounded-full bg-gray-100 overflow-hidden">
                  <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, background: it.color ?? '#3b82f6' }} />
                </div>
              </>
            );
            return it.to ? (
              <Link key={idx} to={it.to} className="block rounded-lg -mx-1 px-1 py-0.5 hover:bg-slate-50 transition-colors" title={`View ${it.label}`}>
                {inner}
              </Link>
            ) : (
              <div key={idx}>{inner}</div>
            );
          })}
        </div>
      )}
    </div>
  );
}

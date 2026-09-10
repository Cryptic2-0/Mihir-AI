import { Link } from 'react-router-dom';
import type { ReactNode } from 'react';
import { KpiSkeleton } from './Skeleton';

// A single dashboard stat card. Clickable when `to` is set (wraps in a router Link),
// so a KPI can deep-link into the matching filtered workspace list. Shows a shimmer
// placeholder while `loading`.
export function Kpi({
  icon,
  label,
  value,
  sub,
  color = 'bg-slate-100 text-slate-500',
  to,
  loading,
}: {
  icon?: ReactNode;
  label: string;
  value: string;
  sub?: string;
  color?: string;
  to?: string;
  loading?: boolean;
}) {
  if (loading) return <KpiSkeleton />;
  const body = (
    <div className="bg-white rounded-xl shadow p-5 h-full hover:shadow-md transition">
      <div className="flex items-center gap-3">
        {icon && <div className={`p-2.5 rounded-lg ${color}`}>{icon}</div>}
        <div className="min-w-0">
          <p className="text-xs text-gray-500 font-medium truncate">{label}</p>
          <p className="text-xl font-bold text-gray-900 mt-0.5 tabular-nums">{value}</p>
          {sub && <p className="text-[11px] text-gray-400 mt-0.5 truncate">{sub}</p>}
        </div>
      </div>
    </div>
  );
  return to ? <Link to={to}>{body}</Link> : body;
}

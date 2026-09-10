import { PieChart, Pie, Cell, Tooltip, ResponsiveContainer } from 'recharts';
import { Link, useNavigate } from 'react-router-dom';
import type { ReactNode } from 'react';
import { PieSkeleton } from './Skeleton';

export interface PieItem {
  label: string;
  value: number;
  to?: string; // deep-link to the filtered list when the slice/legend row is clicked
  color?: string;
}

const PALETTE = [
  '#6366f1', '#0ea5e9', '#22c55e', '#f59e0b', '#ef4444', '#a855f7',
  '#14b8a6', '#f97316', '#3b82f6', '#84cc16', '#e11d48', '#64748b',
];

// A donut chart + a clickable legend. Each slice and legend row deep-links into the
// matching filtered workspace list (when `to` is set). Reuses recharts (already a dep).
export function PieBreakdown({
  title,
  items,
  source,
  donut = true,
  loading,
}: {
  title?: string;
  items: PieItem[];
  source?: ReactNode;
  donut?: boolean;
  loading?: boolean;
}) {
  const navigate = useNavigate();
  if (loading) return <PieSkeleton />;
  const data = items.filter((i) => i.value > 0).map((i, idx) => ({ ...i, color: i.color ?? PALETTE[idx % PALETTE.length] }));
  const total = data.reduce((s, d) => s + d.value, 0);

  return (
    <div className="bg-white rounded-xl shadow p-5">
      {title && (
        <h3 className="text-sm font-semibold text-gray-700 mb-3 flex items-center justify-between gap-2">
          <span>{title}</span>
          {source}
        </h3>
      )}
      {data.length === 0 ? (
        <div className="py-8 text-center text-gray-400 text-sm">No data</div>
      ) : (
        <div className="flex items-center gap-4">
          <div style={{ width: 140, height: 140 }} className="shrink-0">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={data} dataKey="value" nameKey="label" innerRadius={donut ? 42 : 0} outerRadius={66} paddingAngle={1} isAnimationActive={false} stroke="none">
                  {data.map((d, i) => (
                    <Cell key={i} fill={d.color} cursor={d.to ? 'pointer' : 'default'} onClick={() => d.to && navigate(d.to)} />
                  ))}
                </Pie>
                <Tooltip formatter={(v) => `${Number(v).toLocaleString('en-IN')} (${total ? Math.round((Number(v) / total) * 100) : 0}%)`} contentStyle={{ borderRadius: 8, border: '1px solid #e5e7eb', fontSize: 12 }} />
              </PieChart>
            </ResponsiveContainer>
          </div>
          <ul className="flex-1 min-w-0 space-y-0.5 max-h-44 overflow-y-auto pr-1">
            {data.map((d, i) => {
              const row = (
                <div className="flex items-center justify-between gap-2 text-sm py-0.5">
                  <span className="flex items-center gap-2 truncate text-gray-700">
                    <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: d.color }} />
                    <span className="truncate">{d.label}</span>
                  </span>
                  <span className="font-semibold text-gray-900 tabular-nums shrink-0">
                    {d.value.toLocaleString('en-IN')}
                    <span className="text-gray-400 text-xs ml-1">{total ? Math.round((d.value / total) * 100) : 0}%</span>
                  </span>
                </div>
              );
              return d.to ? (
                <Link key={i} to={d.to} className="block rounded px-1 -mx-1 hover:bg-slate-50" title={`View ${d.label}`}>{row}</Link>
              ) : (
                <div key={i}>{row}</div>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

import { useNavigate } from 'react-router-dom';

// A ranked table — the tabular counterpart to a bar chart. Shows rank, label, value and
// an inline share bar + percentage, sorted as given. Rows can deep-link. Use when the
// exact numbers matter (and to satisfy the "a table view exists" accessibility rule).

export interface RankRow { label: string; value: number; to?: string }

export function RankedTable({ title, rows, valueLabel = 'Count', valueFormat = (n) => n.toLocaleString('en-IN'), max: maxRows = 10, color = '#6366f1', tag }: {
  title: string; rows: RankRow[]; valueLabel?: string; valueFormat?: (n: number) => string; max?: number; color?: string; tag?: React.ReactNode;
}) {
  const navigate = useNavigate();
  const shown = rows.slice(0, maxRows);
  const peak = Math.max(1, ...shown.map((r) => r.value));
  const total = rows.reduce((s, r) => s + r.value, 0) || 1;

  return (
    <div className="bg-white rounded-xl shadow p-5">
      <h3 className="text-sm font-semibold text-gray-700 mb-3 flex items-center gap-2">{title}{tag}</h3>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-[11px] uppercase tracking-wide text-gray-400">
            <th className="text-left font-medium pb-2 w-6">#</th>
            <th className="text-left font-medium pb-2">Name</th>
            <th className="text-right font-medium pb-2">{valueLabel}</th>
            <th className="text-right font-medium pb-2 w-14">Share</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr
              key={r.label + i}
              className={`border-t border-gray-50 ${r.to ? 'cursor-pointer hover:bg-gray-50' : ''}`}
              onClick={() => r.to && navigate(r.to)}
            >
              <td className="py-1.5 text-gray-400 tabular-nums">{i + 1}</td>
              <td className="py-1.5 pr-2">
                <div className="text-gray-700 truncate max-w-[180px]">{r.label}</div>
                <div className="h-1.5 rounded-full mt-1" style={{ width: `${Math.max(3, (r.value / peak) * 100)}%`, background: color, opacity: 0.85 }} />
              </td>
              <td className="py-1.5 text-right tabular-nums font-medium text-gray-800">{valueFormat(r.value)}</td>
              <td className="py-1.5 text-right tabular-nums text-gray-400 text-xs">{Math.round((r.value / total) * 100)}%</td>
            </tr>
          ))}
          {shown.length === 0 && <tr><td colSpan={4} className="py-6 text-center text-gray-400 text-sm">No data</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

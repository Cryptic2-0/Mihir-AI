import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';

// A compact matrix heatmap: rows × columns of a single measure, each cell shaded on a
// sequential ramp (light→dark within one hue). Cells can be clickable (deep-link) and
// show a hover tooltip. Generic over the row/column labels — the caller pivots its data
// into `cells`. Follows the dataviz rule: sequential = one hue, magnitude by lightness.

export interface HeatCell { row: string; col: string; value: number; to?: string }

// Vivid multi-hue sequential (YlGnBu) to match the choropleth — colourful, magnitude-valid.
const RAMP = ['#edf8b1', '#c7e9b4', '#7fcdbb', '#41b6c4', '#1d91c0', '#225ea8'];
const NO_DATA = '#f8fafc';

export function Heatmap({ title, rows, cols, cells, valueFormat = (n) => n.toLocaleString('en-IN'), tag }: {
  title: string; rows: string[]; cols: string[]; cells: HeatCell[];
  valueFormat?: (n: number) => string; tag?: React.ReactNode;
}) {
  const navigate = useNavigate();
  const [hover, setHover] = useState<{ row: string; col: string; value: number } | null>(null);
  const map = useMemo(() => {
    const m = new Map<string, HeatCell>();
    for (const c of cells) m.set(`${c.row}||${c.col}`, c);
    return m;
  }, [cells]);
  const max = useMemo(() => Math.max(1, ...cells.map((c) => c.value)), [cells]);
  const fill = (v: number | undefined) => {
    if (!v || v <= 0) return NO_DATA;
    const t = Math.log1p(v) / Math.log1p(max);
    return RAMP[Math.min(RAMP.length - 1, Math.round(t * (RAMP.length - 1)))];
  };
  // Dark cells need light text for legibility.
  const ink = (v: number | undefined) => (v && Math.log1p(v) / Math.log1p(max) > 0.55 ? '#fff' : '#334155');

  return (
    <div className="bg-white rounded-xl shadow p-5 overflow-x-auto">
      <h3 className="text-sm font-semibold text-gray-700 mb-3 flex items-center gap-2">{title}{tag}</h3>
      <table className="border-separate" style={{ borderSpacing: 3 }}>
        <thead>
          <tr>
            <th className="text-left" />
            {cols.map((c) => <th key={c} className="text-[11px] font-medium text-gray-500 px-1 pb-1 text-center">{c}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r}>
              <td className="text-[11px] text-gray-600 pr-2 whitespace-nowrap max-w-[140px] truncate">{r}</td>
              {cols.map((c) => {
                const cell = map.get(`${r}||${c}`);
                const v = cell?.value;
                return (
                  <td key={c} className="p-0">
                    <div
                      className="w-14 h-9 rounded flex items-center justify-center text-[11px] font-medium tabular-nums"
                      style={{ background: fill(v), color: ink(v), cursor: cell?.to ? 'pointer' : 'default', transition: 'transform 100ms' }}
                      onMouseEnter={() => v != null && setHover({ row: r, col: c, value: v })}
                      onMouseLeave={() => setHover(null)}
                      onClick={() => cell?.to && navigate(cell.to)}
                    >
                      {v ? (v >= 1000 ? `${Math.round(v / 100) / 10}k` : v) : ''}
                    </div>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex items-center gap-2 mt-3 text-[11px] text-gray-500">
        <span>Fewer</span>
        <div className="flex rounded overflow-hidden">{RAMP.map((c) => <span key={c} className="w-6 h-3" style={{ background: c }} />)}</div>
        <span>More</span>
        {hover && <span className="ml-auto text-gray-600 font-medium">{hover.row} · {hover.col}: {valueFormat(hover.value)}</span>}
      </div>
    </div>
  );
}

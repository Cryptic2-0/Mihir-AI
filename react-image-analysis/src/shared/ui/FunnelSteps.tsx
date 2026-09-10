import { useState } from 'react';
import { useNavigate } from 'react-router-dom';

// A clean, colourful funnel: one centred bar per stage, width ∝ value, so the stack
// forms a funnel silhouette. Each stage carries its own colour (categorical — stages are
// identities, not a magnitude ramp). Name sits in the left gutter, value + share in the
// right gutter (always legible, regardless of bar width), and bars deep-link on click.

export interface FunnelStep { label: string; value: number; color?: string; to?: string }

const FALLBACK = ['#6366f1', '#0ea5e9', '#f59e0b', '#22c55e', '#ec4899', '#8b5cf6'];

export function FunnelSteps({ title, steps, valueLabel, valueFormat = (n) => n.toLocaleString('en-IN'), tag }: {
  title: string; steps: FunnelStep[]; valueLabel?: string; valueFormat?: (n: number) => string; tag?: React.ReactNode;
}) {
  const navigate = useNavigate();
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...steps.map((s) => s.value));
  const total = steps.reduce((a, s) => a + s.value, 0) || 1;

  return (
    <div className="bg-white rounded-xl shadow p-5">
      <h3 className="text-sm font-semibold text-gray-700 mb-4 flex items-center gap-2">{title}{tag}</h3>
      <div className="space-y-2.5">
        {steps.map((s, i) => {
          const w = Math.max(6, (s.value / max) * 100);
          const pct = Math.round((s.value / total) * 100);
          const color = s.color ?? FALLBACK[i % FALLBACK.length];
          const clickable = !!s.to;
          return (
            <div key={s.label + i} className="flex items-center gap-3">
              <div className="w-24 shrink-0 text-xs font-medium text-gray-600 text-right truncate">{s.label}</div>
              <div className="flex-1 flex justify-center">
                <div
                  className="h-9 rounded-lg flex items-center justify-center transition-all"
                  style={{
                    width: `${w}%`,
                    background: `linear-gradient(180deg, ${color} 0%, ${shade(color, -12)} 100%)`,
                    boxShadow: hover === i ? `0 4px 12px ${color}55` : `0 1px 2px ${color}33`,
                    transform: hover === i ? 'scaleY(1.06)' : 'none',
                    cursor: clickable ? 'pointer' : 'default',
                  }}
                  onMouseEnter={() => setHover(i)}
                  onMouseLeave={() => setHover(null)}
                  onClick={() => s.to && navigate(s.to)}
                  title={`${s.label}: ${valueFormat(s.value)}`}
                >
                  {w > 22 && <span className="text-white text-xs font-semibold tabular-nums drop-shadow-sm">{valueFormat(s.value)}</span>}
                </div>
              </div>
              <div className="w-20 shrink-0 text-right">
                {w <= 22 && <span className="text-xs font-semibold text-gray-700 tabular-nums">{valueFormat(s.value)}</span>}
                <span className={`text-xs tabular-nums ${w <= 22 ? 'text-gray-400 ml-1' : 'text-gray-500'}`}>{pct}%</span>
              </div>
            </div>
          );
        })}
      </div>
      {valueLabel && <div className="mt-3 text-[11px] text-gray-400">{valueLabel} · click a stage to filter</div>}
    </div>
  );
}

// Darken/lighten a #rrggbb hex by pct (−100..100) for the subtle vertical gradient.
function shade(hex: string, pct: number): string {
  const n = parseInt(hex.slice(1), 16);
  const f = (c: number) => Math.max(0, Math.min(255, Math.round(c + (c * pct) / 100)));
  const r = f((n >> 16) & 255), g = f((n >> 8) & 255), b = f(n & 255);
  return `#${((r << 16) | (g << 8) | b).toString(16).padStart(6, '0')}`;
}

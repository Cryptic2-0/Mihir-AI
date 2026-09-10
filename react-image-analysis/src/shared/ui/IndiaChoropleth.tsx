import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import india from './geo/india-states.geo.json';

// A lightweight India state choropleth: states shaded by a single metric (sequential
// indigo ramp, light→dark), with a hover tooltip and optional click-to-filter. No map
// library — the bundled GeoJSON is projected to SVG with a plain equirectangular
// projection (aspect-corrected by the mid-latitude), which is plenty for a schematic
// national view. Data is matched to the map by normalised state name.

type Ring = number[][];
interface Feature { properties: { st_nm: string }; geometry: { type: 'Polygon' | 'MultiPolygon'; coordinates: Ring[] | Ring[][] } }
const FEATURES = (india as { features: Feature[] }).features;

// Vivid multi-hue sequential (YlGnBu: pale yellow → green → teal → deep blue). Colourful
// but still a valid magnitude ramp (monotonic lightness, CVD-safe). Index chosen on a log
// scale so the heavily right-skewed counts (one big state, a long tail) spread across it.
const RAMP = ['#edf8b1', '#c7e9b4', '#7fcdbb', '#41b6c4', '#1d91c0', '#225ea8'];
const NO_DATA = '#eef1f5';

// Normalise a state name for matching (lowercase, alpha-only) + a couple of aliases for
// the CRM's spellings ("Telengana", "Orissa") that differ from the map's.
const ALIAS: Record<string, string> = { telengana: 'telangana', orissa: 'odisha', pondicherry: 'puducherry', uttaranchal: 'uttarakhand' };
const norm = (s: string) => { const k = (s || '').toLowerCase().replace(/[^a-z]/g, ''); return ALIAS[k] ?? k; };

export interface ChoroValue { name: string; value: number; to?: string }

// Project [lon,lat] → SVG space. Bounds + scale are computed once from the geometry.
function useProjection(width: number) {
  return useMemo(() => {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    const eachPt = (f: Feature, fn: (lon: number, lat: number) => void) => {
      const polys = f.geometry.type === 'Polygon' ? [f.geometry.coordinates as Ring[]] : (f.geometry.coordinates as Ring[][]);
      for (const poly of polys) for (const ring of poly) for (const [lon, lat] of ring) fn(lon, lat);
    };
    for (const f of FEATURES) eachPt(f, (lon, lat) => { minX = Math.min(minX, lon); maxX = Math.max(maxX, lon); minY = Math.min(minY, lat); maxY = Math.max(maxY, lat); });
    const midLat = ((minY + maxY) / 2) * (Math.PI / 180);
    const aspect = ((maxX - minX) * Math.cos(midLat)) / (maxY - minY);
    const height = width / aspect;
    const project = (lon: number, lat: number): [number, number] => [
      ((lon - minX) / (maxX - minX)) * width,
      ((maxY - lat) / (maxY - minY)) * height,
    ];
    const pathFor = (f: Feature) => {
      const polys = f.geometry.type === 'Polygon' ? [f.geometry.coordinates as Ring[]] : (f.geometry.coordinates as Ring[][]);
      let d = '';
      for (const poly of polys) for (const ring of poly) {
        d += ring.map(([lon, lat], i) => { const [x, y] = project(lon, lat); return `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`; }).join('') + 'Z';
      }
      return d;
    };
    return { height, pathFor };
  }, [width]);
}

export function IndiaChoropleth({ title, values, valueFormat = (n: number) => n.toLocaleString('en-IN'), tag }: {
  title: string; values: ChoroValue[]; valueFormat?: (n: number) => string; tag?: React.ReactNode;
}) {
  const navigate = useNavigate();
  const W = 520;
  const { height, pathFor } = useProjection(W);
  const [hover, setHover] = useState<{ name: string; value: number | null; x: number; y: number } | null>(null);

  const byName = useMemo(() => {
    const m = new Map<string, ChoroValue>();
    for (const v of values) m.set(norm(v.name), v);
    return m;
  }, [values]);

  const max = useMemo(() => Math.max(1, ...values.map((v) => v.value)), [values]);
  // Log scale → ramp index (skew-friendly). 0 keeps the lightest tint.
  const fillFor = (val: number | undefined) => {
    if (!val || val <= 0) return NO_DATA;
    const t = Math.log1p(val) / Math.log1p(max); // 0..1
    return RAMP[Math.min(RAMP.length - 1, Math.max(0, Math.round(t * (RAMP.length - 1))))];
  };

  return (
    <div className="bg-white rounded-xl shadow p-5">
      <h3 className="text-sm font-semibold text-gray-700 mb-3 flex items-center gap-2">{title}{tag}</h3>
      <div className="relative">
        <svg viewBox={`0 0 ${W} ${height}`} className="w-full h-auto" style={{ maxHeight: 460 }} role="img" aria-label={title}>
          {FEATURES.map((f, i) => {
            const v = byName.get(norm(f.properties.st_nm));
            const clickable = !!v?.to;
            return (
              <path
                key={i}
                d={pathFor(f)}
                fill={fillFor(v?.value)}
                stroke="#ffffff"
                strokeWidth={0.6}
                cursor={clickable ? 'pointer' : 'default'}
                onMouseEnter={(e) => { const r = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect(); setHover({ name: f.properties.st_nm, value: v ? v.value : null, x: e.clientX - r.left, y: e.clientY - r.top }); }}
                onMouseMove={(e) => { const r = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect(); setHover((h) => h && { ...h, x: e.clientX - r.left, y: e.clientY - r.top }); }}
                onMouseLeave={() => setHover(null)}
                onClick={() => v?.to && navigate(v.to)}
                style={{ transition: 'fill 120ms' }}
              />
            );
          })}
        </svg>
        {hover && (
          <div className="pointer-events-none absolute z-10 rounded-md bg-gray-900 text-white text-xs px-2 py-1 shadow-lg"
            style={{ left: Math.min(hover.x + 12, W - 90), top: hover.y + 12 }}>
            <div className="font-medium">{hover.name}</div>
            <div className="text-gray-300">{hover.value == null ? 'No data' : valueFormat(hover.value)}</div>
          </div>
        )}
      </div>
      {/* Sequential legend: less → more */}
      <div className="flex items-center gap-2 mt-3 text-[11px] text-gray-500">
        <span>Less</span>
        <div className="flex rounded overflow-hidden">
          {RAMP.map((c) => <span key={c} className="w-6 h-3" style={{ background: c }} />)}
        </div>
        <span>More</span>
        <span className="ml-auto text-gray-400">click a state to filter</span>
      </div>
    </div>
  );
}

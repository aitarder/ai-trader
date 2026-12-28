import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

// Varias curvas superpuestas en SVG (comparar backtests, S7e). Cada serie tiene color Y trazo distinto (continuo,
// rayado, punteado…) para que no dependa solo del color; la leyenda va debajo y la cruceta enseña todas a la vez.

export interface Series {
  name: string;
  points: { t: number; v: number }[]; // ordenados por t
}

interface Props {
  series: Series[];
  height?: number;
  formatValue: (v: number) => string;
  formatTick: (v: number) => string;
  ariaLabel: string;
  reference?: number; // línea horizontal (p. ej. 100 = punto de partida)
}

const COLORS = ["var(--series-1)", "var(--series-2)", "#2f9e6f", "#d98a1c", "#8a5cd6", "#6b7280", "#3fa7c4", "#c56fa8"];
const DASHES = ["", "7 4", "2 3", "10 3 2 3", "5 2", "1 3", "12 4", "8 2 2 2 2 2"];
const M = { top: 12, right: 16, bottom: 26, left: 52 };

function ticks(lo: number, hi: number, n = 4): number[] {
  const span = hi - lo || Math.abs(hi) || 1;
  const raw = span / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(Math.round(v / step) * step);
  return out;
}

const day = (t: number) => new Date(t).toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "2-digit" });

function nearestIndex(points: { t: number }[], t: number): number {
  let lo = 0;
  let hi = points.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if ((points[mid] as { t: number }).t < t) lo = mid;
    else hi = mid;
  }
  return Math.abs((points[lo] as { t: number }).t - t) <= Math.abs((points[hi] as { t: number }).t - t) ? lo : hi;
}

export function MultiLineChart({ series, height = 280, formatValue, formatTick, ariaLabel, reference }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [hover, setHover] = useState<number | null>(null); // instante (ms) bajo la cruceta

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => e && setWidth(Math.max(300, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const geo = useMemo(() => {
    const all = series.flatMap((s) => s.points);
    const t0 = Math.min(...all.map((p) => p.t));
    const t1 = Math.max(...all.map((p) => p.t));
    let lo = Math.min(...all.map((p) => p.v), reference ?? Infinity);
    let hi = Math.max(...all.map((p) => p.v), reference ?? -Infinity);
    const pad = (hi - lo) * 0.08 || 1;
    lo -= pad;
    hi += pad;
    const iw = width - M.left - M.right;
    const ih = height - M.top - M.bottom;
    const x = (t: number) => M.left + (t1 === t0 ? iw / 2 : ((t - t0) / (t1 - t0)) * iw);
    const y = (v: number) => M.top + ((hi - v) / (hi - lo)) * ih;
    const times = [...new Set(all.map((p) => p.t))].sort((a, b) => a - b);
    return { t0, t1, x, y, yTicks: ticks(lo, hi), iw, ih, times };
  }, [series, width, height, reference]);

  if (series.every((s) => s.points.length === 0)) return null;

  const atPointer = (e: PointerEvent<SVGRectElement>) => {
    const rect = wrap.current?.getBoundingClientRect();
    if (!rect) return;
    const px = e.clientX - rect.left;
    const t = geo.t0 + ((px - M.left) / geo.iw) * (geo.t1 - geo.t0);
    setHover(geo.times[nearestIndex(geo.times.map((x) => ({ t: x })), t)] ?? null);
  };
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = hover === null ? geo.times.length - 1 : geo.times.indexOf(hover);
    const step = e.shiftKey ? 10 : 1;
    let next: number | null;
    if (e.key === "ArrowLeft") next = geo.times[Math.max(0, i - step)] ?? null;
    else if (e.key === "ArrowRight") next = geo.times[Math.min(geo.times.length - 1, i + step)] ?? null;
    else if (e.key === "Escape") next = null;
    else return;
    e.preventDefault();
    setHover(next);
  };

  const tipLeft = hover === null ? 0 : geo.x(hover);
  const xTicks = [geo.t0, geo.t0 + (geo.t1 - geo.t0) / 2, geo.t1];

  return (
    <div>
      <div className="chart" ref={wrap} tabIndex={0} role="img" aria-label={`${ariaLabel}. Flechas para recorrer las fechas.`} onKeyDown={onKey} onBlur={() => setHover(null)}>
        <svg height={height} viewBox={`0 0 ${width} ${height}`}>
          {geo.yTicks.map((v) => (
            <g key={v}>
              <line x1={M.left} x2={width - M.right} y1={geo.y(v)} y2={geo.y(v)} stroke="var(--hairline)" />
              <text x={M.left - 8} y={geo.y(v)} textAnchor="end" dominantBaseline="middle" fontSize="11" fill="var(--ink-3)">{formatTick(v)}</text>
            </g>
          ))}
          {reference !== undefined ? (
            <line x1={M.left} x2={width - M.right} y1={geo.y(reference)} y2={geo.y(reference)} stroke="var(--axis)" strokeDasharray="3 3" />
          ) : null}
          {xTicks.map((t, i) => (
            <text key={t} x={geo.x(t)} y={height - 8} textAnchor={i === 0 ? "start" : i === xTicks.length - 1 ? "end" : "middle"} fontSize="11" fill="var(--ink-3)">{day(t)}</text>
          ))}
          {series.map((s, i) => (
            <path
              key={s.name}
              d={s.points.map((p, k) => `${k ? "L" : "M"}${geo.x(p.t).toFixed(1)},${geo.y(p.v).toFixed(1)}`).join("")}
              fill="none"
              stroke={COLORS[i % COLORS.length]}
              strokeWidth={2}
              strokeDasharray={DASHES[i % DASHES.length] || undefined}
              strokeLinejoin="round"
            />
          ))}
          {hover !== null ? (
            <>
              <line x1={tipLeft} x2={tipLeft} y1={M.top} y2={M.top + geo.ih} stroke="var(--axis)" />
              {series.map((s, i) => {
                if (s.points.length === 0) return null;
                const p = s.points[nearestIndex(s.points, hover)] as { t: number; v: number };
                return <circle key={s.name} cx={geo.x(p.t)} cy={geo.y(p.v)} r={3.5} fill={COLORS[i % COLORS.length]} stroke="var(--surface)" strokeWidth={1.5} />;
              })}
            </>
          ) : null}
          <rect x={M.left} y={M.top} width={geo.iw} height={geo.ih} fill="transparent" onPointerMove={atPointer} onPointerLeave={() => setHover(null)} />
        </svg>
        {hover !== null ? (
          <div
            className="tooltip"
            style={{
              left: tipLeft > width - 240 ? undefined : tipLeft + 12,
              right: tipLeft > width - 240 ? width - tipLeft + 12 : undefined,
              top: 8,
            }}
          >
            <div className="t-date">{day(hover)}</div>
            {series.map((s, i) =>
              s.points.length === 0 ? null : (
                <div className="t-row" key={s.name}>
                  <span className="t-key" style={{ background: COLORS[i % COLORS.length] }} />
                  <span className="t-value">{formatValue((s.points[nearestIndex(s.points, hover)] as { v: number }).v)}</span>
                  <span className="t-name">{s.name}</span>
                </div>
              ),
            )}
          </div>
        ) : null}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 16, marginTop: 8, fontSize: 12.5, color: "var(--ink-2)" }}>
        {series.map((s, i) => (
          <span key={s.name} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <svg width="26" height="8" aria-hidden="true">
              <line x1="0" x2="26" y1="4" y2="4" stroke={COLORS[i % COLORS.length]} strokeWidth="2.5" strokeDasharray={DASHES[i % DASHES.length] || undefined} />
            </svg>
            {s.name}
          </span>
        ))}
      </div>
    </div>
  );
}

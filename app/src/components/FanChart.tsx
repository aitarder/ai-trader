import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import type { FanPoint } from "../lib/types";

// Abanico de Monte Carlo en SVG: banda p5–p95 (clara), banda p25–p75 (más intensa), mediana de 2 px,
// unos cuantos caminos simulados muy tenues y una línea de referencia (capital inicial o stop).
// Un solo eje; al pasar el ratón se leen los percentiles de ese paso.

interface Props {
  fan: FanPoint[];
  paths?: number[][];
  reference?: { value: number; label: string; tone?: "neutral" | "bad" };
  height?: number;
  formatValue: (v: number) => string;
  stepLabel: (step: number) => string;
  ariaLabel: string;
}

const M = { top: 14, right: 86, bottom: 28, left: 64 };

function ticks(min: number, max: number, count: number): number[] {
  if (min === max) return [min];
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const n = raw / mag;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
  const out: number[] = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step / 2; v += step) out.push(Math.round(v / step) * step);
  return out;
}

export function FanChart({ fan, paths = [], reference, height = 300, formatValue, stepLabel, ariaLabel }: Props) {
  const box = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(720);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => {
      if (e) setWidth(Math.max(320, e.contentRect.width));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [fan.length >= 2]);

  const geo = useMemo(() => {
    const values = fan.flatMap((p) => [p.p5, p.p95]);
    if (reference) values.push(reference.value);
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    const pad = (hi - lo) * 0.06 || Math.abs(hi) * 0.01 || 1;
    lo -= pad;
    hi += pad;
    const iw = width - M.left - M.right;
    const ih = height - M.top - M.bottom;
    const last = Math.max(1, fan.length - 1);
    const x = (i: number) => M.left + (i / last) * iw;
    const y = (v: number) => M.top + (1 - (v - lo) / (hi - lo)) * ih;
    const band = (a: keyof FanPoint, b: keyof FanPoint) =>
      fan.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p[a])}`).join("") +
      fan
        .map((p, i) => [p, i] as const)
        .reverse()
        .map(([p, i]) => `L${x(i)},${y(p[b])}`)
        .join("") +
      "Z";
    const lineOf = (vals: number[]) => vals.map((v, i) => `${i ? "L" : "M"}${x(i)},${y(v)}`).join("");
    return { lo, hi, x, y, iw, ih, band, lineOf, yTicks: ticks(lo, hi, 5) };
  }, [fan, reference, width, height]);

  if (fan.length < 2) return null;
  const { x, y } = geo;
  const step = Math.max(1, Math.round((fan.length - 1) / 6));
  const xTicks = fan.map((_, i) => i).filter((i) => i % step === 0 || i === fan.length - 1);
  const h = hover === null ? null : fan[hover];
  const end = fan[fan.length - 1]!;

  const onMove = (e: PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const i = Math.round(((e.clientX - r.left - M.left) / geo.iw) * (fan.length - 1));
    setHover(Math.min(fan.length - 1, Math.max(0, i)));
  };

  return (
    <div className="fan">
      <svg ref={box} className="chart" width="100%" height={height} role="img" aria-label={ariaLabel} onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
        <g>
          <g className="grid">
            {geo.yTicks.map((v) => (
              <g key={v}>
                <line x1={M.left} x2={M.left + geo.iw} y1={y(v)} y2={y(v)} />
                <text x={M.left - 8} y={y(v)} dy="0.32em" textAnchor="end" className="tick">
                  {formatValue(v)}
                </text>
              </g>
            ))}
          </g>
          {xTicks.map((i) => (
            <text key={i} x={x(i)} y={height - 8} textAnchor="middle" className="tick">
              {stepLabel(fan[i]!.paso)}
            </text>
          ))}
        </g>
        {paths.map((p, i) => (
          <path key={i} d={geo.lineOf(p)} fill="none" stroke="var(--series-1)" strokeOpacity={0.12} strokeWidth={1} />
        ))}
        <path d={geo.band("p95", "p5")} fill="var(--series-1)" fillOpacity={0.1} />
        <path d={geo.band("p75", "p25")} fill="var(--series-1)" fillOpacity={0.2} />
        <path d={geo.lineOf(fan.map((p) => p.p50))} fill="none" stroke="var(--series-1)" strokeWidth={2} />
        {reference ? (
          <g>
            <line
              x1={M.left}
              x2={M.left + geo.iw}
              y1={y(reference.value)}
              y2={y(reference.value)}
              stroke={reference.tone === "bad" ? "var(--series-2)" : "var(--ink-3)"}
              strokeDasharray="4 4"
            />
            <text x={M.left + geo.iw + 6} y={y(reference.value)} dy="0.32em" className="tick">
              {reference.label}
            </text>
          </g>
        ) : null}
        <text x={M.left + geo.iw + 6} y={y(end.p50)} dy="0.32em" className="end-label">
          {formatValue(end.p50)}
        </text>
        {h && hover !== null ? (
          <g pointerEvents="none">
            <line x1={x(hover)} x2={x(hover)} y1={M.top} y2={M.top + geo.ih} stroke="var(--axis)" />
            <circle cx={x(hover)} cy={y(h.p50)} r={4} fill="var(--series-1)" stroke="var(--surface)" strokeWidth={2} />
          </g>
        ) : null}
      </svg>
      {h ? (
        <div className="fan-tip" style={{ left: Math.min(x(hover!) + 12, width - 190) }}>
          <strong>{stepLabel(h.paso)}</strong>
          <span>Pesimista (p5) {formatValue(h.p5)}</span>
          <span>p25 {formatValue(h.p25)}</span>
          <span>Mediana {formatValue(h.p50)}</span>
          <span>p75 {formatValue(h.p75)}</span>
          <span>Optimista (p95) {formatValue(h.p95)}</span>
        </div>
      ) : null}
      <div className="legend">
        <span>
          <i className="sw" style={{ background: "var(--series-1)", height: 2 }} /> Mediana
        </span>
        <span>
          <i className="sw" style={{ background: "var(--series-1)", opacity: 0.35 }} /> 50 % central (p25–p75)
        </span>
        <span>
          <i className="sw" style={{ background: "var(--series-1)", opacity: 0.15 }} /> 90 % (p5–p95)
        </span>
        {paths.length ? <span className="muted">Líneas finas: {paths.length} simulaciones de ejemplo</span> : null}
      </div>
    </div>
  );
}

/** Histograma simple (una serie) con una línea de referencia opcional. */
export function Histogram({
  bins,
  reference,
  formatValue,
  ariaLabel,
  height = 180,
}: {
  bins: { desde: number; hasta: number; n: number }[];
  reference?: { value: number; label: string };
  formatValue: (v: number) => string;
  ariaLabel: string;
  height?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  if (!bins.length) return null;
  const W = 600;
  const m = { l: 8, r: 8, t: 10, b: 24 };
  const max = Math.max(...bins.map((b) => b.n), 1);
  const lo = bins[0]!.desde;
  const hi = bins[bins.length - 1]!.hasta;
  const x = (v: number) => m.l + ((v - lo) / (hi - lo || 1)) * (W - m.l - m.r);
  const bw = (W - m.l - m.r) / bins.length;
  const total = bins.reduce((s, b) => s + b.n, 0);
  const hb = hover === null ? null : bins[hover];
  return (
    <div className="fan">
      <svg viewBox={`0 0 ${W} ${height}`} width="100%" height={height} preserveAspectRatio="none" role="img" aria-label={ariaLabel} onPointerLeave={() => setHover(null)}>
        {bins.map((b, i) => {
          const h = (b.n / max) * (height - m.t - m.b);
          const below = reference ? b.hasta <= reference.value : false;
          return (
            <g key={i} onPointerEnter={() => setHover(i)}>
              <rect x={m.l + i * bw} y={m.t} width={bw} height={height - m.t - m.b} fill="transparent" />
              <rect
                x={m.l + i * bw + 1}
                y={height - m.b - h}
                width={Math.max(1, bw - 2)}
                height={h}
                rx={2}
                fill={below ? "var(--series-2)" : "var(--series-1)"}
                opacity={hover === null || hover === i ? 1 : 0.55}
              />
            </g>
          );
        })}
        {reference ? <line x1={x(reference.value)} x2={x(reference.value)} y1={m.t} y2={height - m.b} stroke="var(--ink-3)" strokeDasharray="4 4" /> : null}
        <line x1={m.l} x2={W - m.r} y1={height - m.b} y2={height - m.b} stroke="var(--axis)" />
      </svg>
      <div className="hist-axis">
        <span>{formatValue(lo)}</span>
        {hb ? (
          <span>
            {formatValue(hb.desde)} – {formatValue(hb.hasta)}: <strong>{((hb.n / total) * 100).toFixed(1)} %</strong> de las simulaciones
          </span>
        ) : reference ? (
          <span className="muted">Rojo: termina por debajo de {reference.label.toLowerCase()}</span>
        ) : null}
        <span>{formatValue(hi)}</span>
      </div>
    </div>
  );
}

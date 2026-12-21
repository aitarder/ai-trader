import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

// Gráfico de línea (una sola serie, un solo eje) dibujado en SVG, sin librerías:
// línea de 2 px, lavado del 10 %, rejilla fina, cruceta que salta al punto más cercano y tooltip.
// También se maneja con el teclado (flechas, Inicio, Fin) para leer cada valor.

export interface Point {
  t: number; // milisegundos
  v: number;
}

interface Props {
  points: Point[];
  label: string; // nombre de la serie (tooltip y lectores de pantalla)
  color: string; // variable CSS de la serie
  height?: number;
  formatValue: (v: number) => string;
  formatTick: (v: number) => string;
  /** "zero": el área sale de 0 (drawdown, siempre ≤ 0). "range": se ajusta al rango de los datos. */
  baseline?: "zero" | "range";
  reference?: { value: number; label: string };
}

const M = { top: 12, right: 72, bottom: 26, left: 56 };

function niceStep(span: number, count: number): number {
  const raw = span / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const nice = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  return nice * mag;
}

function niceTicks(min: number, max: number, count: number): number[] {
  if (min === max) {
    const pad = Math.abs(min) * 0.01 || 1;
    min -= pad;
    max += pad;
  }
  const step = niceStep(max - min, count);
  const start = Math.floor(min / step) * step;
  const end = Math.ceil(max / step) * step;
  const ticks: number[] = [];
  for (let v = start; v <= end + step / 2; v += step) ticks.push(Math.round(v / step) * step);
  return ticks;
}

function timeTicks(t0: number, t1: number, n: number): number[] {
  if (t1 <= t0) return [t0];
  return Array.from({ length: n }, (_, i) => t0 + ((t1 - t0) * i) / (n - 1));
}

function formatTime(t: number, span: number): string {
  const d = new Date(t);
  if (span < 2 * 86_400_000) return d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
  if (span > 400 * 86_400_000) return d.toLocaleDateString("es-ES", { month: "short", year: "2-digit" });
  return d.toLocaleDateString("es-ES", { day: "numeric", month: "short" });
}

function formatFull(t: number): string {
  return new Date(t).toLocaleString("es-ES", {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function LineChart({
  points,
  label,
  color,
  height = 260,
  formatValue,
  formatTick,
  baseline = "range",
  reference,
}: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [hover, setHover] = useState<number | null>(null);
  const gradId = useId().replace(/:/g, "");

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.max(280, Math.round(entry.contentRect.width)));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const geo = useMemo(() => {
    const iw = width - M.left - M.right;
    const ih = height - M.top - M.bottom;
    const t0 = points[0]?.t ?? 0;
    const t1 = points[points.length - 1]?.t ?? 1;
    let lo = Math.min(...points.map((p) => p.v));
    let hi = Math.max(...points.map((p) => p.v));
    if (reference) {
      lo = Math.min(lo, reference.value);
      hi = Math.max(hi, reference.value);
    }
    if (baseline === "zero") {
      hi = Math.max(0, hi);
      lo = Math.min(0, lo);
    } else {
      const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.01 || 1;
      lo -= pad;
      hi += pad;
    }
    const yTicks = niceTicks(lo, hi, 4).filter((v) => v >= lo - 1e-9 && v <= hi + 1e-9);
    const yMin = baseline === "zero" ? Math.min(lo, yTicks[0] ?? lo) : lo;
    const yMax = baseline === "zero" ? 0 : hi;
    const x = (t: number) => M.left + (t1 === t0 ? iw / 2 : ((t - t0) / (t1 - t0)) * iw);
    const y = (v: number) => M.top + (yMax === yMin ? ih / 2 : ((yMax - v) / (yMax - yMin)) * ih);
    const line = points.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
    const floor = baseline === "zero" ? y(0) : M.top + ih;
    const first = points[0];
    const last = points[points.length - 1];
    const area =
      first && last ? `${line}L${x(last.t).toFixed(1)},${floor}L${x(first.t).toFixed(1)},${floor}Z` : "";
    return {
      iw,
      ih,
      x,
      y,
      line,
      area,
      yTicks: yTicks.filter((v) => v >= yMin - 1e-9 && v <= yMax + 1e-9),
      xTicks: timeTicks(t0, t1, width < 560 ? 3 : 5),
      span: t1 - t0,
    };
  }, [points, width, height, baseline, reference]);

  const nearest = (clientX: number) => {
    const rect = wrap.current?.getBoundingClientRect();
    if (!rect || points.length === 0) return null;
    const px = clientX - rect.left;
    let best = 0;
    let bestD = Infinity;
    // los puntos vienen ordenados: búsqueda binaria
    let lo = 0;
    let hi = points.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (geo.x((points[mid] as Point).t) < px) lo = mid;
      else hi = mid;
    }
    for (const i of [lo, hi]) {
      const d = Math.abs(geo.x((points[i] as Point).t) - px);
      if (d < bestD) {
        bestD = d;
        best = i;
      }
    }
    return best;
  };

  const onMove = (e: PointerEvent<SVGRectElement>) => setHover(nearest(e.clientX));

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (points.length === 0) return;
    const cur = hover ?? points.length - 1;
    const step = e.shiftKey ? 10 : 1;
    let next: number | null = null;
    if (e.key === "ArrowLeft") next = Math.max(0, cur - step);
    else if (e.key === "ArrowRight") next = Math.min(points.length - 1, cur + step);
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = points.length - 1;
    else if (e.key === "Escape") next = null;
    else return;
    e.preventDefault();
    setHover(next);
  };

  if (points.length === 0) return null;
  const last = points[points.length - 1] as Point;
  const hp = hover === null ? null : (points[hover] ?? null);
  const tipLeft = hp ? geo.x(hp.t) : 0;
  const tipOnLeft = tipLeft > width - 200;

  return (
    <div
      className="chart"
      ref={wrap}
      tabIndex={0}
      role="img"
      aria-label={`${label}: último valor ${formatValue(last.v)}. Usa las flechas para recorrer los puntos.`}
      onKeyDown={onKey}
      onBlur={() => setHover(null)}
    >
      <svg height={height} viewBox={`0 0 ${width} ${height}`}>
        <defs>
          <linearGradient id={gradId} x1="0" x2="0" y1={baseline === "zero" ? "1" : "0"} y2={baseline === "zero" ? "0" : "1"}>
            <stop offset="0%" stopColor={color} stopOpacity={0.14} />
            <stop offset="100%" stopColor={color} stopOpacity={0.02} />
          </linearGradient>
        </defs>
        <g className="grid">
          {geo.yTicks.map((v) => (
            <line key={v} x1={M.left} x2={M.left + geo.iw} y1={geo.y(v)} y2={geo.y(v)} />
          ))}
        </g>
        {geo.yTicks.map((v) => (
          <text key={v} className="tick" x={M.left - 10} y={geo.y(v)} dy="0.32em" textAnchor="end">
            {formatTick(v)}
          </text>
        ))}
        {geo.xTicks.map((t, i) => (
          <text
            key={t}
            className="tick"
            x={geo.x(t)}
            y={height - 6}
            textAnchor={i === 0 ? "start" : i === geo.xTicks.length - 1 ? "end" : "middle"}
          >
            {formatTime(t, geo.span)}
          </text>
        ))}
        {reference ? (
          <g>
            <line
              className="baseline"
              x1={M.left}
              x2={M.left + geo.iw}
              y1={geo.y(reference.value)}
              y2={geo.y(reference.value)}
            />
            <text className="tick" x={M.left + 6} y={geo.y(reference.value) - 6}>
              {reference.label}
            </text>
          </g>
        ) : null}
        {baseline === "zero" ? (
          <line className="baseline" x1={M.left} x2={M.left + geo.iw} y1={geo.y(0)} y2={geo.y(0)} />
        ) : null}
        <path d={geo.area} fill={`url(#${gradId})`} />
        <path className="chart-line" pathLength={1} d={geo.line} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {/* valor final, rotulado una sola vez */}
        <circle cx={geo.x(last.t)} cy={geo.y(last.v)} r={4} fill={color} stroke="var(--surface)" strokeWidth={2} />
        <text className="end-label" x={geo.x(last.t) + 10} y={geo.y(last.v)} dy="0.32em">
          {formatTick(last.v)}
        </text>
        {hp ? (
          <g>
            <line className="crosshair" x1={geo.x(hp.t)} x2={geo.x(hp.t)} y1={M.top} y2={M.top + geo.ih} />
            <circle cx={geo.x(hp.t)} cy={geo.y(hp.v)} r={4.5} fill={color} stroke="var(--surface)" strokeWidth={2} />
          </g>
        ) : null}
        <rect
          x={M.left}
          y={0}
          width={geo.iw}
          height={height}
          fill="transparent"
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        />
      </svg>
      {hp ? (
        <div
          className="tooltip"
          style={{
            left: tipOnLeft ? undefined : tipLeft + 12,
            right: tipOnLeft ? width - tipLeft + 12 : undefined,
            top: Math.max(0, geo.y(hp.v) - 52),
          }}
        >
          <div className="t-date">{formatFull(hp.t)}</div>
          <div className="t-row">
            <span className="t-key" style={{ background: color }} />
            <span className="t-value">{formatValue(hp.v)}</span>
            <span className="t-name">{label}</span>
          </div>
        </div>
      ) : null}
    </div>
  );
}

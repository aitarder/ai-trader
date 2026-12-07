import { useEffect, useRef, useState } from "react";

// Columnas con signo alrededor de 0 (p. ej. resultado neto por mes). Positivo y negativo con los dos polos de la
// paleta divergente (azul / rojo); cada columna es su propio objetivo de hover y de foco con teclado.

export interface Bar {
  key: string;
  label: string; // eje X
  value: number;
  detail?: string; // segunda línea del tooltip
}

interface Props {
  bars: Bar[];
  height?: number;
  formatValue: (v: number) => string;
  formatTick: (v: number) => string;
  ariaLabel: string;
}

const M = { top: 12, right: 12, bottom: 26, left: 56 };

function ticks(lo: number, hi: number): number[] {
  const span = hi - lo || Math.abs(hi) || 1;
  const raw = span / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const n = raw / mag;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * mag;
  const out: number[] = [];
  for (let v = Math.floor(lo / step) * step; v <= hi + step / 2; v += step) out.push(Math.round(v / step) * step);
  return out;
}

/** Columna con esquinas de 4 px en el extremo de datos y recta en la línea de base. */
function barPath(x: number, w: number, y0: number, y1: number): string {
  const h = Math.abs(y1 - y0);
  const r = Math.min(4, w / 2, h);
  if (h < 0.5) return "";
  if (y1 < y0) {
    // hacia arriba
    return `M${x},${y0}V${y1 + r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 + r}V${y0}Z`;
  }
  return `M${x},${y0}V${y1 - r}Q${x},${y1} ${x + r},${y1}H${x + w - r}Q${x + w},${y1} ${x + w},${y1 - r}V${y0}Z`;
}

export function BarChart({ bars, height = 220, formatValue, formatTick, ariaLabel }: Props) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => e && setWidth(Math.max(260, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  if (bars.length === 0) return null;
  const values = bars.map((b) => b.value);
  const t = ticks(Math.min(0, ...values), Math.max(0, ...values));
  const lo = t[0] ?? 0;
  const hi = t[t.length - 1] ?? 1;
  const iw = width - M.left - M.right;
  const ih = height - M.top - M.bottom;
  const y = (v: number) => M.top + ((hi - v) / (hi - lo || 1)) * ih;
  const band = iw / bars.length;
  const bw = Math.min(24, Math.max(4, band * 0.6));
  const x = (i: number) => M.left + band * i + (band - bw) / 2;
  const every = Math.max(1, Math.ceil(bars.length / Math.floor(iw / 56)));
  const hb = hover === null ? null : bars[hover];

  return (
    <div className="chart" ref={wrap} role="group" aria-label={ariaLabel}>
      <svg height={height} viewBox={`0 0 ${width} ${height}`}>
        <g className="grid">
          {t.map((v) => (
            <line key={v} x1={M.left} x2={M.left + iw} y1={y(v)} y2={y(v)} />
          ))}
        </g>
        {t.map((v) => (
          <text key={v} className="tick" x={M.left - 10} y={y(v)} dy="0.32em" textAnchor="end">
            {formatTick(v)}
          </text>
        ))}
        <line className="baseline" x1={M.left} x2={M.left + iw} y1={y(0)} y2={y(0)} />
        {bars.map((b, i) => (
          <g key={b.key}>
            <path
              d={barPath(x(i), bw, y(0), y(b.value))}
              fill={b.value >= 0 ? "var(--series-1)" : "var(--series-2)"}
              opacity={hover === null || hover === i ? 1 : 0.55}
            />
            {/* objetivo de hover y foco: toda la franja, más grande que la columna */}
            <rect
              x={M.left + band * i}
              y={M.top}
              width={band}
              height={ih}
              fill="transparent"
              tabIndex={0}
              aria-label={`${b.label}: ${formatValue(b.value)}`}
              onPointerEnter={() => setHover(i)}
              onPointerLeave={() => setHover(null)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
            />
            {i % every === 0 ? (
              <text className="tick" x={x(i) + bw / 2} y={height - 6} textAnchor="middle">
                {b.label}
              </text>
            ) : null}
          </g>
        ))}
      </svg>
      {hb && hover !== null ? (
        <div
          className="tooltip"
          style={{
            left: Math.min(width - 190, Math.max(0, x(hover) + bw / 2 - 80)),
            top: Math.max(0, Math.min(y(hb.value), y(0)) - 58),
          }}
        >
          <div className="t-date">{hb.label}</div>
          <div className="t-row">
            <span className="t-key" style={{ background: hb.value >= 0 ? "var(--series-1)" : "var(--series-2)" }} />
            <span className="t-value">{formatValue(hb.value)}</span>
            {hb.detail ? <span className="t-name">{hb.detail}</span> : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

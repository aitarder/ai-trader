// Indicadores de las estrategias, calculados con sus parámetros (de /estrategias) para dibujarlos sobre las velas.
// Mismas fórmulas que strategies/ (media simple, canal de Donchian de las N velas ANTERIORES, Bollinger con
// desviación típica poblacional, RSI de Wilder). Cada serie tiene un valor por vela; null mientras no hay datos.

export type Series = (number | null)[];

export function sma(values: number[], n: number): Series {
  const out: Series = [];
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i]!;
    if (i >= n) sum -= values[i - n]!;
    out.push(i >= n - 1 ? sum / n : null);
  }
  return out;
}

/** Máximo y mínimo de las ``n`` velas anteriores (sin la actual: así la ruptura se puede ver). */
export function donchian(high: number[], low: number[], n: number): { upper: Series; lower: Series } {
  const upper: Series = [];
  const lower: Series = [];
  for (let i = 0; i < high.length; i++) {
    if (i < n) {
      upper.push(null);
      lower.push(null);
      continue;
    }
    let hi = -Infinity;
    let lo = Infinity;
    for (let k = i - n; k < i; k++) {
      hi = Math.max(hi, high[k]!);
      lo = Math.min(lo, low[k]!);
    }
    upper.push(hi);
    lower.push(lo);
  }
  return { upper, lower };
}

export function bollinger(values: number[], n: number, k: number): { mid: Series; upper: Series; lower: Series } {
  const mid = sma(values, n);
  const upper: Series = [];
  const lower: Series = [];
  for (let i = 0; i < values.length; i++) {
    const m = mid[i];
    if (m === null || m === undefined) {
      upper.push(null);
      lower.push(null);
      continue;
    }
    let v = 0;
    for (let j = i - n + 1; j <= i; j++) v += (values[j]! - m) ** 2;
    const sd = Math.sqrt(v / n);
    upper.push(m + k * sd);
    lower.push(m - k * sd);
  }
  return { mid, upper, lower };
}

const rsiValue = (gain: number, loss: number) => (gain === 0 && loss === 0 ? 50 : loss === 0 ? 100 : 100 - 100 / (1 + gain / loss));

export function rsi(values: number[], n: number): Series {
  const out: Series = [null];
  let gain = 0;
  let loss = 0;
  for (let i = 1; i < values.length; i++) {
    const ch = values[i]! - values[i - 1]!;
    const g = Math.max(0, ch);
    const l = Math.max(0, -ch);
    if (i <= n) {
      gain += g / n;
      loss += l / n;
      out.push(i === n ? rsiValue(gain, loss) : null);
    } else {
      gain = (gain * (n - 1) + g) / n;
      loss = (loss * (n - 1) + l) / n;
      out.push(rsiValue(gain, loss));
    }
  }
  return out;
}

export function num(params: Record<string, unknown> | undefined, key: string, fallback: number): number {
  const v = params?.[key];
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? v : fallback;
}

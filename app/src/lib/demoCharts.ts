import type { Asset, AssetMonteCarlo, Candle, CandleData, FanPoint, SavedRun, TradesMonteCarlo } from "./types";

// Datos FICTICIOS para Gráficos, Monte Carlo y los backtests guardados en modo demostración.
// Misma forma que la API; generados con semilla para que no cambien entre recargas.

function rng(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function gauss(r: () => number): number {
  return Math.sqrt(-2 * Math.log(r() || 1e-9)) * Math.cos(2 * Math.PI * r());
}

const DAY_S = 86_400;

const ASSETS: (Asset & { start: number; vol: number; drift: number; seed: number })[] = [
  { simbolo: "SPY", clase: "etf", abierta: true, start: 470, vol: 0.009, drift: 0.0005, seed: 1 },
  { simbolo: "QQQ", clase: "etf", abierta: true, start: 410, vol: 0.012, drift: 0.0006, seed: 2 },
  { simbolo: "GLD", clase: "etf", abierta: false, start: 185, vol: 0.008, drift: 0.0004, seed: 3 },
  { simbolo: "AAPL", clase: "equity", abierta: false, start: 175, vol: 0.015, drift: 0.0004, seed: 4 },
  { simbolo: "BTC", clase: "crypto", abierta: true, start: 61_000, vol: 0.028, drift: 0.0011, seed: 5 },
];

export function demoAssets(): { activos: Asset[] } {
  return { activos: ASSETS.map(({ simbolo, clase, abierta }) => ({ simbolo, clase, abierta })) };
}

function bars(symbol: string, now: number): Candle[] {
  const a = ASSETS.find((x) => x.simbolo === symbol) ?? ASSETS[0]!;
  const r = rng(a.seed * 97);
  const n = 260;
  const today = Math.floor(now / 1000 / DAY_S) * DAY_S;
  const out: Candle[] = [];
  let close = a.start;
  for (let i = 0; i < n; i++) {
    const regime = Math.sin(i / 38) * a.vol * 0.35;
    const open = close * (1 + gauss(r) * a.vol * 0.25);
    close = open * (1 + a.drift + regime + gauss(r) * a.vol);
    const high = Math.max(open, close) * (1 + Math.abs(gauss(r)) * a.vol * 0.5);
    const low = Math.min(open, close) * (1 - Math.abs(gauss(r)) * a.vol * 0.5);
    out.push({ t: today - (n - 1 - i) * DAY_S, o: open, h: high, l: low, c: close, v: Math.round((0.6 + r()) * 1e6) });
  }
  return out;
}

export function demoCandles(symbol: string, now: number): CandleData {
  const a = ASSETS.find((x) => x.simbolo === symbol) ?? ASSETS[0]!;
  const velas = bars(a.simbolo, now);
  const r = rng(a.seed * 31);
  const operaciones: CandleData["operaciones"] = [];
  const ejecuciones: CandleData["ejecuciones"] = [];
  const decisiones: CandleData["decisiones"] = [];
  const qty = a.clase === "crypto" ? 0.02 : 5;
  let i = 30;
  while (i < velas.length - 25) {
    const len = 6 + Math.floor(r() * 14);
    const inBar = velas[i]!;
    const outBar = velas[i + len]!;
    const stop = inBar.o * (1 - 0.04);
    ejecuciones.push({ t: inBar.t, cantidad: qty, precio: inBar.o, costes: inBar.o * qty * 0.0008 });
    ejecuciones.push({ t: outBar.t, cantidad: -qty, precio: outBar.o, costes: outBar.o * qty * 0.0008 });
    operaciones.push({
      direccion: "long",
      entrada: inBar.t,
      salida: outBar.t,
      precio_entrada: inBar.o,
      resultado_neto: (outBar.o - inBar.o) * qty - (inBar.o + outBar.o) * qty * 0.0008,
      stop_inicial: stop,
      tipo_stop: r() > 0.5 ? "trailing" : "fixed",
    });
    decisiones.push({
      t: velas[i - 1]!.t,
      direccion: "long",
      veredicto: r() > 0.75 ? "reduce" : "approve",
      probabilidad: 0.55 + r() * 0.15,
      motivo: "Votos a favor y Monte Carlo de acuerdo",
      votos: [
        { estrategia: "trend_v1", voto: "long", fuerza: 0.7 },
        { estrategia: "mean_reversion_v1", voto: r() > 0.5 ? "long" : "flat", fuerza: 0.4 },
        { estrategia: "momentum_v1", voto: "long", fuerza: 0.6 },
      ],
    });
    const gap = 8 + Math.floor(r() * 18);
    if (r() > 0.6 && i + len + 4 < velas.length) {
      decisiones.push({
        t: velas[i + len + 3]!.t,
        direccion: "long",
        veredicto: "block",
        probabilidad: 0.61,
        motivo: "Riesgo: límite de exposición por clase superado",
        votos: [
          { estrategia: "trend_v1", voto: "long", fuerza: 0.5 },
          { estrategia: "mean_reversion_v1", voto: "short", fuerza: 0.3 },
        ],
      });
    }
    i += len + gap;
  }
  let stop_actual: number | null = null;
  if (a.abierta) {
    const k = velas.length - 12;
    const bar = velas[k]!;
    ejecuciones.push({ t: bar.t, cantidad: qty, precio: bar.o, costes: bar.o * qty * 0.0008 });
    stop_actual = Math.max(...velas.slice(k).map((b) => b.c)) * 0.95;
  }
  return { simbolo: a.simbolo, clase: a.clase, velas, ejecuciones, operaciones, abierta: a.abierta, stop_actual, decisiones };
}

function quantile(sorted: number[], q: number): number {
  const pos = (sorted.length - 1) * q;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return sorted[lo]! + (sorted[hi]! - sorted[lo]!) * (pos - lo);
}

function fan(paths: number[][]): FanPoint[] {
  const steps = paths[0]?.length ?? 0;
  const out: FanPoint[] = [];
  for (let i = 0; i < steps; i++) {
    const col = paths.map((p) => p[i]!).sort((x, y) => x - y);
    out.push({ paso: i, p5: quantile(col, 0.05), p25: quantile(col, 0.25), p50: quantile(col, 0.5), p75: quantile(col, 0.75), p95: quantile(col, 0.95) });
  }
  return out;
}

function maxDrawdown(pnls: number[], capital: number): number {
  let eq = capital;
  let peak = capital;
  let dd = 0;
  for (const p of pnls) {
    eq += p;
    peak = Math.max(peak, eq);
    dd = Math.max(dd, (peak - eq) / peak);
  }
  return dd;
}

export function demoTradesMonteCarlo(future: number): TradesMonteCarlo {
  const r = rng(42);
  const pnls = Array.from({ length: 64 }, () => (r() < 0.54 ? 40 + r() * 160 : -(30 + r() * 120)));
  const capital = 10_000;
  const nSims = 2000;
  const paths: number[][] = [];
  const finals: number[] = [];
  const dds: number[] = [];
  for (let s = 0; s < nSims; s++) {
    let eq = capital;
    const path = [eq];
    for (let k = 0; k < future; k++) {
      eq += pnls[Math.floor(r() * pnls.length)]!;
      path.push(eq);
    }
    paths.push(path);
    finals.push(eq);
    const shuffled = [...pnls].sort(() => r() - 0.5);
    dds.push(maxDrawdown(shuffled, capital));
  }
  const sorted = [...finals].sort((x, y) => x - y);
  const ddSorted = [...dds].sort((x, y) => x - y);
  const lo = sorted[0]!;
  const hi = sorted[sorted.length - 1]!;
  const width = (hi - lo) / 30 || 1;
  const hist = Array.from({ length: 30 }, (_, i) => ({ desde: lo + i * width, hasta: lo + (i + 1) * width, n: 0 }));
  for (const v of finals) hist[Math.min(29, Math.floor((v - lo) / width))]!.n++;
  const limit = 0.15;
  return {
    operaciones: pnls.length,
    simulaciones: nSims,
    capital,
    futuras: future,
    abanico: fan(paths),
    caminos: paths.filter((_, i) => i % 50 === 0).slice(0, 40),
    final: {
      p5: quantile(sorted, 0.05),
      p25: quantile(sorted, 0.25),
      p50: quantile(sorted, 0.5),
      p75: quantile(sorted, 0.75),
      p95: quantile(sorted, 0.95),
      prob_perder: finals.filter((v) => v < capital).length / nSims,
    },
    histograma: hist,
    drawdown: {
      real: maxDrawdown(pnls, capital),
      media: dds.reduce((a, b) => a + b, 0) / dds.length,
      p50: quantile(ddSorted, 0.5),
      p90: quantile(ddSorted, 0.9),
      p95: quantile(ddSorted, 0.95),
      p99: quantile(ddSorted, 0.99),
      limite: limit,
      prob_superar_limite: dds.filter((d) => d > limit).length / dds.length,
      prob_ruina: 0,
    },
  };
}

export function demoAssetMonteCarlo(symbol: string, horizon: number, stop: number, direction: string, now: number): AssetMonteCarlo {
  const velas = bars(symbol, now);
  const rets = velas.slice(1).map((b, i) => b.c / velas[i]!.c - 1);
  const r = rng(7);
  const last = velas[velas.length - 1]!.c;
  const sign = direction === "short" ? -1 : 1;
  const stopPrice = last * (1 - sign * stop);
  const paths: number[][] = [];
  let wins = 0;
  let hits = 0;
  let total = 0;
  for (let s = 0; s < 2000; s++) {
    let p = last;
    let hit = false;
    const path = [p];
    for (let k = 0; k < horizon; k++) {
      p *= 1 + rets[Math.floor(r() * rets.length)]!;
      path.push(p);
      if (!hit && sign * (p - stopPrice) <= 0) hit = true;
    }
    paths.push(path);
    const result = hit ? -stop - 0.001 : sign * (p / last - 1) - 0.001;
    if (hit) hits++;
    if (result > 0) wins++;
    total += result;
  }
  return {
    simbolo: symbol,
    retornos: rets.length,
    ultimo: last,
    ultimo_t: velas[velas.length - 1]!.t,
    horizonte: horizon,
    stop: stopPrice,
    probabilidad: wins / 2000,
    resultado_medio: total / 2000,
    prob_stop: hits / 2000,
    simulaciones: 2000,
    abanico: fan(paths),
    caminos: paths.filter((_, i) => i % 66 === 0).slice(0, 30),
  };
}

export function demoRuns(now: number): { backtests: SavedRun[] } {
  return {
    backtests: [
      { nombre: "demo-2024-2026", fecha: new Date(now - 2 * 86_400_000).toISOString(), tamano: 812_000 },
      { nombre: "demo-solo-etf", fecha: new Date(now - 9 * 86_400_000).toISOString(), tamano: 344_000 },
    ],
  };
}

export const DEMO_REPORTS = [
  {
    nombre: "walk_forward_demo.md",
    texto: `# Validación walk-forward (DATOS FICTICIOS)

**Veredicto:** no apto todavía para dinero real.

- Ventanas: 8 (entrenar 2 años, probar 3 meses, purga de 5 días)
- Sharpe fuera de muestra: **0,74** (deflactado: **0,31**)
- Probabilidad de sobreajuste (CPCV): **38 %**
- Caída máxima fuera de muestra: **11,2 %**

## Por qué no apto
1. El Sharpe deflactado está por debajo de 0,5.
2. Dos ventanas seguidas con pérdidas en 2025.

Esto es solo un ejemplo de cómo se ven los informes.`,
  },
];

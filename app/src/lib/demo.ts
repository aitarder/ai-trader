import type {
  BacktestJob,
  BacktestRequest,
  Curve,
  CurvePoint,
  DecisionEntry,
  FillEntry,
  JournalEntry,
  Mode,
  NoteEntry,
  Position,
  Status,
  Strategy,
} from "./types";

// Modo demostración: respuestas FICTICIAS con la misma forma que la API, para enseñar la app sin motor.
// La app lo dice en todas las pantallas mientras está activo. Nada de esto sale del ordenador.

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

const DAY = 86_400_000;
const CAPITAL = 10_000;

function buildCurve(now: number): CurvePoint[] {
  const rand = rng(7);
  const points: CurvePoint[] = [];
  let equity = CAPITAL;
  let peak = equity;
  const start = now - 240 * DAY;
  for (let i = 0; i <= 240; i++) {
    const shock = (rand() - 0.47) * 0.016 + (i > 120 && i < 150 ? -0.0026 : 0);
    equity *= 1 + shock;
    peak = Math.max(peak, equity);
    points.push({
      at: new Date(start + i * DAY).toISOString(),
      equity,
      cash: equity * 0.42,
      capital_asignado: CAPITAL,
      drawdown: (peak - equity) / peak,
    });
  }
  return points;
}

const POSITIONS: Position[] = [
  { symbol: "SPY", asset_class: "etf", quantity: 6, avg_price: 571.2, last_price: 584.9, stop: 552.4 },
  { symbol: "QQQ", asset_class: "etf", quantity: 3, avg_price: 498.6, last_price: 492.1, stop: 476.0 },
  { symbol: "BTC", asset_class: "crypto", quantity: 0.012, avg_price: 93_400, last_price: 97_850, stop: 88_200 },
];

const STRATEGIES: Strategy[] = [
  { id: "trend_v1", parametros: { fast_ma: 20, slow_ma: 50, donchian_window: 20, min_gap: 0.002 }, peso_ml: 1.42 },
  {
    id: "mean_reversion_v1",
    parametros: { rsi_period: 14, rsi_oversold: 30, rsi_overbought: 70, bb_window: 20, bb_std: 2 },
    peso_ml: 0.81,
  },
  { id: "momentum_v1", parametros: { lookback: 126, skip: 21, top_fraction: 0.3 }, peso_ml: 1.07 },
  { id: "breakout_v2", parametros: { window: 55, atr_mult: 2.5 }, peso_ml: null },
  { id: "carry_v1", parametros: { horizon_days: 20, min_spread: 0.001 }, peso_ml: 0.25 },
];

function buildJournal(now: number): JournalEntry[] {
  const rand = rng(11);
  const out: JournalEntry[] = [];
  const symbols = ["SPY", "QQQ", "BTC", "GLD"];
  for (let i = 0; i < 40; i++) {
    const at = new Date(now - i * 0.37 * DAY - 2 * 3_600_000).toISOString();
    const symbol = symbols[i % symbols.length] ?? "SPY";
    const cls = symbol === "BTC" ? "crypto" : "etf";
    const inst = { symbol, asset_class: cls, currency: "USD", exchange: null };
    const r = rand();
    if (i % 5 === 3) {
      const n: NoteEntry = {
        tipo: "note",
        at,
        simbolo: i % 10 === 3 ? symbol : null,
        mensaje:
          i % 10 === 3
            ? `Datos de ${symbol} con más de 2 días de antigüedad: no se opera hasta que se actualicen.`
            : "Mercado cerrado: el motor espera a la próxima apertura.",
      };
      out.push(n);
      continue;
    }
    if (i % 3 === 1) {
      const price = symbol === "BTC" ? 95_000 + r * 4000 : symbol === "QQQ" ? 490 + r * 10 : 570 + r * 15;
      const f: FillEntry = {
        tipo: "fill",
        at,
        simbolo: symbol,
        instrument: inst,
        filled_at: at,
        quantity: symbol === "BTC" ? 0.004 : (i % 2 === 0 ? -1 : 1) * Math.ceil(r * 4),
        price,
        costs: 0.35 + r * 1.2,
      };
      out.push(f);
      continue;
    }
    const long = r > 0.35;
    const decision = r < 0.2 ? "block" : r < 0.35 ? "reduce" : "approve";
    const d: DecisionEntry = {
      tipo: "decision",
      at,
      simbolo: symbol,
      decided_at: at,
      mode: "paper",
      notes: "",
      verdict: {
        decision,
        approved_quantity: decision === "block" ? 0 : Math.ceil(r * 5),
        reasons:
          decision === "block"
            ? ["exposición por clase de activo por encima del límite"]
            : decision === "reduce"
              ? ["tamaño reducido: volatilidad alta"]
              : ["ok"],
        estimated_costs: 0.4 + r,
        checks: {
          kill_switch: false,
          daily_loss: false,
          drawdown: false,
          exposure_per_asset: decision === "block",
          gross_exposure: false,
          short_not_allowed: false,
          opposite_position: false,
          nothing_to_close: false,
        },
        proposal: {
          instrument: inst,
          direction: long ? "long" : "flat",
          probability: 0.5 + r * 0.2,
          proposed_fraction: 0.04 + r * 0.05,
          stop_distance: 0.03 + r * 0.02,
          stop_kind: "trailing",
          reason: long ? "mayoría de votos alcistas ponderados por el ML" : "sin ventaja clara: se cierra",
          contributing_signals: STRATEGIES.slice(0, 3).map((s, k) => ({
            strategy_id: s.id,
            instrument: inst,
            generated_at: at,
            direction: k === 1 && !long ? "flat" : (k + i) % 4 === 0 ? "flat" : "long",
            strength: 0.3 + ((r * (k + 3)) % 0.7),
            confidence: 0.4 + ((r * (k + 5)) % 0.5),
            horizon: k === 2 ? "long" : "medium",
            reason:
              k === 0
                ? "media de 20 por encima de la de 50"
                : k === 1
                  ? "RSI en zona neutra"
                  : "rentabilidad de 6 meses en el tercio alto",
          })),
        },
      },
    };
    out.push(d);
  }
  return out;
}

interface DemoState {
  killActive: boolean;
  killReason: string | null;
  capital: number;
  mode: Mode;
  jobs: BacktestJob[];
}

const state: DemoState = { killActive: false, killReason: null, capital: CAPITAL, mode: "simulacion", jobs: [] };

function status(now: number): Status {
  const curve = buildCurve(now);
  const last = curve[curve.length - 1] as CurvePoint;
  const prev = curve[curve.length - 2] as CurvePoint;
  const peak = Math.max(...curve.map((p) => p.equity));
  return {
    motor: {
      as_of: new Date(now - 40_000).toISOString(),
      mode: "paper",
      equity: last.equity,
      cash: last.cash,
      allocated_capital: state.capital,
      peak_equity: peak,
      day_start_equity: prev.equity,
      drawdown: last.drawdown,
      daily_pnl: last.equity - prev.equity,
      kill_switch: { active: state.killActive, reason: state.killReason },
      positions: state.killActive ? [] : POSITIONS,
      pending_orders: state.killActive ? [] : [{ symbol: "GLD", direction: "long", submitted_at: new Date(now - 600_000).toISOString() }],
      last_step: { fills: 0, decisions: 2 },
    },
    modo: state.mode,
    modo_aplicado: state.mode === "simulacion",
    ordenes_sin_aplicar: 0,
  };
}

const REPORT = `Backtest (DATOS FICTICIOS DE DEMOSTRACIÓN)
Periodo: 2018-01-02 → 2026-11-30 · 3 activos · capital 10.000 USD
Rentabilidad neta tras costes:   41,8 %   (anual 4,0 %)
Sharpe: 0,61 · Sharpe deflactado: 0,38 · Máx. drawdown: 14,2 %
Operaciones: 212 · acierto 53 % · costes totales 318 USD`;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function demoRequest<T>(method: string, path: string, body: unknown): Promise<T> {
  await sleep(120);
  const now = Date.now();
  const url = new URL(path, "http://demo");
  const route = `${method} ${url.pathname}`;
  const b = (body ?? {}) as Record<string, unknown>;

  switch (route) {
    case "GET /estado":
      return status(now) as T;
    case "GET /posiciones": {
      const s = status(now).motor;
      return { posiciones: s?.positions ?? [], pendientes: s?.pending_orders ?? [] } as T;
    }
    case "GET /curva": {
      const desde = url.searchParams.get("desde");
      const all = buildCurve(now);
      const rows = desde ? all.filter((p) => p.at.slice(0, 10) >= desde) : all;
      const curve: Curve = { total: rows.length, puntos: rows };
      return curve as T;
    }
    case "GET /diario": {
      const tipo = url.searchParams.get("tipo");
      const simbolo = url.searchParams.get("simbolo");
      const limite = Number(url.searchParams.get("limite") ?? 100);
      const rows = buildJournal(now).filter(
        (e) => (!tipo || tipo.split(",").includes(e.tipo)) && (!simbolo || e.simbolo === simbolo),
      );
      return { total: rows.length, entradas: rows.slice(0, limite) } as T;
    }
    case "GET /estrategias":
      return { estrategias: STRATEGIES } as T;
    case "GET /modo":
      return { modo: state.mode, aplicado: state.mode === "simulacion", modos: ["simulacion", "semiautomatico", "automatico"] } as T;
    case "PUT /modo":
      state.mode = b.modo as Mode;
      return { modo: state.mode, aplicado: state.mode === "simulacion" } as T;
    case "GET /capital":
      return { valor: state.capital } as T;
    case "PUT /capital":
      state.capital = Number(b.valor);
      return { enviado: true, valor: state.capital } as T;
    case "POST /kill-switch":
      state.killActive = true;
      state.killReason = String(b.motivo ?? "");
      return { enviado: true } as T;
    case "POST /kill-switch/desactivar":
      state.killActive = false;
      state.killReason = null;
      return { enviado: true } as T;
    case "GET /backtests":
      return { backtests: state.jobs } as T;
    case "POST /backtests": {
      const req = b as unknown as BacktestRequest;
      const job: BacktestJob = {
        id: Math.random().toString(16).slice(2, 14),
        estado: "en_marcha",
        empezado: new Date(now).toISOString(),
        argumentos: ["--desde", req.desde, ...(req.hasta ? ["--hasta", req.hasta] : [])],
        carpeta: "runs/demo",
        informe: "",
        error: "",
      };
      state.jobs.push(job);
      setTimeout(() => {
        job.estado = "terminado";
        job.informe = REPORT;
      }, 3500);
      return job as T;
    }
    default:
      throw new Error(`Ruta de demostración desconocida: ${route}`);
  }
}

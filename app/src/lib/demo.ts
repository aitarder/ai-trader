import { demoSeguridadRequest } from "./demoSeguridad";
import type {
  AnalisisGrafico,
  BacktestJob,
  ChatReply,
  ClosedTrade,
  StatGroup,
  Stats,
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
import type { ExportKind } from "./typesFuncional";
import {
  demoCompare,
  demoCsv,
  demoDecisionDetail,
  demoHealth,
  demoStartValidation,
  demoValidation,
  demoValidations,
  demoPanel, demoWeekly,
} from "./demoFuncional";
import { demoEquipoRequest } from "./demoEquipo";
import { demoCompeticion } from "./demoCompeticion";
import { demoPantallasRequest } from "./demoPantallas";
import { demoJustificaciones } from "./demoPorQue";
import { demoNoticiasRequest } from "./demoNoticias";
import { demoLearning, demoModels, demoProposals, demoTrials } from "./demoAprendizaje";
import { DEMO_REPORTS, demoAssetMonteCarlo, demoAssets, demoCandles, demoRuns, demoTradesMonteCarlo } from "./demoCharts";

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

/** Velas ficticias, fijas por símbolo como en el motor. */
const demoFrame = (symbol: string): string => ["15m", "30m", "1h"][(symbol.charCodeAt(0) + symbol.length) % 3] ?? "1h";

const POSITIONS: Position[] = [
  { symbol: "SPY", asset_class: "etf", quantity: 6, avg_price: 571.2, last_price: 584.9, stop: 565.1, stop_kind: "trailing", velas: "1h" },
  { symbol: "QQQ", asset_class: "etf", quantity: -3, avg_price: 498.6, last_price: 492.1, stop: 510.9, stop_kind: "trailing", velas: "15m" },
  { symbol: "BTC", asset_class: "crypto", quantity: 0.012, avg_price: 93_400, last_price: 97_850, stop: 88_200, stop_kind: "fixed", velas: "30m" },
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
        velas: demoFrame(symbol),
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
      velas: demoFrame(symbol),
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

// --- estadísticas ficticias, con las mismas reglas que product_api/stats.py ----------------------------------

function buildTrades(now: number): ClosedTrade[] {
  const rand = rng(23);
  const symbols = ["SPY", "QQQ", "BTC", "GLD", "IWM"];
  const out: ClosedTrade[] = [];
  for (let i = 0; i < 64; i++) {
    const closed = now - (64 - i) * 3.6 * DAY;
    const opened = closed - (1 + rand() * 9) * DAY;
    const sym = symbols[Math.floor(rand() * symbols.length)] ?? "SPY";
    const win = rand() < 0.56;
    const gross = win ? 20 + rand() * 140 : -(15 + rand() * 95);
    const costs = 0.8 + rand() * 2.5;
    const votes: ClosedTrade["votos"] = {};
    for (const [k, s] of STRATEGIES.entries()) {
      const r = rand();
      const skill = [0.68, 0.52, 0.6, 0.5, 0.47][k] ?? 0.5;
      votes[s.id] = r < 0.15 ? "neutral" : (rand() < skill) === win ? "a_favor" : "en_contra";
    }
    out.push({
      simbolo: sym,
      direccion: "long",
      velas: demoFrame(sym),
      abierta: new Date(opened).toISOString(),
      cerrada: new Date(closed).toISOString(),
      resultado_bruto: gross,
      costes: costs,
      resultado_neto: gross - costs,
      rentabilidad: (gross - costs) / 1200,
      votos: votes,
    });
  }
  return out;
}

function group(trades: ClosedTrade[]): StatGroup {
  const net = trades.map((t) => t.resultado_neto ?? 0);
  const wins = net.filter((x) => x > 0);
  const losses = net.filter((x) => x < 0);
  const sum = (a: number[]) => a.reduce((x, y) => x + y, 0);
  const lossSum = -sum(losses);
  return {
    operaciones: trades.length,
    ganadoras: wins.length,
    perdedoras: losses.length,
    acierto: trades.length ? wins.length / trades.length : null,
    resultado_neto: sum(net),
    ganancias: sum(wins),
    perdidas: sum(losses),
    profit_factor: lossSum > 0 ? sum(wins) / lossSum : wins.length ? "inf" : null,
    esperanza: trades.length ? sum(net) / trades.length : null,
    costes: sum(trades.map((t) => t.costes ?? 0)),
  };
}

function demoStats(now: number, desde: string | null): Stats {
  const trades = buildTrades(now).filter((t) => !desde || t.cerrada.slice(0, 10) >= desde);
  const g = group(trades);
  const net = trades.map((t) => t.resultado_neto ?? 0);
  const wins = net.filter((x) => x > 0);
  const losses = net.filter((x) => x < 0);
  let bw = 0, bl = 0, cw = 0, cl = 0;
  for (const x of net) {
    if (x > 0) { cw++; cl = 0; } else { cl++; cw = 0; }
    bw = Math.max(bw, cw);
    bl = Math.max(bl, cl);
  }
  const by = <K extends string>(key: (t: ClosedTrade) => string, name: K) => {
    const m = new Map<string, ClosedTrade[]>();
    for (const t of trades) m.set(key(t), [...(m.get(key(t)) ?? []), t]);
    return [...m.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => ({ [name]: k, ...group(v) }) as StatGroup & Record<K, string>);
  };
  const avgWin = wins.length ? wins.reduce((a, b) => a + b, 0) / wins.length : null;
  const avgLoss = losses.length ? losses.reduce((a, b) => a + b, 0) / losses.length : null;
  return {
    desde,
    resumen: {
      ...g,
      abiertas: 3,
      ganancia_media: avgWin,
      perdida_media: avgLoss,
      ratio_ganancia_perdida: avgWin !== null && avgLoss !== null ? avgWin / -avgLoss : null,
      mejor: net.length ? Math.max(...net) : null,
      peor: net.length ? Math.min(...net) : null,
      racha_ganadora: bw,
      racha_perdedora: bl,
      duracion_media_horas: 5.2 * 24,
      costes_totales: (g.costes ?? 0) + 4.1,
      ejecuciones: trades.length * 2 + 3,
    },
    cuenta: {
      rentabilidad: 0.2154,
      max_drawdown: 0.0812,
      sharpe: 1.12,
      sortino: 1.64,
      periodos_por_anio: 252,
      desde: trades[0]?.abierta ?? null,
      hasta: new Date(now).toISOString(),
    },
    decisiones: { total: 212, approve: 131, reduce: 27, block: 54 },
    por_activo: by((t) => t.simbolo, "simbolo"),
    por_mes: by((t) => t.cerrada.slice(0, 7), "mes"),
    por_direccion: by((t) => t.direccion, "direccion"),
    por_estrategia: STRATEGIES.map((s) => {
      const favor = trades.filter((t) => t.votos[s.id] === "a_favor");
      const contra = trades.filter((t) => t.votos[s.id] === "en_contra");
      const right = favor.filter((t) => (t.resultado_neto ?? 0) > 0).length + contra.filter((t) => (t.resultado_neto ?? 0) < 0).length;
      const judged = favor.length + contra.length;
      return {
        id: s.id,
        a_favor: group(favor),
        en_contra: contra.length,
        neutral: trades.length - judged,
        acierto_voto: judged ? right / judged : null,
        votos_juzgados: judged,
      };
    }),
    atribuidas: trades.length,
    operaciones: [...trades].reverse(),
  };
}

const DEMO_ANSWER = `Esto es una **demostración**: no hay un agente de verdad detrás y la respuesta es siempre esta.

Con el motor conectado y la clave de Claude en el \`.env\`, el agente contesta con tus datos reales, por ejemplo:

- cómo va la cuenta y qué ha cambiado hoy;
- qué estrategias aciertan más su voto y cuáles menos;
- por qué el control de riesgo bloqueó o redujo una operación.

Solo explica: nunca opera ni cambia nada.`;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function demoRequest<T>(method: string, path: string, body: unknown): Promise<T> {
  await sleep(120);
  const now = Date.now();
  const url = new URL(path, "http://demo");
  const route = `${method} ${url.pathname}`;
  const b = (body ?? {}) as Record<string, unknown>;

  if (url.pathname.startsWith("/seguridad/") || url.pathname.startsWith("/equipo/llaves")) {
    const sec = demoSeguridadRequest(method, url, b, now);
    if (sec !== undefined) return sec as T;
  }

  if (url.pathname.startsWith("/noticias")) {
    const news = demoNoticiasRequest(method, url, b, now);
    if (news !== undefined) return news as T;
  }

  if (route === "GET /competicion") return demoCompeticion(now) as T;
  if (method === "GET") {
    const screen = demoPantallasRequest(url.pathname, now); // S30
    if (screen !== undefined) return screen as T;
  }
  // S28: Tailscale y avisos al móvil (demostración)
  if (route === "GET /tailscale")
    return { tailscale: true, mi_ip: "100.64.0.2", aparatos: 3, encendidos: 2, servidores: [{ nombre: "surface", ip: "100.64.0.1", sistema: "windows", url: "http://100.64.0.1:8765", version: "0.0.1" }], ayuda: null } as T;
  if (route === "GET /notificaciones")
    return { movil: true, servidor: "https://ntfy.sh", tema: "ai-trader-demo-xxxxxxxx", ultimo_error: null, ayuda: null } as T;
  if (route === "POST /notificaciones/prueba") return { enviado: true } as T;
  // S33: dinero real (demostración: siempre bloqueado)
  if (url.pathname.startsWith("/dinero-real")) {
    if (method === "POST") throw new Error("En la demostración el dinero real no se puede activar.");
    return { abierto: false, motivos: ["apagado en la configuración (config/real.yaml, enabled: false)", "falta la confirmación de carlos", "falta la confirmación de sebas"], configurado: false, confirman: ["carlos", "sebas"], confirmaciones: {}, horas_validez: 24, capital_hoy: 1000, capital_tope: 5000, perdida_maxima: 500, estrategias: [], apagado: null, historial: [] } as T;
  }

  if (url.pathname.startsWith("/equipo/")) {
    const team = demoEquipoRequest(method, url, b, now);
    if (team !== undefined) return team as T;
  }

  if (route.startsWith("GET /validacion/")) {
    const job = demoValidation(decodeURIComponent(url.pathname.slice("/validacion/".length)), now);
    if (!job) throw new Error("No existe esa validación");
    return job as T;
  }
  if (route.startsWith("GET /exportar/")) {
    const kind = url.pathname.slice("/exportar/".length) as ExportKind;
    return demoCsv(kind, buildJournal(now).filter((e) => e.tipo !== "equity"), buildTrades(now), demoStats(now, url.searchParams.get("desde"))) as T;
  }
  if (route.startsWith("GET /informes/")) {
    const name = decodeURIComponent(url.pathname.slice("/informes/".length));
    const rep = DEMO_REPORTS.find((r) => r.nombre === name);
    if (!rep) throw new Error("No existe ese informe");
    return rep as T;
  }

  if (route.startsWith("GET /analisis/grafico/")) {
    return demoAnalysis(decodeURIComponent(url.pathname.slice("/analisis/grafico/".length)), now) as T;
  }

  switch (route) {
    case "GET /activos":
      return demoAssets() as T;
    case "GET /velas":
      return demoCandles(url.searchParams.get("simbolo") ?? "SPY", now) as T;
    case "GET /montecarlo":
      return demoTradesMonteCarlo(Number(url.searchParams.get("futuras") ?? 100)) as T;
    case "GET /montecarlo/activo":
      return demoAssetMonteCarlo(
        url.searchParams.get("simbolo") ?? "SPY",
        Number(url.searchParams.get("horizonte") ?? 20),
        Number(url.searchParams.get("stop") ?? 0.05),
        url.searchParams.get("direccion") ?? "long",
        now,
      ) as T;
    case "GET /backtests/guardados":
      return demoRuns(now) as T;
    case "GET /informes":
      return { informes: DEMO_REPORTS.map((r) => ({ nombre: r.nombre, fecha: new Date(now - 86_400_000).toISOString() })) } as T;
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
      const desde = url.searchParams.get("desde");
      const hasta = url.searchParams.get("hasta");
      const estrategia = url.searchParams.get("estrategia");
      const veredicto = url.searchParams.get("veredicto");
      const resultado = url.searchParams.get("resultado");
      const rows = buildJournal(now).filter((e) => {
        if (tipo && !tipo.split(",").includes(e.tipo)) return false;
        if (simbolo && e.simbolo !== simbolo) return false;
        if (desde && e.at.slice(0, 10) < desde) return false;
        if (hasta && e.at.slice(0, 10) > hasta) return false;
        if (estrategia || veredicto || resultado) {
          if (e.tipo !== "decision") return false;
          if (estrategia && !e.verdict.proposal.contributing_signals.some((s) => s.strategy_id === estrategia)) return false;
          if (veredicto && e.verdict.decision !== veredicto) return false;
          if (resultado) {
            // ficticio y estable: depende de la decisión, no del momento
            const traded = e.verdict.decision !== "block" && e.verdict.proposal.direction !== "flat";
            const kind = !traded ? "sin_resultado" : e.verdict.estimated_costs * 100 % 3 < 1.7 ? "ganadora" : "perdedora";
            if (kind !== resultado) return false;
          }
        }
        return true;
      });
      return { total: rows.length, entradas: rows.slice(0, limite) } as T;
    }
    case "GET /salud": {
      const m = status(now).motor;
      return demoHealth(now, m?.as_of ?? new Date(now).toISOString(), state.killActive, state.killReason) as T;
    }
    case "GET /justificaciones":
      return demoJustificaciones(now, url.searchParams.get("tipo"), Number(url.searchParams.get("limite") ?? 40)) as T;
    case "GET /diario/decision":
      return demoDecisionDetail(buildJournal(now), url.searchParams.get("at") ?? "", url.searchParams.get("simbolo") ?? "SPY") as T;
    case "GET /backtests/comparar":
      return demoCompare((url.searchParams.get("runs") ?? "").split(",").filter(Boolean), now) as T;
    case "GET /informe-semanal":
      return demoWeekly(url.searchParams.get("hasta") ?? new Date(now).toISOString().slice(0, 10)) as T;
    case "GET /estrategias/semanal":
      return demoPanel(url.searchParams.get("hasta") ?? new Date(now).toISOString().slice(0, 10)) as T;
    case "POST /informe-semanal/explicar": {
      await sleep(900);
      const reply: ChatReply = {
        respuesta: "Esto es una **demostración**: aquí el agente explicaría la semana con tus datos reales.\n\n- Qué pasó y qué fue bien.\n- Qué fue mal.\n- Qué mirar la semana siguiente.\n\nCon pocas operaciones, casi todo es ruido.",
        modelo: "demostración",
        coste_usd: 0,
        gastado_mes: 0,
        presupuesto_mes: 0,
      };
      return reply as T;
    }
    case "POST /validacion":
      return demoStartValidation(now, Boolean(b.descargar), Boolean(b.rapido)) as T;
    case "GET /validacion":
      return demoValidations(now) as T;
    case "GET /estadisticas":
      return demoStats(now, url.searchParams.get("desde")) as T;
    case "GET /chat":
      return { disponible: true, motivo: null, modelo: "demostración", gastado_mes: 0, presupuesto_mes: 0 } as T;
    case "POST /chat": {
      await sleep(900);
      const reply: ChatReply = { respuesta: DEMO_ANSWER, modelo: "demostración", coste_usd: 0, gastado_mes: 0, presupuesto_mes: 0 };
      return reply as T;
    }
    case "GET /aprendizaje":
      return demoLearning(now) as T;
    case "GET /aprendizaje/modelos":
      return demoModels(now) as T;
    case "GET /aprendizaje/pruebas":
      return demoTrials(now) as T;
    case "GET /aprendizaje/propuestas":
      return demoProposals(now) as T;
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
      throw new Error("Esto no está en la demostración: necesita el bot de verdad.");
  }
}


/** Análisis ficticio del gráfico (S37) sobre las velas ficticias: niveles = máx. y mín. recientes. */
function demoAnalysis(symbol: string, now: number): AnalisisGrafico {
  const bars = demoCandles(symbol, now).velas;
  const last = bars[bars.length - 1]!;
  const recent = bars.slice(-60);
  const hi = Math.max(...recent.map((b) => b.h));
  const lo = Math.min(...recent.map((b) => b.l));
  const step = bars.length > 1 ? last.t - bars[bars.length - 2]!.t : 86400;
  const entry = last.c;
  const target = entry * 1.04;
  const stop = entry * 0.98;
  return {
    simbolo: symbol,
    marco: "1d",
    as_of: new Date(last.t * 1000).toISOString(),
    t_ultima: last.t,
    paso_segundos: step,
    ultimo_precio: entry,
    mercado: { tipo: "tendencia", etiqueta: "Mercado: tendencia", encajan: ["trend_v1"], resumen: null },
    niveles: [
      { id: "n0", tipo: "resistencia", origen: "pivotes", precio: hi, bajo: hi * 0.997, alto: hi * 1.003, toques: 3, con_volumen: false, t_desde: recent[0]!.t, etiqueta: `Resistencia ${hi.toFixed(2)}` },
      { id: "n1", tipo: "soporte", origen: "pivotes", precio: lo, bajo: lo * 0.997, alto: lo * 1.003, toques: 2, con_volumen: true, t_desde: recent[0]!.t, etiqueta: `Soporte ${lo.toFixed(2)}` },
    ],
    liquidez: [{ id: "l0", lado: "buyside", precio: hi, t: recent[Math.floor(recent.length / 2)]!.t, etiqueta: `Buyside liquidity ${hi.toFixed(2)}` }],
    idea: { hay: true, direccion: "long", entrada: entry, stop, objetivo: target, stop_pct: 0.02, objetivo_pct: 0.04, beneficio_riesgo: 2, probabilidad: 0.62, horizonte_velas: 10, resumen: "plan ficticio" },
    cajas: [
      { id: "c0", tipo: "objetivo", color: "verde", precio_desde: entry, precio_hasta: target, paso_desde: 0, paso_hasta: 10, etiqueta: "Objetivo +4.0%" },
      { id: "c1", tipo: "stop", color: "rojo", precio_desde: entry, precio_hasta: stop, paso_desde: 0, paso_hasta: 10, etiqueta: "Stop −2.0%" },
      { id: "c2", tipo: "entrada", color: "gris", precio_desde: entry, precio_hasta: entry, paso_desde: 0, paso_hasta: 10, etiqueta: "Entrada" },
    ],
    camino: {
      horizonte: 10,
      simulaciones: 400,
      mediana_final: entry * 1.01,
      puntos: Array.from({ length: 11 }, (_, k) => ({ paso: k, t: last.t + k * step, precio: entry * (1 + 0.001 * k) })),
    },
    texto: "Datos ficticios (modo demostración). Con el motor real, aquí se explica qué se ve en el gráfico.",
    texto_origen: "plantilla",
    pregunta: null,
    aviso: "Solo explica lo que el motor calcula. No envía órdenes ni es una recomendación.",
  };
}

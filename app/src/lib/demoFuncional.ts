import type { ClosedTrade, DecisionEntry, JournalEntry, Stats } from "./types";
import type {
  Comparison,
  DecisionDetail,
  ExportKind,
  Health,
  PanelStrategy,
  PanelTally,
  ValidationJob,
  WeeklyPanel,
  WeeklyReport,
} from "./typesFuncional";

// Datos FICTICIOS de las funciones de S7e (modo demostración). Misma forma que la API.

const DAY = 86_400_000;
const MIN = 60_000;

export function demoHealth(now: number, asOf: string, killActive: boolean, killReason: string | null): Health {
  const lastStep = new Date(asOf).getTime();
  const since = (now - lastStep) / MIN;
  return {
    ahora: new Date(now).toISOString(),
    motor: {
      estado: "vivo",
      texto: "Funcionando: último paso hace menos de 1 min.",
      peligro: false,
      ultimo_paso: asOf,
      minutos_desde_ultimo_paso: Math.round(since * 10) / 10,
      intervalo_minutos: 5,
      mercado_abierto: true,
      ultimas_acciones: { fills: 0, decisions: 2 },
    },
    velas: [
      { simbolo: "SPY", ultima_vela: new Date(now - 2 * DAY).toISOString(), antiguedad_horas: 48, atrasada: false, texto: "Última vela hace 2 días" },
      { simbolo: "QQQ", ultima_vela: new Date(now - 2 * DAY).toISOString(), antiguedad_horas: 48, atrasada: false, texto: "Última vela hace 2 días" },
      { simbolo: "GLD", ultima_vela: new Date(now - 6 * DAY).toISOString(), antiguedad_horas: 144, atrasada: true, texto: "Última vela hace 6 días" },
      { simbolo: "BTC", ultima_vela: new Date(now - 20 * MIN).toISOString(), antiguedad_horas: 0.3, atrasada: false, texto: "Última vela hace 20 min" },
    ],
    ibkr: { modo: "paper", host: "127.0.0.1", puerto: 7497, puerto_abierto: true, texto: "IBKR paper responde en 127.0.0.1:7497." },
    candado: { existe: false, atascado: false, texto: "Sin candado: no hay un paso en curso." },
    kill_switch: { activo: killActive, motivo: killReason },
    ultima_bloqueada: { at: new Date(now - 3 * 3600_000).toISOString(), simbolo: "GLD", motivos: ["exposición por clase de activo por encima del límite"] },
    problemas: ["Vela atrasada: GLD.", ...(killActive ? [`Kill-switch activo: ${killReason ?? "sin motivo"}.`] : [])],
    ok: false,
  };
}

export function demoDecisionDetail(entries: JournalEntry[], at: string, symbol: string): DecisionDetail {
  // las fechas de la demostración se recalculan en cada petición: se toma la decisión más cercana a la pedida
  const target = new Date(at).getTime();
  const d = entries
    .filter((e): e is DecisionEntry => e.tipo === "decision" && e.simbolo === symbol)
    .sort((a, b) => Math.abs(new Date(a.at).getTime() - target) - Math.abs(new Date(b.at).getTime() - target))[0];
  if (!d) throw new Error("No existe esa decisión");
  const v = d.verdict;
  const p = v.proposal;
  const mcP = Math.max(0.35, p.probability - 0.04);
  const voteP = Math.min(0.9, p.probability + 0.05);
  const fills = entries.filter((e) => e.tipo === "fill" && e.simbolo === symbol && e.at >= d.at).slice(-2);
  const net = v.decision === "block" || fills.length === 0 ? null : (new Date(at).getTime() % 7) * 6 - 14;
  return {
    decision: { decided_at: d.decided_at, simbolo: symbol, mode: d.mode, notes: d.notes },
    version_modelo: 4,
    votos: p.contributing_signals.map((s, i) => ({
      estrategia: s.strategy_id,
      direccion: s.direction,
      fuerza: s.strength,
      confianza: s.confidence,
      horizonte: s.horizon,
      motivo: s.reason,
      peso_ml: [1.6, 0.62, 0.4][i] ?? 1,
    })),
    director: {
      probabilidad_final: Math.min(voteP, mcP),
      votacion: {
        puntuacion: voteP * 1.2 - 0.5,
        probabilidad: voteP,
        grupos: p.contributing_signals.map((s, i) => ({ estrategias: [s.strategy_id], voto: 0.3 + i * 0.2, peso_correlacion: 1 - i * 0.25 })),
      },
      monte_carlo: { horizonte: "medium", probabilidad: mcP, media: 0.011, toca_stop: 0.21 },
      limita: mcP < voteP ? "monte_carlo" : "votacion",
      texto: p.reason,
    },
    riesgo: {
      veredicto: v.decision,
      motivos: v.reasons.filter((r) => r !== "ok"),
      cantidad_aprobada: v.approved_quantity,
      costes_estimados: v.estimated_costs,
      checks: Object.entries(v.checks).map(([clave, superado]) => ({ clave, superado })),
    },
    ejecucion: {
      ejecuciones: fills.map((f) => ({
        at: f.at,
        cantidad: f.tipo === "fill" ? f.quantity : 0,
        precio: f.tipo === "fill" ? f.price : 0,
        costes: f.tipo === "fill" ? f.costs : 0,
      })),
      costes_totales: fills.reduce((a, f) => a + (f.tipo === "fill" ? f.costs : 0), 0),
      operacion: net === null ? null : { neto: net, bruto: net + 1.6, costes: 1.6 },
    },
  };
}

export function demoCompare(names: string[], now: number): Comparison {
  const mk = (name: string, drift: number, vol: number, seed: number) => {
    let v = 100;
    let s = seed;
    const curva = Array.from({ length: 120 }, (_, i) => {
      s = (s * 1664525 + 1013904223) >>> 0;
      v *= 1 + drift + ((s / 4294967296) - 0.5) * vol;
      return { at: new Date(now - (120 - i) * DAY).toISOString(), valor: Math.round(v * 100) / 100 };
    });
    const last = curva[curva.length - 1]!.valor ?? 100;
    return {
      nombre: name,
      curva,
      metricas: {
        rentabilidad: last / 100 - 1,
        max_drawdown: 0.08 + vol * 2,
        sharpe: drift * 90 - vol,
        sortino: drift * 120 - vol,
        operaciones: 40 + seed % 30,
        acierto: 0.5 + drift * 40,
        resultado_neto: (last - 100) * 100,
        profit_factor: 1 + drift * 80,
        esperanza: drift * 800,
        costes: 120 + seed % 40,
      },
    };
  };
  const params: [number, number, number][] = [[0.0007, 0.02, 11], [0.0002, 0.012, 23], [-0.0002, 0.025, 37], [0.0004, 0.016, 41], [0.0001, 0.01, 53], [0.0005, 0.03, 61]];
  return { backtests: names.map((n, i) => mk(n, ...(params[i % params.length] as [number, number, number]))) };
}

export function demoWeekly(until: string): WeeklyReport {
  const end = new Date(`${until}T00:00:00Z`);
  const start = new Date(end.getTime() - 6 * DAY);
  const d = (k: number) => new Date(start.getTime() + k * DAY).toISOString();
  return {
    desde: start.toISOString().slice(0, 10),
    hasta: until,
    operaciones: 4,
    ganadoras: 3,
    resultado_neto: 96.4,
    costes: 7.2,
    cuenta: { inicio: 10_820, fin: 10_916.4, max_drawdown: 0.021 },
    decisiones: { total: 14, approve: 8, reduce: 3, block: 3 },
    mejores: [
      { simbolo: "SPY", cerrada: d(2), neto: 71.3 },
      { simbolo: "BTC", cerrada: d(4), neto: 38.9 },
      { simbolo: "QQQ", cerrada: d(5), neto: 12.1 },
    ],
    peores: [{ simbolo: "GLD", cerrada: d(3), neto: -25.9 }],
    aprendizaje: {
      versiones: [
        { version: 4, aprobada: true, nota: "aprobado: mejora fuera de muestra", pesos: { trend_v1: 1.6, breakout_v1: 0.62 }, cambios: { trend_v1: 0.25, breakout_v1: -0.08 } },
      ],
      texto: "El modelo se reentrenó: la versión 4 quedó aprobada y en uso.",
    },
    texto:
      "4 operaciones cerradas (3 ganadoras): resultado neto de costes +96.40 USD, costes 7.20 USD.\n" +
      "La cuenta pasó de 10820.00 a 10916.40 USD (+96.40).\n" +
      "El director tomó 14 decisiones: 8 aprobadas, 3 reducidas y 3 bloqueadas por riesgo.\n" +
      "El modelo se reentrenó: la versión 4 quedó aprobada y en uso.",
    poca_muestra: true,
  };
}

export function demoPanel(until: string): WeeklyPanel {
  const end = new Date(`${until}T00:00:00Z`).getTime();
  const day = (k: number) => new Date(end - k * DAY).toISOString().slice(0, 10);
  const tally = (operaciones: number, ganadoras: number, bruto: number, costes: number): PanelTally => ({
    operaciones,
    ganadoras,
    bruto,
    costes,
    neto: Math.round((bruto - costes) * 100) / 100,
    costes_pb: operaciones ? 13.5 : null,
  });
  const none = tally(0, 0, 0, 0);
  const mk = (id: string, extra: Partial<PanelStrategy>, weeks: number[]): PanelStrategy => ({
    id,
    vota: true,
    estado: "base",
    motivo_banquillo: null,
    validacion: [],
    semana: none,
    total: { ...none, r_medio: null, t: null },
    semanas: weeks.map((neto, i) => ({ hasta: day(7 * (weeks.length - 1 - i)), neto })),
    veredicto: "pocos_datos",
    ...extra,
  });
  const flat = [0, 0, 0, 0, 0, 0, 0, 0];
  const at = `${day(9)}T12:00:00+00:00`;
  return {
    desde: day(6),
    hasta: until,
    minimo_operaciones: 20,
    semana: tally(9, 5, 71.2, 18.4),
    total: tally(64, 31, 118.9, 131.2),
    estrategias: [
      mk("pullback_trend_v1", { estado: "aprobada", validacion: [{ marco: "1d", aprobada: true, fecha: at, motivo: "supera los 8 filtros" }], semana: tally(4, 3, 62.1, 8.1), total: { ...tally(27, 17, 214.3, 55.2), r_medio: 0.31, t: 2.3 }, veredicto: "gana" }, [0, 0, 12, 31, -8, 44, 26, 54]),
      mk("trend_v1", { validacion: [{ marco: "1d", aprobada: false, fecha: at, motivo: "falla: Sharpe deflactado (0,41 frente a 0,95)" }], semana: tally(3, 1, 2.6, 6.2), total: { ...tally(33, 14, -31.2, 47.9), r_medio: -0.12, t: -0.7 }, veredicto: "sin_ventaja_clara" }, [-14, 9, -22, 6, -31, 11, -34, -4]),
      mk("momentum_v1", { vota: false, estado: "banquillo", motivo_banquillo: "R medio -0,42 en sus últimas 12 operaciones (t = -2,1)", validacion: [{ marco: "1d", aprobada: false, fecha: at, motivo: "falla: profit factor (0,69 frente a 1,1)" }], total: { ...tally(24, 6, -64.2, 28.1), r_medio: -0.42, t: -2.1 }, veredicto: "pierde" }, [-9, -12, -21, -18, -20, -12, 0, 0]),
      mk("breakout_v1", { vota: false, estado: "no_vota" }, flat),
    ],
    sin_atribuir: null,
    por_marco: [
      { marco: "15m", ...tally(21, 8, -22.4, 44.1), costes_pb: 14.8 },
      { marco: "30m", ...tally(20, 10, 41.8, 43.6), costes_pb: 14.1 },
      { marco: "1h", ...tally(23, 13, 99.5, 43.5), costes_pb: 11.7 },
    ],
    texto: "Ganan de verdad: Pullback trend · v1. Pierden de verdad: Momentum · v1.",
  };
}

// --- validación simulada: avanza sola con el tiempo ------------------------------------------------------------

const DEMO_LINES = [
  "Validando trend_v1...",
  "  [trend_v1] walk-forward con 8 ventanas...",
  "  [trend_v1] robustez de parámetros (cada variante es otro walk-forward)...",
  "Validando breakout_v1...",
  "  [breakout_v1] walk-forward con 8 ventanas...",
  "Validando mean_reversion_v1...",
  "Validando momentum_v1...",
];

const validations: { id: string; started: number; args: string[] }[] = [];

export function demoStartValidation(now: number, download: boolean, quick: boolean): ValidationJob {
  const id = Math.random().toString(16).slice(2, 14);
  validations.push({ id, started: now, args: ["--salida", "reports", ...(download ? ["--descargar"] : []), ...(quick ? ["--rapido"] : [])] });
  return demoValidation(id, now) as ValidationJob;
}

export function demoValidation(id: string, now: number): ValidationJob | null {
  const v = validations.find((x) => x.id === id);
  if (!v) return null;
  const frac = Math.min(1, (now - v.started) / 9000);
  const shown = Math.max(1, Math.ceil(frac * DEMO_LINES.length));
  const done = frac >= 1;
  return {
    id,
    estado: done ? "terminado" : "en_marcha",
    empezado: new Date(v.started).toISOString(),
    terminado: done ? new Date(v.started + 9000).toISOString() : null,
    argumentos: v.args,
    progreso: done ? 1 : frac * 0.9,
    paso: DEMO_LINES[shown - 1] ?? "",
    lineas: DEMO_LINES.slice(0, shown),
    informe: done ? "walk_forward_demo.md" : null,
    aviso_internet: false,
    error: "",
  };
}

export function demoValidations(now: number): { validaciones: ValidationJob[] } {
  return { validaciones: validations.map((v) => demoValidation(v.id, now) as ValidationJob).reverse() };
}

// --- CSV de demostración ---------------------------------------------------------------------------------------

const cell = (v: unknown): string => {
  if (v === null || v === undefined) return "";
  const s = typeof v === "number" ? String(v) : String(v);
  const safe = typeof v === "string" && /^[=+\-@\t\r]/.test(s) ? `'${s}` : s;
  return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
};
const line = (cols: unknown[]) => cols.map(cell).join(",");

export function demoCsv(kind: ExportKind, entries: JournalEntry[], trades: ClosedTrade[], stats: Stats): string {
  if (kind === "operaciones") {
    return [
      line(["simbolo", "direccion", "abierta", "cerrada", "resultado_neto", "resultado_bruto", "costes", "rentabilidad", "votos"]),
      ...trades.map((t) => line([t.simbolo, t.direccion, t.abierta, t.cerrada, t.resultado_neto, t.resultado_bruto, t.costes, t.rentabilidad, Object.entries(t.votos).map(([k, x]) => `${k}:${x}`).join("; ")])),
    ].join("\r\n");
  }
  if (kind === "estadisticas") {
    const g = (grupo: string, nombre: string, x: { operaciones: number; ganadoras: number; perdedoras: number; acierto: number | null; resultado_neto: number | null; profit_factor: number | "inf" | null; esperanza: number | null; costes: number | null }, extra: unknown[] = ["", ""]) =>
      line([grupo, nombre, x.operaciones, x.ganadoras, x.perdedoras, x.acierto, x.resultado_neto, x.profit_factor, x.esperanza, x.costes, ...extra]);
    return [
      line(["grupo", "nombre", "operaciones", "ganadoras", "perdedoras", "acierto", "resultado_neto", "profit_factor", "esperanza", "costes", "acierto_voto", "votos_juzgados"]),
      g("resumen", "total", stats.resumen),
      ...stats.por_mes.map((m) => g("mes", m.mes, m)),
      ...stats.por_activo.map((a) => g("activo", a.simbolo, a)),
      ...stats.por_estrategia.map((s) => g("estrategia", s.id, s.a_favor, [s.acierto_voto, s.votos_juzgados])),
    ].join("\r\n");
  }
  return [
    line(["fecha", "tipo", "simbolo", "direccion", "veredicto", "probabilidad", "cantidad_aprobada", "costes_estimados", "votos", "motivo_riesgo", "cantidad", "precio", "costes", "mensaje"]),
    ...entries.map((e) => {
      if (e.tipo === "decision") {
        const v = e.verdict;
        return line([e.at, "decision", e.simbolo, v.proposal.direction, v.decision, v.proposal.probability, v.approved_quantity, v.estimated_costs, v.proposal.contributing_signals.map((s) => `${s.strategy_id}:${s.direction}`).join("; "), v.reasons.filter((r) => r !== "ok").join("; ")]);
      }
      if (e.tipo === "fill") return line([e.at, "fill", e.simbolo, "", "", "", "", "", "", "", e.quantity, e.price, e.costs]);
      if (e.tipo === "note") return line([e.at, "note", e.simbolo, "", "", "", "", "", "", "", "", "", "", e.mensaje]);
      return line([e.at, "equity", "", "", "", "", "", "", "", "", "", "", "", `equity ${e.equity.toFixed(2)}`]);
    }),
  ].join("\r\n");
}

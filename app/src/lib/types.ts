// Formas de las respuestas de la API local (product_api/app.py). Si la API cambia, se cambia aquí.

export type Mode = "simulacion" | "semiautomatico" | "automatico";

export interface Position {
  symbol: string;
  asset_class: string;
  quantity: number;
  avg_price: number;
  last_price: number;
  stop: number | null;
  /** «fixed» o «trailing» (sigue al precio y nunca va hacia atrás). Ausente en motores anteriores a la 0.3.25. */
  stop_kind?: "fixed" | "trailing" | null;
  /** Velas con las que opera el activo: «15m», «30m», «1h», «1d». Ausente en motores anteriores. */
  velas?: string | null;
}

export interface PendingOrder {
  symbol: string;
  direction: string;
  submitted_at: string;
}

export interface EngineStatus {
  as_of: string;
  mode: string;
  equity: number;
  cash: number;
  allocated_capital: number;
  peak_equity: number;
  day_start_equity: number;
  drawdown: number;
  daily_pnl: number;
  kill_switch: { active: boolean; reason: string | null };
  positions: Position[];
  pending_orders: PendingOrder[];
  last_step: { fills: number; decisions: number };
}

export interface Status {
  motor: EngineStatus | null;
  modo: Mode;
  modo_aplicado: boolean;
  ordenes_sin_aplicar: number;
}

export interface CurvePoint {
  at: string;
  equity: number;
  cash: number;
  capital_asignado: number;
  drawdown: number;
}

export interface Curve {
  total: number;
  puntos: CurvePoint[];
}

export interface Instrument {
  symbol: string;
  asset_class: string;
  currency: string;
  exchange: string | null;
}

export interface SignalRecord {
  strategy_id: string;
  instrument: Instrument;
  generated_at: string;
  direction: string;
  strength: number;
  confidence: number;
  horizon: string;
  reason: string;
}

export interface DecisionEntry {
  tipo: "decision";
  /** Velas con las que se hizo: «15m», «30m», «1h», «1d». Ausente en servidores anteriores. */
  velas?: string | null;
  at: string;
  simbolo: string;
  decided_at: string;
  mode: string;
  notes: string;
  verdict: {
    decision: string;
    approved_quantity: number;
    reasons: string[];
    estimated_costs: number;
    checks: Record<string, boolean>;
    proposal: {
      instrument: Instrument;
      direction: string;
      probability: number;
      proposed_fraction: number;
      stop_distance: number;
      stop_kind: string;
      reason: string;
      contributing_signals: SignalRecord[];
    };
  };
}

export interface FillEntry {
  tipo: "fill";
  /** Velas con las que se hizo: «15m», «30m», «1h», «1d». Ausente en servidores anteriores. */
  velas?: string | null;
  at: string;
  simbolo: string;
  instrument: Instrument;
  filled_at: string;
  quantity: number;
  price: number;
  costs: number;
}

export interface NoteEntry {
  tipo: "note";
  at: string;
  simbolo: string | null;
  mensaje: string;
}

export interface EquityEntry {
  tipo: "equity";
  at: string;
  simbolo: null;
  equity: number;
  cash: number;
  drawdown: number;
}

export type JournalEntry = DecisionEntry | FillEntry | NoteEntry | EquityEntry;
export type JournalKind = JournalEntry["tipo"];

export interface Journal {
  total: number;
  entradas: JournalEntry[];
}

export interface Strategy {
  id: string;
  parametros: Record<string, unknown>;
  peso_ml: number | null;
}

export interface BacktestJob {
  id: string;
  estado: "en_marcha" | "terminado" | "error";
  empezado: string;
  argumentos: string[];
  carpeta: string;
  informe: string;
  error: string;
}

export interface BacktestRequest {
  desde: string;
  hasta: string | null;
  simbolos: string[] | null;
  capital: number | null;
}

// --- estadísticas del agente (GET /estadisticas) ---------------------------------------------------------------

export interface StatGroup {
  operaciones: number;
  ganadoras: number;
  perdedoras: number;
  acierto: number | null;
  resultado_neto: number | null;
  ganancias: number | null;
  perdidas: number | null;
  profit_factor: number | "inf" | null;
  esperanza: number | null;
  costes: number | null;
}

export interface StatsSummary extends StatGroup {
  abiertas: number;
  ganancia_media: number | null;
  perdida_media: number | null;
  ratio_ganancia_perdida: number | null;
  mejor: number | null;
  peor: number | null;
  racha_ganadora: number;
  racha_perdedora: number;
  duracion_media_horas: number | null;
  costes_totales: number | null;
  ejecuciones: number;
}

export interface StrategyStats {
  id: string;
  a_favor: StatGroup;
  en_contra: number;
  neutral: number;
  acierto_voto: number | null;
  votos_juzgados: number;
}

export interface ClosedTrade {
  /** Velas con las que se hizo: «15m», «30m», «1h», «1d». Ausente en servidores anteriores. */
  velas?: string | null;
  simbolo: string;
  direccion: string;
  abierta: string;
  cerrada: string;
  resultado_neto: number | null;
  resultado_bruto: number | null;
  costes: number | null;
  rentabilidad: number | null;
  votos: Record<string, "a_favor" | "en_contra" | "neutral">;
}

export interface Stats {
  desde: string | null;
  resumen: StatsSummary;
  cuenta: {
    rentabilidad: number | null;
    max_drawdown: number | null;
    sharpe: number | null;
    sortino: number | null;
    periodos_por_anio: number | null;
    desde: string | null;
    hasta: string | null;
  };
  decisiones: { total: number; approve: number; reduce: number; block: number };
  por_activo: (StatGroup & { simbolo: string })[];
  por_mes: (StatGroup & { mes: string })[];
  por_direccion: (StatGroup & { direccion: string })[];
  por_estrategia: StrategyStats[];
  atribuidas: number;
  operaciones: ClosedTrade[];
}

// --- chat con el agente (GET/POST /chat) ------------------------------------------------------------------------

export interface ChatAvailability {
  disponible: boolean;
  motivo: string | null;
  modelo?: string;
  gastado_mes?: number;
  presupuesto_mes?: number;
}

export interface ChatMessage {
  rol: "usuario" | "agente";
  texto: string;
  at: string;
  error?: boolean;
}

export interface ChatReply {
  respuesta: string;
  modelo: string;
  coste_usd: number;
  gastado_mes: number;
  presupuesto_mes: number;
}

// --- gráficos (GET /activos, /velas, /montecarlo) ---------------------------------------------------------------

export interface Asset {
  simbolo: string;
  clase: string;
  abierta: boolean;
}

export interface Candle {
  t: number; // segundos UNIX (cierre de la vela)
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
}

export interface CandleData {
  simbolo: string;
  clase: string;
  velas: Candle[];
  ejecuciones: { t: number; cantidad: number; precio: number; costes: number }[];
  operaciones: {
    direccion: string;
    entrada: number;
    salida: number;
    precio_entrada: number;
    resultado_neto: number | null;
    stop_inicial: number | null;
    tipo_stop: string | null;
  }[];
  abierta: boolean;
  stop_actual: number | null;
  decisiones: {
    t: number;
    direccion: string;
    veredicto: string;
    probabilidad: number;
    motivo: string;
    votos: { estrategia: string; voto: string; fuerza: number }[];
  }[];
}

export interface FanPoint {
  paso: number;
  p5: number;
  p25: number;
  p50: number;
  p75: number;
  p95: number;
}

export interface TradesMonteCarlo {
  operaciones: number;
  simulaciones?: number;
  capital?: number;
  futuras?: number;
  abanico?: FanPoint[];
  caminos?: number[][];
  final?: { p5: number; p25: number; p50: number; p75: number; p95: number; prob_perder: number };
  histograma?: { desde: number; hasta: number; n: number }[];
  drawdown?: {
    real: number;
    media: number;
    p50: number;
    p90: number;
    p95: number;
    p99: number;
    limite: number | null;
    prob_superar_limite: number | null;
    prob_ruina: number;
  };
}

export interface AssetMonteCarlo {
  simbolo?: string;
  retornos: number;
  ultimo?: number;
  ultimo_t?: number;
  horizonte?: number;
  stop?: number;
  probabilidad?: number;
  resultado_medio?: number;
  prob_stop?: number;
  simulaciones?: number;
  abanico?: FanPoint[];
  caminos?: number[][];
}

export interface SavedRun {
  nombre: string;
  fecha: string;
  tamano: number;
}

/** Respuesta de `GET /analisis/grafico/{instrumento}` (S37): los dibujos que calcula el motor. */
export interface AnalisisGrafico {
  simbolo: string;
  marco: "1h" | "1d";
  as_of: string;
  t_ultima: number;
  paso_segundos: number;
  ultimo_precio: number;
  mercado: { tipo: string | null; etiqueta: string; encajan: string[]; resumen: string | null; motivo?: string };
  niveles: {
    id: string;
    tipo: "soporte" | "resistencia";
    origen: string;
    precio: number;
    bajo: number;
    alto: number;
    toques: number;
    con_volumen: boolean;
    t_desde: number;
    etiqueta: string;
  }[];
  liquidez: { id: string; lado: "buyside" | "sellside"; precio: number; t: number; etiqueta: string }[];
  idea: {
    hay: boolean;
    motivo?: string;
    direccion?: string;
    entrada?: number;
    stop?: number;
    objetivo?: number;
    stop_pct?: number;
    objetivo_pct?: number;
    beneficio_riesgo?: number;
    probabilidad?: number;
    horizonte_velas?: number;
    resumen?: string;
  };
  cajas: {
    id: string;
    tipo: "objetivo" | "stop" | "entrada";
    color: "verde" | "rojo" | "gris";
    precio_desde: number;
    precio_hasta: number;
    paso_desde: number;
    paso_hasta: number;
    etiqueta: string;
  }[];
  camino: {
    horizonte: number;
    simulaciones: number;
    mediana_final: number;
    puntos: { paso: number; t: number; precio: number }[];
  } | null;
  texto: string;
  texto_origen: "plantilla" | "claude";
  pregunta: string | null;
  aviso: string;
}

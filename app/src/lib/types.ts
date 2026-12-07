// Formas de las respuestas de la API local (product_api/app.py). Si la API cambia, se cambia aquí.

export type Mode = "simulacion" | "semiautomatico" | "automatico";

export interface Position {
  symbol: string;
  asset_class: string;
  quantity: number;
  avg_price: number;
  last_price: number;
  stop: number | null;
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

// Tipos de las rutas de S7e (product_api/funcional.py y validacion.py). Si la API cambia, se cambia aquí.

export type EngineState = "vivo" | "esperando_mercado" | "parado" | "sin_datos";

export interface Health {
  ahora: string;
  motor: {
    estado: EngineState;
    texto: string;
    peligro: boolean;
    ultimo_paso: string | null;
    minutos_desde_ultimo_paso: number | null;
    intervalo_minutos: number;
    mercado_abierto: boolean | null;
    ultimas_acciones: { fills: number; decisions: number } | null;
  };
  velas: { simbolo: string; ultima_vela: string | null; antiguedad_horas: number | null; atrasada: boolean; texto: string }[];
  ibkr: { modo: string | null; host?: string; puerto?: number; puerto_abierto: boolean | null; texto: string };
  candado: { existe: boolean; atascado: boolean; texto: string; propietario?: string; desde?: string };
  kill_switch: { activo: boolean; motivo: string | null };
  ultima_bloqueada: { at: string; simbolo: string; motivos: string[] } | null;
  problemas: string[];
  ok: boolean;
}

export interface DecisionDetail {
  decision: { decided_at: string; simbolo: string; mode: string; notes: string };
  version_modelo: number | null;
  votos: {
    estrategia: string;
    direccion: string;
    fuerza: number;
    confianza: number;
    horizonte: string;
    motivo: string;
    peso_ml: number | null;
  }[];
  director: {
    probabilidad_final: number;
    votacion: {
      puntuacion: number;
      probabilidad: number;
      grupos: { estrategias: string[]; voto: number; peso_correlacion: number }[];
    } | null;
    monte_carlo: { horizonte: string; probabilidad: number; media: number; toca_stop: number } | null;
    limita?: "monte_carlo" | "votacion" | "igual";
    texto: string;
  };
  riesgo: {
    veredicto: string;
    motivos: string[];
    cantidad_aprobada: number;
    costes_estimados: number;
    checks: { clave: string; superado: boolean }[];
  };
  ejecucion: {
    ejecuciones: { at: string; cantidad: number; precio: number; costes: number }[];
    costes_totales: number | null;
    operacion: { neto: number | null; bruto: number | null; costes: number | null } | null;
  };
}

export interface CompareMetrics {
  rentabilidad: number | null;
  max_drawdown: number | null;
  sharpe: number | null;
  sortino: number | null;
  operaciones: number;
  acierto: number | null;
  resultado_neto: number | null;
  profit_factor: number | "inf" | null;
  esperanza: number | null;
  costes: number | null;
}

export interface Comparison {
  backtests: { nombre: string; curva: { at: string; valor: number | null }[]; metricas: CompareMetrics }[];
}

export interface WeeklyTrade {
  simbolo: string;
  cerrada: string;
  neto: number | null;
}

export interface WeeklyReport {
  desde: string;
  hasta: string;
  operaciones: number;
  ganadoras: number;
  resultado_neto: number | null;
  costes: number | null;
  cuenta: { inicio: number | null; fin: number | null; max_drawdown: number | null };
  decisiones: { total: number; approve: number; reduce: number; block: number };
  mejores: WeeklyTrade[];
  peores: WeeklyTrade[];
  aprendizaje: {
    versiones: { version: number; aprobada: boolean; nota: string; pesos: Record<string, number>; cambios: Record<string, number> }[];
    texto: string;
  };
  texto: string;
  poca_muestra: boolean;
}

export interface ValidationJob {
  id: string;
  estado: "en_marcha" | "terminado" | "error";
  empezado: string;
  terminado: string | null;
  argumentos: string[];
  progreso: number | null;
  paso: string;
  lineas: string[];
  informe: string | null;
  aviso_internet: boolean;
  error: string;
}

export interface ValidationRequest {
  descargar: boolean;
  rapido: boolean;
  estrategias: string[] | null;
}

export type ExportKind = "diario" | "operaciones" | "estadisticas";

// --- panel semanal por estrategia (product_api/panel_estrategias.py) ---

export interface PanelTally {
  operaciones: number;
  ganadoras: number;
  bruto: number | null;
  costes: number | null;
  neto: number | null;
  costes_pb: number | null;
}

export type StrategyState = "base" | "aprobada" | "plazo_veto" | "vetada" | "banquillo" | "no_vota";
export type StrategyVerdict = "gana" | "pierde" | "sin_ventaja_clara" | "pocos_datos";

export interface PanelStrategy {
  id: string;
  vota: boolean;
  estado: StrategyState;
  motivo_banquillo: string | null;
  validacion: { marco: string; aprobada: boolean; fecha: string; motivo: string }[];
  semana: PanelTally;
  total: PanelTally & { r_medio: number | null; t: number | null };
  semanas: { hasta: string; neto: number | null }[];
  veredicto: StrategyVerdict;
}

export interface WeeklyPanel {
  desde: string;
  hasta: string;
  minimo_operaciones: number;
  semana: PanelTally;
  total: PanelTally;
  estrategias: PanelStrategy[];
  sin_atribuir: PanelTally | null;
  por_marco: (PanelTally & { marco: string })[];
  texto: string;
}

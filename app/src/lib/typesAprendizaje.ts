// Tipos de GET /aprendizaje* (S7d): cómo aprende el bot. Solo lectura.

export interface ModelVersion {
  version: number;
  entrenado: string;
  fin_datos: string;
  operaciones: number;
  aprobada: boolean;
  en_uso: boolean;
  perdida_modelo: number | null;
  perdida_referencia: number | null;
  /** Pérdida de la referencia − pérdida del modelo: positivo = el modelo falla menos que la tasa de acierto sola. */
  mejora: number | null;
  nota: string;
  pesos: Record<string, number | null>;
}

export interface ModelsInfo {
  activado: boolean;
  versiones: ModelVersion[];
  en_uso: number | null;
  error: string | null;
}

export interface WeightSeries {
  id: string;
  puntos: { version: number; entrenado: string; peso: number | null }[];
}

export interface WeightRow {
  id: string;
  peso: number;
  anterior: number | null;
  cambio: number | null;
}

export interface NextRetrain {
  ultima_version: number | null;
  fecha_prevista: string | null;
  dias_restantes: number | null;
  cada_operaciones: number;
  cada_dias: number;
  operaciones_cerradas: number;
  operaciones_minimas: number;
  faltan_operaciones: number;
  toca_ya: boolean;
  texto: string;
}

export interface MonthlyAccuracy {
  meses: string[];
  estrategias: {
    id: string;
    meses: { mes: string; acierto: number; votos: number }[];
    tendencia: "mejora" | "empeora" | "estable" | null;
  }[];
}

export interface LearningSummary {
  ahora: string;
  ml: { activado: boolean; min_operaciones: number; reentreno_cada_dias: number; error: string | null };
  modelo_en_uso: ModelVersion | null;
  aviso_sin_modelo: string | null;
  versiones: number;
  pesos: { series: WeightSeries[]; en_uso: WeightRow[] };
  proximo_reentreno: NextRetrain;
  acierto_mensual: MonthlyAccuracy;
  pruebas: {
    n_pruebas: number;
    sharpe_deflactado: number | null;
    sobreajuste: boolean;
    avisos: string[];
    texto: string;
  };
  propuestas: { total: number; pendiente: number; validada: number; rechazada: number };
}

export interface TrialsInfo {
  n_pruebas: number;
  n_lineas: number;
  mejor: { estrategia: string; sharpe_anual: number | null; registrada: string; notas: string } | null;
  sharpe_deflactado: number | null;
  serie: { n_pruebas: number; registrada: string; mejor_sharpe: number | null; sharpe_deflactado: number | null }[];
  por_estrategia: { id: string; n_pruebas: number; mejor_sharpe: number | null }[];
  sobreajuste: boolean;
  avisos: string[];
  texto: string;
  error: string | null;
}

export type ProposalState = "pendiente" | "validada" | "rechazada";

export interface Proposal {
  creada: string | null;
  modelo: string | null;
  estrategia: string;
  parametros: Record<string, number>;
  actuales: Record<string, number | null>;
  motivo: string;
  estado: ProposalState;
  validacion: unknown;
}

export interface ProposalsInfo {
  total: number;
  pendiente: number;
  validada: number;
  rechazada: number;
  ilegibles: number;
  propuestas: Proposal[];
}

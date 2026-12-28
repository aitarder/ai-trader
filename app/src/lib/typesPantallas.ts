// Tipos de las pantallas de S30 (product_api/pantallas.py).

export interface Voto {
  estrategia: string;
  direccion: string;
  fuerza: number | null;
  confianza: number | null;
  motivo: string;
}

export interface FilaMercado {
  simbolo: string;
  precio: number | null;
  posicion: number;
  decidido: string | null;
  direccion: string | null;
  probabilidad: number | null;
  veredicto: string | null;
  motivo: string | null;
  motivos_riesgo: string[];
  votos: Voto[];
}

export interface Mercado {
  actualizado: string;
  activos: FilaMercado[];
}

export interface Escaner {
  activo: boolean;
  explicacion?: string;
  sesion?: string;
  actualizado?: string;
  lineas_usadas?: number;
  lineas_max?: number;
  activos: { simbolo: string; clase: string; motivo: string }[];
  fuera: string[];
  avisos?: string[];
}

export interface Limite {
  nombre: string;
  limite: number;
  usado: number | null;
  explicacion: string;
}

export interface Riesgo {
  capital_asignado: number;
  equity: number;
  mal_dia: {
    si_saltan_todos_los_stops: number;
    peor_dia_historico_5pct: number | null;
    sin_stop: string[];
    explicacion: string;
  };
  posiciones: { simbolo: string; valor: number; peso: number | null; stop: number | null; perdida_si_salta_el_stop: number | null }[];
  limites: Limite[];
  cortos_permitidos: boolean;
  operaciones_max_dia: number | null;
}

export interface ColumnaPaperReal {
  nombre: string;
  tipo: "paper" | "paper_interno" | "real";
  nota: string | null;
  datos: {
    resumen: Record<string, number | string | null>;
    cuenta: Record<string, number | string | null>;
    decisiones: Record<string, number>;
  } | null;
}

export type ComparadoCon = "pronto" | "igual" | "mejor" | "peor";

export interface MedidaMarcador {
  demo: number | null;
  esperado: number | null;
  resultado: ComparadoCon;
}

/** GET /marcador (product_api/marcador.py): operaciones de la demo y si va como la historia. */
export interface Marcador {
  operaciones: number;
  objetivo: number;
  minimo_para_comparar: number;
  anteriores: number;
  velas: string[];
  neto: number | null;
  costes: number | null;
  medidas: Record<"r_medio" | "acierto" | "neto_pct", MedidaMarcador>;
  resultado: ComparadoCon;
  historia_gana: boolean | null;
  veredicto: "pronto" | "bien" | "mal" | "sin_ventaja" | "listo";
  titulo: string;
  texto: string;
  dias_restantes: number | null;
  origen: string;
}

// Pantalla «Por qué» (GET /justificaciones, product_api/justificaciones.py): textos ya en lenguaje sencillo.

export interface VotoSencillo {
  estrategia: string;
  que_mira: string;
  detalle: string;
}

export type TipoJustificacion = "compra" | "venta" | "no_entra";

export interface Justificacion {
  at: string;
  simbolo: string;
  tipo: TipoJustificacion;
  accion: string;
  que: string;
  titular: string;
  puntos: string[];
  a_favor: VotoSencillo[];
  en_contra: VotoSencillo[];
  probabilidad: number | null;
  detalle_tecnico: string;
  /** Velas con las que se hizo: «15m», «30m», «1h», «1d». Ausente en servidores anteriores. */
  velas?: string | null;
  resultado: { neto: number; cerrada: string; texto: string } | null;
}

export interface Holdeo {
  simbolo: string;
  lado: "largo" | "corto";
  cantidad: number;
  precio_medio: number;
  precio_actual: number | null;
  stop: number | null;
  cambio: number | null;
  titular: string;
  que: string;
  puntos: string[];
  por_que_sigue: string[];
  cuando_sale: string[];
  a_favor: VotoSencillo[];
  cambios_recientes: string[];
  desde: string | null;
  /** Velas con las que se hizo: «15m», «30m», «1h», «1d». Ausente en servidores anteriores. */
  velas?: string | null;
}

export interface Justificaciones {
  mantener: Holdeo[];
  conteo: Record<TipoJustificacion | "mantener", number>;
  total: number;
  eventos: Justificacion[];
}

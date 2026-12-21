// Apartado Noticias (product_api/noticias.py).

export type TipoNoticia = "analistas" | "resultados" | "fusiones" | "legal" | "macro" | "oficial" | "movimiento" | "otras";
export type Tono = "positiva" | "negativa" | "neutra";

export interface Noticia {
  id: string;
  titular: string;
  resumen: string;
  hora: string;
  llegada: string | null;
  fuentes: string[];
  simbolos: string[];
  url: string;
  tipo: TipoNoticia;
  tono: Tono;
  importancia: number;
  sentimiento_ibkr: number | null;
  en_cartera: boolean;
  explicacion: string;
}

export interface FuenteNoticias {
  id: string;
  nombre: string;
  estado: "activa" | "sin_clave" | "sin_datos" | "error" | "pendiente";
  detalle: string;
  noticias: number;
  hora: string | null;
}

export interface Consenso {
  simbolo: string;
  periodo: string;
  compra_fuerte: number;
  compra: number;
  mantener: number;
  venta: number;
  venta_fuerte: number;
  resumen: string;
}

export interface ProximoResultado {
  simbolo: string;
  fecha: string;
  hora: string;
  eps_estimado: number | null;
}

export interface Comparativa {
  que: string;
  estado: "igual" | "casi" | "parcial" | "no";
  detalle: string;
}

export interface NoticiasData {
  actualizado: string | null;
  actualizando: boolean;
  total: number;
  noticias: Noticia[];
  tipos: Record<TipoNoticia, number>;
  cartera: string[];
  fuentes: FuenteNoticias[];
  consenso: Consenso[];
  proximos_resultados: ProximoResultado[];
  comparativa: Comparativa[];
}

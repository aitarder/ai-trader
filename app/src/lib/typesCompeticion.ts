// Competición de bots simulados (product_api/competicion.py y engine/competition_score.py).

export interface PuntoCarrera {
  dia: string; // AAAA-MM-DD
  valor: number; // base 100 = dinero al empezar
}

export interface PerfilCarrera {
  id: string;
  nombre: string;
  que_cambia: string;
  capital: number;
  equity: number;
  rentabilidad: number;
  hoy: number | null;
  caida_maxima: number;
  operaciones: number;
  ganadoras: number;
  costes: number;
  abiertas: { simbolo: string; cantidad: number; entrada: number; precio: number }[];
  curva: PuntoCarrera[];
}

export interface Clasificacion {
  actualizado: string;
  desde: string | null;
  hasta: string | null;
  sesiones: number;
  veredicto: "sin_empezar" | "pronto" | "puede_ser_suerte" | "claro";
  texto: string;
  perfiles: PerfilCarrera[]; // del primero al último
  referencias: { id: string; nombre: string; curva: PuntoCarrera[] }[];
}

export interface Competicion {
  encendida: boolean;
  simulando: boolean;
  problema: string | null;
  clasificacion: Clasificacion | null;
  versiones: { id: string; nombre: string; que_cambia: string }[];
}

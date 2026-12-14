// Tipos de la seguridad de la app (S27).

export interface PinStatus {
  activo: boolean;
  minutos_inactividad: number | null;
  espera_segundos: number;
  fallos: number;
  longitud: { min: number; max: number };
}

export interface TeamKey {
  usuario: string;
  origen: "app" | "configuracion";
  creada: string | null;
  estado: "activa" | "revocada";
  revocada?: string | null;
  gestionable: boolean;
  ultimo_uso: string | null;
  desde: string | null;
}

export interface SecurityEvent {
  id: string;
  at: string;
  usuario: string;
  accion: string;
  detalle: Record<string, unknown>;
}

export type IntegrityState = "ok" | "modificado" | "sin_manifiesto" | "manifiesto_invalido";

export interface Integrity {
  estado: IntegrityState;
  texto: string;
  comprobado: string;
  total: number;
  modificados: string[];
  faltan: string[];
}

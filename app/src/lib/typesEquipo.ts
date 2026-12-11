// Tipos del modo equipo (S23): lo que devuelve /equipo/*.

export type NoteKind = "decision" | "backtest" | "estrategia" | "activo";

export const NOTE_KIND_LABEL: Record<NoteKind, string> = {
  decision: "Decisión del diario",
  backtest: "Backtest",
  estrategia: "Estrategia",
  activo: "Activo",
};

export interface TeamMe {
  usuario: string;
  modo_equipo: boolean;
  equipo: string[];
  tipos_nota: NoteKind[];
}

export interface Connected {
  usuario: string;
  pantalla: string | null;
  visto: string;
  hace_segundos: number;
}

export interface Activity {
  id: string;
  at: string;
  usuario: string;
  accion: string;
  detalle: Record<string, unknown>;
}

export interface TeamNote {
  id: string;
  autor: string;
  creada: string;
  editada: string | null;
  texto: string;
  tipo: NoteKind | null;
  ref: string | null;
  archivada: boolean;
}

export const ACTION_LABEL: Record<string, string> = {
  modo: "Cambió el modo",
  capital: "Cambió el capital",
  kill_switch_on: "Activó el kill-switch",
  kill_switch_off: "Desactivó el kill-switch",
  backtest: "Lanzó un backtest",
  validacion: "Lanzó una validación",
  chat: "Preguntó al agente",
  nota: "Escribió una nota",
};

/** Resumen corto del detalle de una acción para la lista de actividad. */
export function activityDetail(a: Activity): string {
  const d = a.detalle;
  const text = (k: string) => (typeof d[k] === "string" || typeof d[k] === "number" ? String(d[k]) : "");
  switch (a.accion) {
    case "modo":
      return text("modo");
    case "capital":
      return text("valor") ? `${text("valor")} USD` : "";
    case "kill_switch_on":
      return text("motivo");
    case "kill_switch_off":
      return text("quien") ? `lo reanuda ${text("quien")}` : "";
    case "backtest":
      return [text("desde"), text("hasta")].filter(Boolean).join(" → ");
    case "validacion":
      return d.rapido === true ? "rápida" : "completa";
    case "chat":
      return text("pregunta");
    case "nota":
      return text("texto");
    default:
      return "";
  }
}

/** Iniciales para el avatar: «carlos» → «CA»; «sebas» → «SE». */
export function initials(name: string): string {
  return name.replace(/[^a-zA-Z0-9]/g, "").slice(0, 2).toUpperCase() || "?";
}

// S23b: crear el equipo e invitar desde la app.

export interface TeamState {
  hay_equipo: boolean;
  nombre_equipo: string | null;
}

export interface TeamJoined {
  token: string;
  usuario: string;
}

export interface Invite {
  codigo: string;
  creada_por: string;
  creada: string;
  caduca: string;
  usada_por: string | null;
  estado: "activa" | "usada" | "caducada" | "revocada";
}

export interface Member {
  usuario: string;
  origen: "app" | "configuracion";
  desde: string | null;
}

/** «K7MQ4XPD» → «K7MQ-4XPD» (solo para leerlo mejor; el servidor acepta con o sin guion). */
export function showCode(code: string): string {
  return code.length === 8 ? `${code.slice(0, 4)}-${code.slice(4)}` : code;
}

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
  analisis_grafico: "Analizó un gráfico",
  config_bot: "Cambió la configuración del bot",
  config_estrategia: "Encendió o apagó una estrategia",
  conexiones: "Cambió las conexiones",
  conexiones_secreto: "Guardó una clave",
  motor_arrancar: "Arrancó el motor",
  motor_parar: "Paró el motor",
  motor_reiniciar: "Reinició el motor",
  gateway_preparar: "Preparó el inicio de IB Gateway",
  gateway_instalar: "Instaló IB Gateway",
  gateway_arrancar: "Arrancó IB Gateway",
  gateway_parar: "Paró IB Gateway",
  gateway_reiniciar: "Reinició IB Gateway",
  tailscale_instalar: "Instaló Tailscale",
  bot_local_config: "Cambió «Este ordenador es el bot»",
  importar_bot: "Trajo un bot de otra carpeta",
  miembro_quitado: "Quitó a un miembro",
  llave_revocada: "Revocó una llave",
  llave_renovada: "Renovó una llave",
  pin_creado: "Puso el PIN",
  pin_cambiado: "Cambió el PIN",
  pin_quitado: "Quitó el PIN",
  pin_fallido: "Falló el PIN",
  pin_bloqueado: "Probó el PIN durante la espera",
  integridad_ok: "Comprobó los archivos de la app",
  integridad_modificada: "Encontró archivos de la app modificados",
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
    case "analisis_grafico":
      return text("instrumento");
    case "config_bot":
    case "conexiones":
      return Array.isArray(d.campos) ? d.campos.join(", ") : "";
    case "conexiones_secreto":
      return text("nombre");
    case "config_estrategia":
      return `${text("estrategia")}: ${d.activa === true ? "encendida" : "apagada"}`;
    case "miembro_quitado":
    case "llave_revocada":
    case "llave_renovada":
      return text("usuario");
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

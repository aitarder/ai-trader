import type { Integrity, PinStatus, SecurityEvent, TeamKey } from "./typesSeguridad";

// Datos ficticios del modo demostración para la seguridad (S27). El PIN de la demo vive solo en memoria.

let pin: { pin: string; minutos: number } | null = null;
let revoked = false;
const events: SecurityEvent[] = [];

function status(): PinStatus {
  return { activo: pin !== null, minutos_inactividad: pin?.minutos ?? null, espera_segundos: 0, fallos: 0, longitud: { min: 4, max: 12 } };
}

function log(accion: string, now: number): void {
  events.unshift({ id: String(now) + accion, at: new Date(now).toISOString(), usuario: "carlos", accion, detalle: {} });
}

export function demoSeguridadRequest(method: string, url: URL, body: Record<string, unknown>, now: number): unknown {
  const route = `${method} ${url.pathname}`;
  if (route === "GET /seguridad/pin") return status();
  if (route === "POST /seguridad/pin") {
    pin = { pin: String(body.pin ?? ""), minutos: Number(body.minutos_inactividad ?? 5) };
    log("pin_creado", now);
    return status();
  }
  if (route === "PUT /seguridad/pin") {
    if (!pin || body.actual !== pin.pin) throw new Error("PIN incorrecto");
    pin = { pin: String(body.nuevo ?? ""), minutos: pin.minutos };
    log("pin_cambiado", now);
    return status();
  }
  if (route === "PUT /seguridad/pin/inactividad") {
    if (!pin || body.actual !== pin.pin) throw new Error("PIN incorrecto");
    pin.minutos = Number(body.minutos_inactividad);
    return status();
  }
  if (route === "POST /seguridad/pin/quitar") {
    if (!pin || body.pin !== pin.pin) throw new Error("PIN incorrecto");
    pin = null;
    log("pin_quitado", now);
    return status();
  }
  if (route === "POST /seguridad/pin/verificar") {
    if (pin && body.pin !== pin.pin) {
      log("pin_fallido", now);
      throw new Error("PIN incorrecto");
    }
    return { ok: true, ...status() };
  }
  if (route === "GET /seguridad/eventos") return { total: events.length, eventos: events };
  if (route === "GET /seguridad/integridad") {
    const i: Integrity = { estado: "ok", texto: "Los 159 archivos de la app coinciden con el instalador.", comprobado: new Date(now).toISOString(), total: 159, modificados: [], faltan: [] };
    return i;
  }
  if (route === "GET /equipo/llaves") {
    const llaves: TeamKey[] = [
      { usuario: "carlos", origen: "app", creada: new Date(now - 9 * 86_400_000).toISOString(), estado: "activa", gestionable: true, ultimo_uso: new Date(now - 60_000).toISOString(), desde: "100.64.0.2" },
      { usuario: "sebas", origen: "app", creada: new Date(now - 8 * 86_400_000).toISOString(), estado: revoked ? "revocada" : "activa", gestionable: true, ultimo_uso: new Date(now - 3_600_000).toISOString(), desde: "100.64.0.3" },
    ];
    return { yo: "carlos", llaves };
  }
  if (route === "DELETE /equipo/llaves/sebas") {
    revoked = true;
    log("llave_revocada", now);
    return { ok: true, revocada: "sebas" };
  }
  if (route === "POST /equipo/llaves/sebas/renovar") {
    revoked = false;
    log("llave_renovada", now);
    return { token: "demo-token-nuevo-0000", usuario: "sebas" };
  }
  return undefined;
}

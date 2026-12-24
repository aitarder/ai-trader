import { useCallback, useEffect, useRef, useState } from "react";
import { demoRequest } from "./demo";
import { useSettings, type Settings } from "./settings";

// Cliente de la API local. La app solo lee y manda órdenes de control (kill-switch, capital, modo, backtests):
// nunca habla con el broker. En modo demostración las respuestas salen de lib/demo.ts (datos ficticios).

export type ApiErrorKind = "sin_conexion" | "token" | "peticion";

export class ApiError extends Error {
  constructor(
    readonly kind: ApiErrorKind,
    message: string,
    readonly status?: number,
  ) {
    super(message);
  }
}

// Plazos en milisegundos. Con el motor apagado la respuesta («no se puede conectar») es inmediata: el plazo solo
// cuenta cuando sí hay alguien al otro lado y tarda, y ahí cortar pronto es dar por fallido algo que sí se hizo.
/** Lo que se pregunta cada pocos segundos (el estado, el PIN): si no contesta en esto, es que no hay conexión. */
export const PING_TIMEOUT_MS = 8_000;
/** Lecturas: las que calculan (Monte Carlo, listo para real, integridad) tardan varios segundos en la Surface. */
export const READ_TIMEOUT_MS = 30_000;
/** Órdenes que el servidor solo apunta. Corto a propósito: con mala red, el kill-switch tiene que avisar pronto. */
export const WRITE_TIMEOUT_MS = 15_000;
/** Órdenes que esperan a otro programa: parar o arrancar el motor, preparar el Gateway, traer el bot… */
export const SLOW_TIMEOUT_MS = 180_000;
/** Respuestas de Claude: el servidor le da hasta 5 minutos. */
export const CLAUDE_TIMEOUT_MS = 320_000;

export interface ApiInit {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  timeoutMs?: number;
  /** Para dejar de esperar una respuesta que ya no hace falta. */
  signal?: AbortSignal;
}

/** Cuerpo JSON de la respuesta; ``undefined`` si no lo es (al otro lado no está AI Trader) y ``null`` si va vacío. */
function parseBody(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

/** Error de la API con el mensaje del servidor, si lo trae. */
export function httpError(status: number, body: unknown): ApiError {
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  const own = detail && typeof detail === "object" ? (detail as { detail?: unknown }).detail : undefined; // S27: PIN
  // Un PIN mal puesto también es un 401, pero con su propio mensaje: el token está bien.
  if (status === 401 && typeof own !== "string") return new ApiError("token", "El token de la API no es correcto.", 401);
  if (typeof own === "string") return new ApiError("peticion", own, status);
  if (typeof detail === "string") return new ApiError("peticion", detail, status);
  if (Array.isArray(detail)) return new ApiError("peticion", "Algún dato no es válido.", status);
  return new ApiError("peticion", `Error ${status}`, status);
}

export async function apiRequest<T>(settings: Settings, path: string, init: ApiInit = {}): Promise<T> {
  const method = init.method ?? "GET";
  if (settings.demo) {
    return demoRequest<T>(method, path, init.body).catch((e: unknown) => {
      throw new ApiError("peticion", e instanceof Error ? e.message : String(e));
    });
  }

  const headers: Record<string, string> = { Accept: "application/json" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (settings.token.trim()) headers.Authorization = `Bearer ${settings.token.trim()}`;

  const control = new AbortController();
  const cancel = () => control.abort();
  if (init.signal?.aborted) cancel();
  init.signal?.addEventListener("abort", cancel);
  let late = false;
  const timer = setTimeout(
    () => {
      late = true;
      cancel();
    },
    init.timeoutMs ?? (method === "GET" ? READ_TIMEOUT_MS : WRITE_TIMEOUT_MS),
  );
  let res: Response;
  let text: string;
  try {
    res = await fetch(settings.apiUrl.replace(/\/+$/, "") + path, {
      method,
      headers,
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      signal: control.signal,
    });
    text = await res.text();
  } catch {
    if (late && method !== "GET") {
      // La orden salió y nadie ha dicho que no: decir «no se puede conectar» invitaba a repetirla.
      throw new ApiError("peticion", "El motor no ha contestado a tiempo. Puede que sí lo haya hecho: compruébalo antes de repetirlo.");
    }
    throw new ApiError("sin_conexion", late ? "El motor no ha contestado a tiempo." : "No se puede conectar con el motor.");
  } finally {
    clearTimeout(timer);
    init.signal?.removeEventListener("abort", cancel);
  }
  const body = parseBody(text);
  if (!res.ok) throw httpError(res.status, body);
  if (body === undefined) {
    throw new ApiError("peticion", "En esa dirección no contesta AI Trader. Revísala en Ajustes.", res.status);
  }
  return body as T;
}

/** Función para mandar órdenes con la configuración actual. */
export function useApiClient() {
  const { settings } = useSettings();
  return useCallback(<T>(path: string, init?: ApiInit) => apiRequest<T>(settings, path, init), [settings]);
}

export interface Resource<T> {
  data: T | null;
  error: ApiError | null;
  loading: boolean;
  refresh: () => void;
}

/**
 * Lee `path` y lo vuelve a leer cada `everyMs` (si se da). Al recargar conserva los datos anteriores (sin parpadeos)
 * y no pide nada mientras la ventana está oculta.
 */
export function useResource<T>(path: string | null, everyMs?: number, timeoutMs?: number): Resource<T> {
  const { settings } = useSettings();
  const { apiUrl, token, demo } = settings;
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const pending = useRef(false);
  const dataPath = useRef<string | null>(null); // de qué ruta son los datos que se enseñan

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  // Si cambia la conexión (URL, token o demo) o ya no hay nada que leer, se empieza de cero.
  useEffect(() => {
    setData(null);
    setError(null);
  }, [apiUrl, token, demo, path === null]);

  useEffect(() => {
    if (path === null) {
      setLoading(false);
      return;
    }
    const control = new AbortController(); // al cambiar de ruta o salir de la pantalla, lo que venía ya no importa
    pending.current = true;
    setLoading(true);
    apiRequest<T>(settings, path, { signal: control.signal, timeoutMs })
      .then((d) => {
        if (control.signal.aborted) return;
        dataPath.current = path;
        setData(d);
        setError(null);
      })
      .catch((e: unknown) => {
        if (control.signal.aborted) return;
        // Los datos que quedaban eran de otra consulta (otro activo, otro periodo): enseñarlos como si fueran de esta
        // engaña. Si son de esta misma, se conservan aunque la recarga falle.
        if (dataPath.current !== path) setData(null);
        setError(e instanceof ApiError ? e : new ApiError("peticion", String(e)));
      })
      .finally(() => {
        if (control.signal.aborted) return;
        pending.current = false;
        setLoading(false);
      });
    return () => {
      pending.current = false;
      control.abort();
    };
  }, [path, apiUrl, token, demo, tick]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!everyMs || path === null) return;
    // Si la lectura anterior sigue en camino se deja llegar: volver a pedir la tiraba, y con un servidor que tardara
    // más que el intervalo no llegaban datos nunca.
    const poll = () => {
      if (document.visibilityState === "visible" && !pending.current) refresh();
    };
    const timer = window.setInterval(poll, everyMs);
    document.addEventListener("visibilitychange", poll);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
    };
  }, [everyMs, path, refresh]);

  return { data, error, loading, refresh };
}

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

export async function apiRequest<T>(
  settings: Settings,
  path: string,
  init: { method?: "GET" | "POST" | "PUT" | "DELETE"; body?: unknown } = {},
): Promise<T> {
  const method = init.method ?? "GET";
  if (settings.demo) return demoRequest<T>(method, path, init.body);

  const headers: Record<string, string> = { Accept: "application/json" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (settings.token.trim()) headers.Authorization = `Bearer ${settings.token.trim()}`;

  let res: Response;
  try {
    res = await fetch(settings.apiUrl.replace(/\/+$/, "") + path, {
      method,
      headers,
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      signal: AbortSignal.timeout(8000),
    });
  } catch {
    throw new ApiError("sin_conexion", "No se puede conectar con el motor.");
  }
  if (res.status === 401) throw new ApiError("token", "El token de la API no es correcto.", 401);
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = "Algún dato no es válido.";
      else if (body.detail && typeof body.detail === "object" && typeof (body.detail as { detail?: unknown }).detail === "string")
        detail = (body.detail as { detail: string }).detail; // S27: errores del PIN (con la espera)
    } catch {
      /* respuesta sin JSON */
    }
    throw new ApiError("peticion", detail, res.status);
  }
  return (await res.json()) as T;
}

/** Función para mandar órdenes con la configuración actual. */
export function useApiClient() {
  const { settings } = useSettings();
  return useCallback(
    <T>(path: string, init?: { method?: "GET" | "POST" | "PUT" | "DELETE"; body?: unknown }) =>
      apiRequest<T>(settings, path, init),
    [settings],
  );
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
export function useResource<T>(path: string | null, everyMs?: number): Resource<T> {
  const { settings } = useSettings();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  // Si cambia la conexión (URL, token o demo) se empieza de cero.
  useEffect(() => {
    setData(null);
    setError(null);
  }, [settings.apiUrl, settings.token, settings.demo]);

  useEffect(() => {
    if (path === null) return;
    const id = ++seq.current;
    setLoading(true);
    apiRequest<T>(settings, path)
      .then((d) => {
        if (id !== seq.current) return;
        setData(d);
        setError(null);
      })
      .catch((e: unknown) => {
        if (id !== seq.current) return;
        setError(e instanceof ApiError ? e : new ApiError("peticion", String(e)));
      })
      .finally(() => {
        if (id === seq.current) setLoading(false);
      });
  }, [path, settings, tick]);

  useEffect(() => {
    if (!everyMs || path === null) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, everyMs);
    const onVisible = () => document.visibilityState === "visible" && refresh();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [everyMs, path, refresh]);

  return { data, error, loading, refresh };
}

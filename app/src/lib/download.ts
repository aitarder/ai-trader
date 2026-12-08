import { demoRequest } from "./demo";
import { ApiError } from "./api";
import type { Settings } from "./settings";

// Exportar a CSV (S7e): el motor genera el archivo (UTF-8, comas) y la app lo guarda con el navegador o, dentro
// de la app de escritorio, lo enseña para copiarlo o descargarlo (la app no tiene permisos de archivos).

export async function fetchText(settings: Settings, path: string): Promise<string> {
  if (settings.demo) return demoRequest<string>("GET", path, undefined);
  const headers: Record<string, string> = { Accept: "text/csv" };
  if (settings.token.trim()) headers.Authorization = `Bearer ${settings.token.trim()}`;
  let res: Response;
  try {
    res = await fetch(settings.apiUrl.replace(/\/+$/, "") + path, { headers, signal: AbortSignal.timeout(30_000) });
  } catch {
    throw new ApiError("sin_conexion", "No se puede conectar con el motor.");
  }
  if (res.status === 401) throw new ApiError("token", "El token de la API no es correcto.", 401);
  if (!res.ok) {
    let detail = `Error ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* sin JSON */
    }
    throw new ApiError("peticion", detail, res.status);
  }
  return res.text();
}

export function inTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** Descarga con un enlace temporal. El BOM al principio hace que Excel lea bien las tildes. */
export function saveCsv(name: string, text: string): void {
  const blob = new Blob(["﻿" + text.replace(/^﻿/, "")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function csvRows(text: string): number {
  return Math.max(0, text.replace(/^﻿/, "").split(/\r?\n/).filter((l) => l.length > 0).length - 1);
}

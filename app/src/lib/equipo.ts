import { useEffect } from "react";
import { apiRequest, useResource, type Resource } from "./api";
import { useSettings } from "./settings";
import type { Connected, NoteKind, TeamMe } from "./typesEquipo";

// Modo equipo (S23). Todo es opcional: si el servidor no tiene /equipo (versión antigua), estas lecturas fallan en
// silencio y la app se comporta como siempre.

/** Quién soy para el servidor (por mi token). `data` es null si el servidor no conoce el modo equipo. */
export function useTeamMe(): Resource<TeamMe> {
  return useResource<TeamMe>("/equipo/yo", 120_000);
}

/** Quién está conectado ahora (se refresca cada 15 s). */
export function useConnected(enabled: boolean): Resource<{ conectados: Connected[] }> {
  return useResource<{ conectados: Connected[] }>(enabled ? "/equipo/conectados" : null, 15_000);
}

/** Cuántas notas tiene cada elemento de un tipo (para el botón «Nota (2)»). `data` null = sin servidor de equipo. */
export function useNoteCounts(kind: NoteKind): Resource<{ tipo: NoteKind; conteos: Record<string, number> }> {
  return useResource<{ tipo: NoteKind; conteos: Record<string, number> }>(`/equipo/notas/conteo?tipo=${kind}`, 60_000);
}

/** Latido cada 30 s con la pantalla abierta (solo con la ventana visible y el modo equipo activo). */
export function useHeartbeat(enabled: boolean, screen: string): void {
  const { settings } = useSettings();
  useEffect(() => {
    if (!enabled) return;
    const beat = () => {
      if (document.visibilityState !== "visible") return;
      apiRequest(settings, "/equipo/latido", { method: "POST", body: { pantalla: screen } }).catch(() => {
        /* sin conexión: ya lo dice el resto de la app */
      });
    };
    beat();
    const timer = window.setInterval(beat, 30_000);
    document.addEventListener("visibilitychange", beat);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", beat);
    };
  }, [enabled, screen, settings]);
}

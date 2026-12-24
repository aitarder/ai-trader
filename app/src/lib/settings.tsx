import { DEFAULT_ALERTS, mergeAlerts, type AlertSettings } from "./alerts";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

// Preferencias de esta app en este ordenador (no se suben a ningún sitio). El token de la API se guarda aquí
// porque es local; el motor y las claves del broker nunca pasan por la app.

export type Theme = "sistema" | "claro" | "oscuro";

export interface Settings {
  apiUrl: string;
  token: string;
  /** S23: tu nombre en el equipo (solo para comprobar que el token es el tuyo; el servidor te identifica por el token). */
  user: string;
  theme: Theme;
  notifications: boolean;
  alerts: AlertSettings;
  demo: boolean;
}

/** Si la propia API sirve la app (http://127.0.0.1:8765 en el navegador), la API es ese mismo origen. */
function defaultApiUrl(): string {
  const loc = typeof window !== "undefined" ? window.location : null;
  // En la app de escritorio de Windows la página se sirve desde http://tauri.localhost: eso no es la API (S22).
  if (loc && loc.protocol.startsWith("http") && loc.port !== "1420" && !loc.hostname.endsWith("tauri.localhost")) {
    return loc.origin;
  }
  return "http://127.0.0.1:8765";
}

export const DEFAULT_API_URL = defaultApiUrl();

/** ¿Es la API de este mismo ordenador? (si no, la app mira el bot de otro: el del equipo). */
export function isLocalApi(url: string): boolean {
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(url.trim());
}

/** La dirección como la usa la app: sin espacios ni barra al final, y con «http://» aunque se haya escrito sin él. */
export function cleanApiUrl(text: string): string {
  const url = text.trim().replace(/\/+$/, "");
  return !url || /^[a-z]+:\/\//i.test(url) ? url : `http://${url}`;
}

const DEFAULTS: Settings = {
  apiUrl: DEFAULT_API_URL,
  token: "",
  user: "",
  theme: "oscuro", // 21-12: la app es negra y dorada; el tema claro (marfil y dorado) sigue en Ajustes
  notifications: true,
  alerts: DEFAULT_ALERTS,
  demo: false,
};

const KEY = "ai-trader.ajustes.v1";

function load(): Settings {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return DEFAULTS;
    const parsed = JSON.parse(raw) as Partial<Settings>;
    // S22: versiones anteriores pudieron guardar la dirección interna de la app de Windows como API.
    if (parsed.apiUrl && /^https?:\/\/tauri\.localhost/.test(parsed.apiUrl)) delete parsed.apiUrl;
    return { ...DEFAULTS, ...parsed, alerts: mergeAlerts(parsed.alerts) };
  } catch {
    return DEFAULTS;
  }
}

interface SettingsContextValue {
  settings: Settings;
  update: (patch: Partial<Settings>) => void;
}

const SettingsContext = createContext<SettingsContextValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [settings, setSettings] = useState<Settings>(load);

  const update = useCallback((patch: Partial<Settings>) => {
    setSettings((prev) => {
      const next = { ...prev, ...patch };
      try {
        localStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        /* sin sitio o sin permiso para guardar (Safari en privado): vale mientras la app siga abierta */
      }
      return next;
    });
  }, []);

  useEffect(() => {
    const root = document.documentElement;
    if (settings.theme === "sistema") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", settings.theme === "oscuro" ? "dark" : "light");
  }, [settings.theme]);

  const value = useMemo(() => ({ settings, update }), [settings, update]);
  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useSettings(): SettingsContextValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) throw new Error("useSettings fuera de SettingsProvider");
  return ctx;
}

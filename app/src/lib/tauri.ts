// S41: puente mínimo con Tauri 2 sin dependencias nuevas (en el navegador normal no existe y todo devuelve null).
type Invocar = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;

function invocar(): Invocar | null {
  const w = window as unknown as { __TAURI_INTERNALS__?: { invoke?: Invocar } };
  return w.__TAURI_INTERNALS__?.invoke ?? null;
}

export const enApp = (): boolean => invocar() !== null;

export async function autoarranqueActivo(): Promise<boolean | null> {
  const inv = invocar();
  if (!inv) return null;
  try {
    return (await inv("plugin:autostart|is_enabled")) === true;
  } catch {
    return null;
  }
}

export async function ponerAutoarranque(activo: boolean): Promise<void> {
  const inv = invocar();
  if (!inv) throw new Error("El arranque automático solo existe en la app de escritorio.");
  await inv(activo ? "plugin:autostart|enable" : "plugin:autostart|disable");
}

export async function salirDeLaApp(): Promise<void> {
  const inv = invocar();
  if (inv) await inv("salir");
}

/** Abre un enlace en el navegador del sistema (en la app, por el plugin shell; en el navegador, pestaña nueva). */
export function abrirEnlace(url: string): void {
  const inv = invocar();
  if (inv) {
    inv("plugin:shell|open", { path: url }).catch(() => window.open(url, "_blank", "noopener"));
  } else {
    window.open(url, "_blank", "noopener");
  }
}

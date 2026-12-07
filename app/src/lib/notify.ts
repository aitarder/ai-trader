// Notificaciones nativas: con el plugin de Tauri dentro de la app; con la API del navegador en desarrollo.

function inTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function notificationsAllowed(ask: boolean): Promise<boolean> {
  try {
    if (inTauri()) {
      const n = await import("@tauri-apps/plugin-notification");
      if (await n.isPermissionGranted()) return true;
      return ask ? (await n.requestPermission()) === "granted" : false;
    }
    if (!("Notification" in window)) return false;
    if (Notification.permission === "granted") return true;
    return ask ? (await Notification.requestPermission()) === "granted" : false;
  } catch {
    return false;
  }
}

export async function notify(title: string, body: string): Promise<void> {
  if (!(await notificationsAllowed(false))) return;
  try {
    if (inTauri()) {
      const n = await import("@tauri-apps/plugin-notification");
      n.sendNotification({ title, body });
    } else {
      new Notification(title, { body });
    }
  } catch {
    /* sin notificaciones: la app sigue igual */
  }
}

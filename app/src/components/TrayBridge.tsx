import { useEffect } from "react";
import { useApiClient } from "../lib/api";
import { isLocalApi, useSettings } from "../lib/settings";
import { salirDeLaApp } from "../lib/tauri";
import { useConfirm, useToast } from "./ui";

/** El servidor puede tardar unos 30 s en parar el motor si está a mitad de un paso. */
const STOP_TIMEOUT_MS = 45_000;

/**
 * S41: «Parar todo» y «Salir» del icono de la bandeja (Rust los manda como eventos de la ventana, que sigue viva
 * aunque esté escondida). Lo que lleva a una pantalla lo atiende ``App``.
 */
export function TrayBridge() {
  const api = useApiClient();
  const { settings } = useSettings();
  const confirm = useConfirm();
  const toast = useToast();
  // El bot que se para al salir es solo el de este ordenador. Con la app conectada al servidor del equipo, el que
  // contesta es el de la Surface: salir de la app del Mac lo paraba para todos.
  const here = !settings.demo && isLocalApi(settings.apiUrl);

  useEffect(() => {
    const stopAll = async () => {
      const yes = await confirm({
        title: "¿Parar todo?",
        text: "Se activa el kill-switch: no se abren posiciones nuevas y se cierran las abiertas.",
        yes: "Parar todo",
        danger: true,
      });
      if (!yes) return;
      try {
        await api("/kill-switch", { method: "POST", body: { motivo: "Parar todo desde la bandeja del sistema" } });
        toast("Orden enviada: el motor para en unos segundos");
      } catch (e) {
        toast(e instanceof Error ? e.message : "No se ha podido parar");
      }
    };
    const quit = async () => {
      const yes = await confirm(
        here
          ? {
              title: "¿Parar el bot y salir?",
              text: "El bot de este ordenador va dentro de la app: al salir deja de operar hasta que la vuelvas a abrir.",
              yes: "Parar el bot y salir",
              danger: true,
            }
          : {
              title: "¿Salir de AI Trader?",
              text: "Solo se cierra esta app. El bot al que está conectada sigue funcionando en su ordenador.",
              yes: "Salir",
            },
      );
      if (!yes) return;
      if (here) {
        toast("Parando el bot… Puede tardar medio minuto.", STOP_TIMEOUT_MS);
        await api("/bot-local/motor/parar", { method: "POST", timeoutMs: STOP_TIMEOUT_MS }).catch(() => undefined);
      }
      await salirDeLaApp();
    };
    const onStop = () => void stopAll();
    const onQuit = () => void quit();
    window.addEventListener("ai-trader-parar-todo", onStop);
    window.addEventListener("ai-trader-salir", onQuit);
    return () => {
      window.removeEventListener("ai-trader-parar-todo", onStop);
      window.removeEventListener("ai-trader-salir", onQuit);
    };
  }, [api, confirm, toast, here]);

  return null;
}

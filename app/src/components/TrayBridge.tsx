import { useEffect } from "react";
import { useApiClient } from "../lib/api";
import { salirDeLaApp } from "../lib/tauri";
import { useToast } from "./ui";

// S41: atiende los avisos del icono de la bandeja (Rust los manda como eventos de la ventana, que sigue viva
// aunque esté escondida): ir al Panel (Salud), Parar todo (kill-switch) y Salir (parando antes el bot).
export function TrayBridge({ goTo }: { goTo: (section: string) => void }) {
  const api = useApiClient();
  const toast = useToast();

  useEffect(() => {
    const estado = () => goTo("panel");
    const ir = (e: Event) => {
      const d = (e as CustomEvent<string>).detail;
      if (typeof d === "string") goTo(d);
    };
    const parar = () => {
      if (!window.confirm("¿Parar todo? Se activa el kill-switch: no se abren posiciones nuevas y se cierran las abiertas.")) return;
      api("/kill-switch", { method: "POST", body: { motivo: "Parar todo desde la bandeja del sistema" } })
        .then(() => toast("Orden enviada: el motor para en unos segundos"))
        .catch((err) => toast(err instanceof Error ? err.message : "No se ha podido parar"));
    };
    const salir = () => {
      if (!window.confirm("Salir cierra también el bot de este ordenador. ¿Parar el bot y salir?")) return;
      api("/bot-local/motor/parar", { method: "POST" })
        .catch(() => undefined)
        .finally(() => void salirDeLaApp());
    };
    window.addEventListener("ai-trader-estado", estado);
    window.addEventListener("ai-trader-ir", ir);
    window.addEventListener("ai-trader-parar-todo", parar);
    window.addEventListener("ai-trader-salir", salir);
    return () => {
      window.removeEventListener("ai-trader-estado", estado);
      window.removeEventListener("ai-trader-ir", ir);
      window.removeEventListener("ai-trader-parar-todo", parar);
      window.removeEventListener("ai-trader-salir", salir);
    };
  }, [api, toast, goTo]);

  return null;
}

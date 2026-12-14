import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, useApiClient } from "../lib/api";
import type { PinStatus } from "../lib/typesSeguridad";
import { Icon } from "./Icon";

// Bloqueo de la app con PIN (S27). Es el candado de la pantalla (por si alguien usa tu ordenador abierto); el acceso
// a la API sigue protegido por el token. El PIN se comprueba en el servidor: aquí nunca se guarda.

export const PIN_CHANGED_EVENT = "ai-trader:pin-changed";

/** Llama a `onIdle` tras `minutes` minutos sin ratón, teclado ni toques. Solo corre si `enabled`. */
export function useIdleLock(enabled: boolean, minutes: number, onIdle: () => void): void {
  const last = useRef(Date.now());
  const cb = useRef(onIdle);
  cb.current = onIdle;
  useEffect(() => {
    if (!enabled) return;
    last.current = Date.now();
    const touch = () => {
      last.current = Date.now();
    };
    const names = ["mousemove", "mousedown", "keydown", "touchstart", "wheel"] as const;
    names.forEach((n) => window.addEventListener(n, touch, { passive: true }));
    const timer = window.setInterval(() => {
      if (Date.now() - last.current >= minutes * 60_000) cb.current();
    }, 5_000);
    return () => {
      names.forEach((n) => window.removeEventListener(n, touch));
      window.clearInterval(timer);
    };
  }, [enabled, minutes]);
}

export function PinScreen({ status, onUnlock }: { status: PinStatus | null; onUnlock: () => void }) {
  const api = useApiClient();
  const [pin, setPin] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [wait, setWait] = useState(status?.espera_segundos ?? 0);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (wait <= 0) return;
    const t = window.setInterval(() => setWait((w) => Math.max(0, w - 1)), 1000);
    return () => window.clearInterval(t);
  }, [wait > 0]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || wait > 0 || !pin) return;
    setBusy(true);
    try {
      await api<{ ok: boolean }>("/seguridad/pin/verificar", { method: "POST", body: { pin } });
      setPin("");
      setError(null);
      onUnlock();
    } catch (err) {
      setPin("");
      setError(err instanceof ApiError || err instanceof Error ? err.message : String(err));
      try {
        const s = await api<PinStatus>("/seguridad/pin");
        setWait(s.espera_segundos);
      } catch {
        /* sin conexión: el mensaje ya lo dice */
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="overlay" style={{ background: "var(--bg, #f6f6f4)", backdropFilter: "none" }} role="dialog" aria-label="App bloqueada">
      <form className="dialog" onSubmit={submit} style={{ textAlign: "center" }}>
        <div className="empty-icon" style={{ margin: "0 auto 10px" }}>
          <Icon name="info" size={18} />
        </div>
        <h2>App bloqueada</h2>
        <p className="muted" style={{ fontSize: 13, margin: "6px 0 14px" }}>Escribe tu PIN para seguir.</p>
        <input
          className="input"
          type="password"
          inputMode="numeric"
          autoComplete="off"
          autoFocus
          value={pin}
          onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))}
          disabled={wait > 0}
          aria-label="PIN"
          style={{ textAlign: "center", letterSpacing: 6, fontSize: 18 }}
        />
        {wait > 0 ? (
          <p className="pill bad" style={{ margin: "12px auto 0", height: "auto", padding: "4px 10px" }}>Demasiados fallos: espera {wait} s</p>
        ) : error ? (
          <p role="alert" style={{ color: "var(--bad-ink)", fontSize: 13, margin: "10px 0 0" }}>{error}</p>
        ) : null}
        <button type="submit" className="btn primary" disabled={busy || wait > 0 || pin.length === 0} style={{ marginTop: 14, width: "100%" }}>
          Desbloquear
        </button>
      </form>
    </div>
  );
}

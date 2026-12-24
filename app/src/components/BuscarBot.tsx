import { useState } from "react";
import { ApiError, apiRequest } from "../lib/api";
import { DEFAULT_API_URL, isLocalApi, useSettings } from "../lib/settings";
import { Icon } from "./Icon";

// S28: busca el bot del equipo en la red privada de Tailscale (pregunta a la API de ESTE aparato) y rellena la URL.

interface Servidor {
  nombre: string;
  ip: string;
  sistema: string;
  url: string;
  version: string | null;
}

interface Respuesta {
  tailscale: boolean;
  mi_ip: string | null;
  servidores: Servidor[];
  ayuda: string | null;
}

export function BuscarBot({ onPick }: { onPick: (url: string) => void }) {
  const { settings } = useSettings();
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Respuesta | null>(null);
  const [error, setError] = useState<string | null>(null);

  const search = async () => {
    setBusy(true);
    setError(null);
    try {
      // Siempre la API local: es la que ve la red de Tailscale de este aparato. Con su token, si es la que ya se usa.
      const aqui = isLocalApi(settings.apiUrl) || settings.apiUrl === DEFAULT_API_URL;
      const local = aqui ? settings : { ...settings, apiUrl: DEFAULT_API_URL, token: "" };
      const r = await apiRequest<Respuesta>({ ...local, demo: false }, "/tailscale");
      setRes(r);
      if (r.servidores.length === 1) onPick(r.servidores[0]!.url);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div>
        <button type="button" className="btn" disabled={busy} onClick={() => void search()}>
          <Icon name="refresh" size={13} /> {busy ? "Buscando…" : "Buscar el bot en Tailscale"}
        </button>
      </div>
      {error ? <span style={{ color: "var(--bad-ink)", fontSize: 12.5 }}>{error}</span> : null}
      {res?.servidores.map((s) => (
        <button key={s.url} type="button" className="btn" style={{ justifyContent: "flex-start" }} onClick={() => onPick(s.url)}>
          <Icon name="plug" size={13} /> {s.nombre} · <span className="mono">{s.url}</span>
        </button>
      ))}
      {res?.ayuda ? <span className="muted" style={{ fontSize: 12.5 }}>{res.ayuda}</span> : null}
    </div>
  );
}

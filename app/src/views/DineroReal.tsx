import { useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, useToast } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { ago, money } from "../lib/format";

// S33 · Dinero real: interruptor con confirmación de los dos. Se entrega apagado (execution/real_mode.py).

interface EstadoReal {
  abierto: boolean;
  motivos: string[];
  configurado: boolean;
  confirman: string[];
  confirmaciones: Record<string, string>;
  horas_validez: number;
  capital_hoy: number;
  capital_tope: number;
  perdida_maxima: number;
  estrategias: string[];
  apagado: string | null;
}

export function DineroReal() {
  const api = useApiClient();
  const toast = useToast();
  const res = useResource<EstadoReal>("/dinero-real", 30_000);
  const [busy, setBusy] = useState(false);
  if (res.error && !res.data) return <Card title="Dinero real"><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card title="Dinero real"><Empty title="Cargando…" /></Card>;
  const d = res.data;

  const act = async (path: string, body?: unknown) => {
    setBusy(true);
    try {
      await api(path, { method: "POST", body });
      res.refresh();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="Dinero real"
      subtitle="Hace falta la confirmación de los dos. Cualquiera lo apaga al instante. El motor real se arranca aparte con --real"
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <span className={`pill ${d.abierto ? "bad" : "good"}`} style={{ alignSelf: "flex-start" }}>
          <Icon name={d.abierto ? "plug" : "stop"} size={12} /> {d.abierto ? "DINERO REAL ACTIVADO" : "Bloqueado: solo paper"}
        </span>
        <div className="form-row">
          {d.confirman.map((u) => (
            <span key={u} className="muted" style={{ fontSize: 13 }}>
              <Icon name={d.confirmaciones[u] ? "check" : "x"} size={12} /> {u}: {d.confirmaciones[u] ? `confirmó ${ago(d.confirmaciones[u]!)}` : "sin confirmar"}
            </span>
          ))}
        </div>
        <div className="muted" style={{ fontSize: 13 }}>
          Capital de hoy {money(d.capital_hoy, "USD", 0)} (tope {money(d.capital_tope, "USD", 0)}, sube poco a poco si va bien) ·
          se apaga solo si pierde {money(d.perdida_maxima, "USD", 0)} · estrategias: {d.estrategias.join(", ") || "ninguna aprobada"}
        </div>
        {d.motivos.length ? (
          <ul className="muted" style={{ fontSize: 12.5, margin: 0, paddingLeft: 18 }}>
            {d.motivos.map((m) => <li key={m}>{m}</li>)}
          </ul>
        ) : null}
        <div className="form-row">
          <button type="button" className="btn" disabled={busy || !d.configurado} onClick={() => void act("/dinero-real/confirmar")}>
            <Icon name="check" size={13} /> Confirmo dinero real (yo)
          </button>
          <button type="button" className="btn danger" disabled={busy} onClick={() => void act("/dinero-real/apagar", { motivo: "apagado desde la app" })}>
            <Icon name="stop" size={13} /> Apagar dinero real
          </button>
        </div>
      </div>
    </Card>
  );
}

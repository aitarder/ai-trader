import { useState } from "react";
import { Card } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";

// S39: «Este ordenador es el bot». Motor vigilado por el servidor de la app (arrancar, parar, reiniciar, estado,
// registro) e importar el bot montado a mano. IB Gateway y Tailscale desde la app: pendiente (ver docs/hechos/S39.md).

interface Estado {
  activo: boolean;
  config: { activo: boolean; mantener_despierto: boolean };
  motor: { estado: string; detalle: string; pid: number | null; mantener_despierto: { activo: boolean; metodo: string | null } };
}
interface Hallazgo {
  ruta: string;
}

export function BotLocal() {
  const api = useApiClient();
  const est = useResource<Estado>("/bot-local/estado", 5000);
  const log = useResource<{ lineas: string[] }>("/bot-local/motor/log?lineas=40", 10000);
  const found = useResource<{ encontrados: Hallazgo[] }>("/bot-local/importar");
  const [msg, setMsg] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setMsg(null);
    try {
      await fn();
      setMsg(ok);
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : String(e));
    }
    est.refresh();
    log.refresh();
  };
  const motor = (accion: string) => run(() => api(`/bot-local/motor/${accion}`, { method: "POST" }), `Motor: ${accion} enviado.`);
  const m = est.data?.motor;

  return (
    <Card title="Este ordenador es el bot" subtitle="El motor corre dentro de la app: se vigila y se relanza solo, y el equipo no se duerme mientras opera">
      <p>
        Estado: <strong>{m ? m.estado : "…"}</strong> <span className="muted">{m?.detalle}</span>
      </p>
      <p className="muted">
        Evitar suspensión: {m?.mantener_despierto.activo ? `sí (${m.mantener_despierto.metodo})` : "no"}
      </p>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button className="btn primary" onClick={() => void motor("arrancar")}>Arrancar</button>
        <button className="btn" onClick={() => void motor("parar")}>Parar</button>
        <button className="btn" onClick={() => void motor("reiniciar")}>Reiniciar</button>
        <button
          className="btn"
          onClick={() => void run(() => api("/bot-local/config", { method: "PUT", body: { activo: !est.data?.activo } }), "Guardado.")}
        >
          {est.data?.activo ? "Desactivar el modo bot" : "Activar el modo bot (arranca al abrir la app)"}
        </button>
      </div>
      {msg ? <p role="status">{msg}</p> : null}
      {log.data && log.data.lineas.length > 0 ? (
        <pre className="mono" style={{ maxHeight: 220, overflow: "auto", fontSize: 12, marginTop: 12 }}>{log.data.lineas.join("\n")}</pre>
      ) : null}
      {found.data && found.data.encontrados.length > 0 ? (
        <div style={{ marginTop: 12 }}>
          {found.data.encontrados.map((f) => (
            <button
              key={f.ruta}
              className="btn"
              onClick={() => void run(() => api("/bot-local/importar", { method: "POST", body: { carpeta: f.ruta } }), `Traído desde ${f.ruta} (el origen no se toca).`)}
            >
              Traer mi bot de {f.ruta}
            </button>
          ))}
        </div>
      ) : null}
    </Card>
  );
}

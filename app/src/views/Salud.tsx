import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { activeAlerts } from "../lib/alerts";
import { ago, count, dateTime, processState } from "../lib/format";
import { useSettings } from "../lib/settings";
import type { Status } from "../lib/types";
import type { EngineState, Health } from "../lib/typesFuncional";
import { IntegridadAviso } from "./Seguridad";

// Salud del sistema (S7e): ¿está vivo el motor?, ¿van al día las velas?, ¿responde IBKR paper?, ¿hay un candado
// atascado?, ¿está el kill-switch activo? Solo lee: arreglar nada se hace desde aquí.

const ENGINE: Record<EngineState, { label: string; tone: string }> = {
  vivo: { label: "Motor vivo", tone: "good" },
  esperando_mercado: { label: "Esperando al mercado", tone: "" },
  parado: { label: "Motor parado", tone: "bad" },
  sin_datos: { label: "Sin datos del motor", tone: "warn" },
};

/**
 * S41: motor e IB Gateway del ordenador al que está conectada la app, que puede ser otro. Si ese ordenador no es el bot
 * (o el servidor no tiene /bot-local), no se dibuja nada: «Motor: parado» parecería una avería.
 */
function OrdenadorDelBot() {
  const r = useResource<{ activo: boolean; motor: { estado: string; detalle: string }; gateway?: { instalado: boolean; estado: string; puerto_abierto: boolean } }>(
    "/bot-local/estado",
    15_000,
  );
  const d = r.data;
  if (!d || (!d.activo && d.motor.estado === "parado")) return null;
  return (
    <div style={{ gridColumn: "1 / -1" }}>
      <dt>Ordenador del bot</dt>
      <dd>
        <span className={`pill ${d.motor.estado === "en_marcha" ? "good" : ""}`}>Motor: {processState(d.motor.estado)}</span>{" "}
        {d.gateway ? (
          <span className={`pill ${d.gateway.puerto_abierto ? "good" : d.gateway.instalado ? "warn" : ""}`}>
            IB Gateway: {d.gateway.instalado ? processState(d.gateway.estado) : "no instalado"}
          </span>
        ) : null}
        <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4 }}>{d.motor.detalle}</span>
      </dd>
    </div>
  );
}

export function Salud({ status }: { status: Status | null }) {
  const { settings } = useSettings();
  const res = useResource<Health>("/salud", 30_000);
  const h = res.data;
  const alerts = h ? activeAlerts(settings.alerts, status, h) : [];

  return (
    <Card
      title="Salud del sistema"
      subtitle="Si algo se rompe, se ve aquí antes que en la cuenta"
      actions={
        h ? (
          <span className={`pill ${h.ok ? "good" : "bad"}`}>
            <Icon name={h.ok ? "check" : "info"} size={12} /> {h.ok ? "Todo en orden" : `${h.problemas.length} aviso${h.problemas.length === 1 ? "" : "s"}`}
          </span>
        ) : null
      }
    >
      {res.error && !h ? (
        <ErrorState error={res.error} onRetry={res.refresh} />
      ) : !h ? (
        <Empty title="Comprobando…" />
      ) : (
        <>
          {h.problemas.length > 0 ? (
            <ul style={{ margin: "0 0 14px", paddingLeft: 18, color: "var(--bad-ink)", fontSize: 13 }}>
              {h.problemas.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          ) : null}
          <dl className="kv" style={{ margin: 0 }}>
            <div>
              <dt>Motor</dt>
              <dd>
                <span className={`pill ${ENGINE[h.motor.estado].tone}`}>{ENGINE[h.motor.estado].label}</span>
                <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4 }}>{h.motor.texto}</span>
              </dd>
            </div>
            <div>
              <dt>Último paso</dt>
              <dd>
                {h.motor.ultimo_paso ? dateTime(h.motor.ultimo_paso) : "—"}
                {h.motor.ultimo_paso ? <span className="muted" style={{ fontWeight: 400 }}> · {ago(h.motor.ultimo_paso)}</span> : null}
                {h.motor.ultimas_acciones ? (
                  <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400 }}>
                    {count(h.motor.ultimas_acciones.decisions, "decisión", "decisiones")} ·{" "}
                    {count(h.motor.ultimas_acciones.fills, "ejecución", "ejecuciones")}
                  </span>
                ) : null}
              </dd>
            </div>
            <div>
              <dt>IBKR paper</dt>
              <dd>
                <span className={`pill ${h.ibkr.puerto_abierto === false ? "bad" : h.ibkr.puerto_abierto ? "good" : ""}`}>
                  {h.ibkr.puerto_abierto === false ? "Sin respuesta" : h.ibkr.puerto_abierto ? "Conectado" : "Sin comprobar"}
                </span>
                <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4 }}>{h.ibkr.texto}</span>
              </dd>
            </div>
            <div>
              <dt>Candado de proceso</dt>
              <dd>
                <span className={`pill ${h.candado.atascado ? "bad" : ""}`}>{h.candado.atascado ? "Atascado" : h.candado.existe ? "Paso en curso" : "Libre"}</span>
                <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4 }}>{h.candado.texto}</span>
              </dd>
            </div>
            <div style={{ gridColumn: "1 / -1" }}>
              <dt>Kill-switch</dt>
              <dd>
                {h.kill_switch.activo ? (
                  <>
                    <span className="pill bad">Activo</span>{" "}
                    <span style={{ fontWeight: 400 }}>Motivo: {h.kill_switch.motivo || "sin motivo"}</span>
                  </>
                ) : (
                  <span className="pill good">Inactivo</span>
                )}
              </dd>
            </div>
            <OrdenadorDelBot />
            <IntegridadAviso />
          </dl>

          {h.velas.length > 0 ? (
            <table className="table" style={{ marginTop: 14 }}>
              <thead>
                <tr>
                  <th>Activo</th>
                  <th>Última vela</th>
                  <th>Estado</th>
                </tr>
              </thead>
              <tbody>
                {h.velas.map((v) => (
                  <tr key={v.simbolo}>
                    <td className="symbol">{v.simbolo}</td>
                    <td>{v.ultima_vela ? dateTime(v.ultima_vela) : "—"} <span className="muted">· {v.texto}</span></td>
                    <td>
                      <span className={`pill ${v.atrasada ? "warn" : "good"}`}>
                        <Icon name={v.atrasada ? "info" : "check"} size={12} /> {v.atrasada ? "Atrasada" : "Al día"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}

          {alerts.length > 0 ? (
            <div style={{ marginTop: 14 }}>
              <strong style={{ fontSize: 13 }}>Tus alertas activas</strong>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 13 }}>
                {alerts.map((a) => (
                  <li key={a.key}><strong>{a.title}.</strong> {a.body}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}

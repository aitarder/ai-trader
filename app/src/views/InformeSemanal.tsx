import { useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { ApiError, CLAUDE_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";
import { dateLong, dateShort, money, num, pct, signedMoney, strategyName } from "../lib/format";
import type { ChatReply } from "../lib/types";
import type { WeeklyReport } from "../lib/typesFuncional";
import { Markdown } from "./Chat";

// Informe semanal (S7e): resumen automático de los últimos 7 días, neto de costes. El agente puede explicarlo
// (con el límite de gasto mensual de engine_ai); solo explica, nunca opera.

export function InformeSemanal() {
  const api = useApiClient();
  const today = new Date().toISOString().slice(0, 10);
  const [until, setUntil] = useState(today);
  const res = useResource<WeeklyReport>(`/informe-semanal?hasta=${until}`, 120_000);
  const [explain, setExplain] = useState<{ busy: boolean; reply: ChatReply | null; error: string | null }>({ busy: false, reply: null, error: null });
  const r = res.data;

  const ask = async () => {
    setExplain({ busy: true, reply: null, error: null });
    try {
      const reply = await api<ChatReply>("/informe-semanal/explicar", { method: "POST", body: { hasta: until }, timeoutMs: CLAUDE_TIMEOUT_MS });
      setExplain({ busy: false, reply, error: null });
    } catch (e) {
      setExplain({ busy: false, reply: null, error: e instanceof ApiError ? e.message : String(e) });
    }
  };

  return (
    <Card
      title="Informe semanal"
      subtitle={r ? `${dateLong(r.desde)} – ${dateLong(r.hasta)} · neto de costes` : "Resumen automático de la semana"}
      actions={
        <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
          Semana que termina el
          <input className="input" type="date" style={{ height: 30 }} value={until} max={today} onChange={(e) => { setUntil(e.target.value || today); setExplain({ busy: false, reply: null, error: null }); }} />
        </label>
      }
    >
      {res.error && !r ? (
        <ErrorState error={res.error} onRetry={res.refresh} />
      ) : !r ? (
        <Empty title="Preparando el informe…" />
      ) : (
        <>
          <div className="grid-tiles" style={{ marginBottom: 14 }}>
            <Mini label="Resultado neto" value={r.operaciones ? signedMoney(r.resultado_neto) : "—"} tone={r.resultado_neto ?? 0} />
            <Mini label="Operaciones cerradas" value={`${r.operaciones}`} note={r.operaciones ? `${r.ganadoras} ganadoras` : undefined} />
            <Mini label="Decisiones" value={`${r.decisiones.total}`} note={`${r.decisiones.block} bloqueadas · ${r.decisiones.reduce} reducidas`} />
            <Mini label="Cuenta" value={r.cuenta.fin === null ? "—" : money(r.cuenta.fin, "USD", 0)} note={r.cuenta.max_drawdown === null ? undefined : `Caída máxima ${pct(r.cuenta.max_drawdown, 1)}`} />
          </div>
          {r.poca_muestra ? (
            <p className="muted" style={{ fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start" }}>
              <Icon name="info" size={14} /> Una semana son pocas operaciones: casi todo lo que ves es ruido, no una señal de que el sistema funcione o falle.
            </p>
          ) : null}
          <p style={{ whiteSpace: "pre-line", margin: "0 0 14px" }}>{r.texto}</p>
          <div className="grid-2">
            <TradeList title="Mejores operaciones" rows={r.mejores} empty="Ninguna ganadora esta semana." />
            <TradeList title="Peores operaciones" rows={r.peores} empty="Ninguna perdedora esta semana." />
          </div>
          {r.aprendizaje.versiones.length > 0 ? (
            <div style={{ marginTop: 14 }}>
              <strong style={{ fontSize: 13 }}>Qué aprendió el modelo</strong>
              {r.aprendizaje.versiones.map((v) => (
                <p key={v.version} style={{ fontSize: 13, margin: "4px 0 0" }}>
                  v{v.version} · {v.aprobada ? "aprobada" : "rechazada"}{v.nota ? ` (${v.nota})` : ""}.{" "}
                  {Object.entries(v.cambios).length
                    ? "Cambios de peso: " +
                      Object.entries(v.cambios)
                        .map(([k, c]) => `${strategyName(k)} ${c > 0 ? "+" : c < 0 ? "−" : ""}${num(Math.abs(c), 2)}`)
                        .join(" · ")
                    : ""}
                </p>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>{r.aprendizaje.texto}</p>
          )}

          <div style={{ marginTop: 16, borderTop: "1px solid var(--hairline)", paddingTop: 14 }}>
            <button className="btn" onClick={() => void ask()} disabled={explain.busy}>
              <Icon name="chat" size={13} /> {explain.busy ? "El agente lo está leyendo…" : "Que el agente lo explique"}
            </button>
            <span className="muted" style={{ fontSize: 12, marginLeft: 10 }}>Usa el límite de gasto mensual del agente.</span>
            {explain.error ? <p style={{ color: "var(--bad-ink)", fontSize: 12.5 }}>{explain.error}</p> : null}
            {explain.reply ? (
              <div className="report" style={{ marginTop: 12 }}>
                <Markdown text={explain.reply.respuesta} />
                <p className="muted" style={{ fontSize: 12 }}>
                  {explain.reply.modelo} · gasto del mes {num(explain.reply.gastado_mes, 2)} $ de {num(explain.reply.presupuesto_mes, 2)} $
                </p>
              </div>
            ) : null}
          </div>
        </>
      )}
    </Card>
  );
}

function Mini({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: number }) {
  return (
    <div className="card tile">
      <div className="tile-label">{label}</div>
      <div className="tile-value">{tone !== undefined && tone !== 0 ? <Delta value={tone}>{value}</Delta> : value}</div>
      {note ? <div className="tile-note">{note}</div> : null}
    </div>
  );
}

function TradeList({ title, rows, empty }: { title: string; rows: WeeklyReport["mejores"]; empty: string }) {
  return (
    <div>
      <strong style={{ fontSize: 13 }}>{title}</strong>
      {rows.length === 0 ? (
        <p className="muted" style={{ fontSize: 12.5, margin: "4px 0 0" }}>{empty}</p>
      ) : (
        <ul style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: 13 }}>
          {rows.map((t) => (
            <li key={`${t.simbolo}-${t.cerrada}`}>
              {t.simbolo} · {dateShort(t.cerrada)} · <Delta value={t.neto ?? 0}>{signedMoney(t.neto)}</Delta>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

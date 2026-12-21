import { Fragment, useState } from "react";
import { BarChart } from "../components/BarChart";
import { Icon } from "../components/Icon";
import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { dateLong, dateShort, money, num, signedMoney, strategyName } from "../lib/format";
import type { PanelStrategy, PanelTally, StrategyState, StrategyVerdict, WeeklyPanel } from "../lib/typesFuncional";

// Panel semanal: cuánto gana cada estrategia de verdad en paper, neto de costes, y cómo va su validación.
// Cada operación se reparte entre las que votaron a favor, así que las filas suman el resultado de la cuenta.

const STATE: Record<StrategyState, { text: string; tone: string; help: string }> = {
  base: { text: "Vota", tone: "accent", help: "Una de las 3 de siempre: vota aunque no pase la validación" },
  aprobada: { text: "Vota · aprobada", tone: "good", help: "Pasó la validación y ya vota" },
  plazo_veto: { text: "Aprobada, en espera", tone: "accent", help: "Pasó la validación: empieza a votar al acabar las 24 h de veto" },
  vetada: { text: "Vetada", tone: "warn", help: "Pasó la validación, pero la vetasteis" },
  banquillo: { text: "Banquillo", tone: "warn", help: "Mala racha en paper: no vota hasta que se recupere en simulación" },
  no_vota: { text: "No vota", tone: "", help: "No está aprobada por la validación" },
};

const VERDICT: Record<StrategyVerdict, { text: string; tone: string }> = {
  gana: { text: "Gana", tone: "good" },
  pierde: { text: "Pierde", tone: "bad" },
  sin_ventaja_clara: { text: "Sin ventaja clara", tone: "warn" },
  pocos_datos: { text: "Pocos datos", tone: "" },
};

const FRAME: Record<string, string> = { "15m": "15 min", "30m": "30 min", "1h": "1 hora", "1d": "diario", otro: "Otro" };
const frameName = (f: string) => FRAME[f] ?? f;

function Net({ tally }: { tally: PanelTally }) {
  if (tally.operaciones === 0) return <span className="muted">—</span>;
  return <Delta value={tally.neto ?? 0}>{signedMoney(tally.neto)}</Delta>;
}

function Validation({ s }: { s: PanelStrategy }) {
  if (s.validacion.length === 0) return <span className="muted">Sin resultado guardado</span>;
  return (
    <>
      {s.validacion.map((v) => (
        <span key={v.marco} className={`pill ${v.aprobada ? "good" : "bad"}`} title={v.motivo} style={{ marginRight: 4 }}>
          {v.aprobada ? "Pasa" : "No pasa"} · {frameName(v.marco)}
        </span>
      ))}
    </>
  );
}

export function PanelEstrategias() {
  const today = new Date().toISOString().slice(0, 10);
  const [until, setUntil] = useState(today);
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const res = useResource<WeeklyPanel>(`/estrategias/semanal?hasta=${until}`, 120_000);
  const p = res.data;
  const main = p?.estrategias.filter((s) => s.vota || s.total.operaciones > 0) ?? [];
  const rows = all ? (p?.estrategias ?? []) : main;
  const hidden = (p?.estrategias.length ?? 0) - main.length;

  return (
    <Card
      title="Panel semanal por estrategia"
      subtitle={p ? `${dateLong(p.desde)} – ${dateLong(p.hasta)} · neto de costes` : "Qué gana cada estrategia de verdad"}
      actions={
        <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
          Semana que termina el
          <input className="input" type="date" style={{ height: 30 }} value={until} max={today} onChange={(e) => setUntil(e.target.value || today)} />
        </label>
      }
    >
      {res.error && !p ? (
        <ErrorState error={res.error} onRetry={res.refresh} />
      ) : !p ? (
        <Empty title="Preparando el panel…" />
      ) : (
        <>
          <p style={{ margin: "0 0 12px" }}>{p.texto}</p>
          <div style={{ overflowX: "auto" }}>
            <table className="table">
              <thead>
                <tr>
                  <th>Estrategia</th>
                  <th>Estado</th>
                  <th>Validación</th>
                  <th className="num">Esta semana</th>
                  <th className="num">Desde el principio</th>
                  <th className="num" title="Operaciones cerradas en las que votó a favor">Operaciones</th>
                  <th className="num">Costes</th>
                  <th>En paper</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((s) => {
                  const isOpen = open === s.id;
                  return (
                    <Fragment key={s.id}>
                      <tr>
                        <td>
                          <button
                            type="button"
                            onClick={() => setOpen(isOpen ? null : s.id)}
                            aria-expanded={isOpen}
                            style={{ all: "unset", cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 6 }}
                          >
                            <span className="muted" style={{ display: "inline-flex", transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .15s" }}>
                              <Icon name="chevron" size={12} />
                            </span>
                            {strategyName(s.id)}
                          </button>
                        </td>
                        <td><span className={`pill ${STATE[s.estado].tone}`} title={STATE[s.estado].help}>{STATE[s.estado].text}</span></td>
                        <td><Validation s={s} /></td>
                        <td className="num"><Net tally={s.semana} /></td>
                        <td className="num"><Net tally={s.total} /></td>
                        <td className="num">{s.total.operaciones}</td>
                        <td className="num muted">{s.total.operaciones ? money(s.total.costes) : "—"}</td>
                        <td>
                          <span
                            className={`pill ${VERDICT[s.veredicto].tone}`}
                            title={s.total.r_medio === null ? undefined : `Media ${num(s.total.r_medio, 2)} R por operación${s.total.t === null ? "" : ` · t = ${num(s.total.t, 2)}`}`}
                          >
                            {VERDICT[s.veredicto].text}
                          </span>
                        </td>
                      </tr>
                      {isOpen ? (
                        <tr>
                          <td colSpan={8} style={{ whiteSpace: "normal" }}>
                            <Detail s={s} />
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
                {p.sin_atribuir ? (
                  <tr>
                    <td className="muted" title="Sin decisión reconocible en el diario">Sin atribuir</td>
                    <td /><td /><td />
                    <td className="num"><Net tally={p.sin_atribuir} /></td>
                    <td className="num">{p.sin_atribuir.operaciones}</td>
                    <td className="num muted">{money(p.sin_atribuir.costes)}</td>
                    <td />
                  </tr>
                ) : null}
                <tr>
                  <td><strong>Total de la cuenta</strong></td>
                  <td /><td />
                  <td className="num"><strong><Net tally={p.semana} /></strong></td>
                  <td className="num"><strong><Net tally={p.total} /></strong></td>
                  <td className="num"><strong>{p.total.operaciones}</strong></td>
                  <td className="num">{p.total.operaciones ? money(p.total.costes) : "—"}</td>
                  <td />
                </tr>
              </tbody>
            </table>
          </div>
          {hidden > 0 ? (
            <button className="btn small ghost" style={{ marginTop: 8 }} onClick={() => setAll(!all)}>
              {all ? "Ocultar las que no votan" : `Ver las que no votan (${hidden})`}
            </button>
          ) : null}

          {p.por_marco.length > 0 ? (
            <div style={{ marginTop: 18 }}>
              <strong style={{ fontSize: 13 }}>Por tamaño de vela</strong>
              <div style={{ overflowX: "auto", marginTop: 6 }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th>Vela</th>
                      <th className="num">Operaciones</th>
                      <th className="num">Antes de comisiones</th>
                      <th className="num">Comisiones</th>
                      <th className="num" title="Comisiones de abrir y cerrar, sobre el dinero invertido">Comisión por operación</th>
                      <th className="num">Neto</th>
                    </tr>
                  </thead>
                  <tbody>
                    {p.por_marco.map((f) => (
                      <tr key={f.marco}>
                        <td>{frameName(f.marco)}</td>
                        <td className="num">{f.operaciones}</td>
                        <td className="num">{signedMoney(f.bruto)}</td>
                        <td className="num muted">{money(f.costes)}</td>
                        <td className="num">{f.costes_pb === null ? "—" : `${num(f.costes_pb / 100, 2)} %`}</td>
                        <td className="num"><Net tally={f} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}

          <p className="muted" style={{ fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start", margin: "14px 0 0" }}>
            <Icon name="info" size={14} />
            Cada operación se reparte entre las estrategias que votaron a favor, según la fuerza de su voto. Con menos de{" "}
            {p.minimo_operaciones} operaciones por estrategia el resultado es casi todo suerte.
          </p>
        </>
      )}
    </Card>
  );
}

function Detail({ s }: { s: PanelStrategy }) {
  return (
    <div style={{ padding: "4px 0 10px" }}>
      {s.motivo_banquillo ? <p style={{ margin: "0 0 8px", fontSize: 13 }}>En el banquillo: {s.motivo_banquillo}</p> : null}
      {s.validacion.map((v) => (
        <p key={v.marco} style={{ margin: "0 0 8px", fontSize: 13 }}>
          Validación ({frameName(v.marco)}) del {dateShort(v.fecha)}: {v.motivo}
        </p>
      ))}
      {s.total.operaciones > 0 ? (
        <BarChart
          bars={s.semanas.map((w) => ({ key: w.hasta, label: dateShort(w.hasta), value: w.neto ?? 0, detail: `Semana que termina el ${dateShort(w.hasta)}` }))}
          height={160}
          formatValue={(v) => signedMoney(v)}
          formatTick={(v) => money(v, "USD", 0)}
          ariaLabel={`Resultado neto por semana de ${strategyName(s.id)}`}
        />
      ) : (
        <span className="muted" style={{ fontSize: 13 }}>Aún no ha participado en ninguna operación cerrada.</span>
      )}
    </div>
  );
}

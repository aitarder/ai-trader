import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { LineChart, type Point } from "../components/LineChart";
import { AnimatedNumber, Card, Delta, Empty, ErrorState, Segmented, VelasPill } from "../components/ui";
import { useResource, type Resource } from "../lib/api";
import { clock, compactNumber, dateLong, dateTime, money, pct, signedMoney } from "../lib/format";
import { useSettings } from "../lib/settings";
import type { Curve, Journal, Status } from "../lib/types";
import type { EngineState } from "../lib/typesFuncional";
import { entrySummary } from "./Diario";
import { MarcadorReal } from "./MarcadorReal";
import { Salud } from "./Salud";

type Range = "1s" | "1m" | "3m" | "1a" | "todo";

const RANGES: { value: Range; label: string; days: number | null }[] = [
  { value: "1s", label: "1S", days: 7 },
  { value: "1m", label: "1M", days: 30 },
  { value: "3m", label: "3M", days: 91 },
  { value: "1a", label: "1A", days: 365 },
  { value: "todo", label: "Todo", days: null },
];

/** Lo que dice la etiqueta de la cabecera: con el motor parado o la bolsa cerrada, el valor no es «en directo». */
const LIVE_LABEL: Partial<Record<EngineState, string>> = { parado: "Motor parado", esperando_mercado: "Bolsa cerrada" };

interface PanelProps {
  status: Resource<Status>;
  /** Estado del motor según la Salud; ``null`` si aún no se sabe. */
  engine: EngineState | null;
  goTo: (s: "diario" | "posiciones" | "ajustes") => void;
}

export function Panel({ status, engine, goTo }: PanelProps) {
  const { settings, update } = useSettings();
  const [range, setRange] = useState<Range>("3m");
  const [table, setTable] = useState(false);

  // Se calcula cada vez: con la app abierta varios días, «1S» seguía contando desde el día en que se abrió.
  const days = RANGES.find((r) => r.value === range)?.days;
  const since = days ? new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10) : null;
  const curve = useResource<Curve>(`/curva?puntos=600${since ? `&desde=${since}` : ""}`, 30_000);
  const recent = useResource<Journal>("/diario?tipo=decision,fill,note&limite=7", 15_000);

  const motor = status.data?.motor ?? null;
  if (status.error && !status.data) {
    return status.error.kind === "sin_conexion" ? (
      <Welcome url={settings.apiUrl} onDemo={() => update({ demo: true })} onSettings={() => goTo("ajustes")} />
    ) : (
      <Card>
        <ErrorState error={status.error} onRetry={status.refresh} />
      </Card>
    );
  }
  if (!status.data) return <Card><Empty title="Cargando…" /></Card>;
  if (!motor) {
    return (
      <>
        <Card>
          <Empty icon="play" title="El motor aún no ha dado ningún paso">
            Arráncalo en Ajustes, en «Este ordenador es el bot». En cuanto dé su primer paso aparecerá aquí la cuenta.
            <br />
            <button className="btn small" style={{ marginTop: 12 }} onClick={() => goTo("ajustes")}>
              Ir a Ajustes
            </button>
          </Empty>
        </Card>
        <Salud status={null} />
      </>
    );
  }

  const totalReturn = motor.allocated_capital > 0 ? motor.equity / motor.allocated_capital - 1 : 0;
  const dayPct = motor.day_start_equity > 0 ? motor.daily_pnl / motor.day_start_equity : 0;
  const pts: Point[] = (curve.data?.puntos ?? []).map((p) => ({ t: new Date(p.at).getTime(), v: p.equity }));
  const dd: Point[] = (curve.data?.puntos ?? []).map((p) => ({ t: new Date(p.at).getTime(), v: -p.drawdown }));
  const demoNote = settings.demo ? " · datos ficticios" : "";
  const activity = recent.data?.entradas ?? [];

  return (
    <>
      <section className="card hero">
        <div>
          <div className="hero-label">Valor de la cuenta</div>
          <AnimatedNumber className="hero-value" value={motor.equity} format={(v) => money(v)} />
          <div className="hero-sub">
            <span>
              <Delta value={motor.daily_pnl}>
                {signedMoney(motor.daily_pnl)} ({pct(dayPct, 2, true)})
              </Delta>{" "}
              hoy
            </span>
            <span>
              <Delta value={totalReturn}>{pct(totalReturn, 2, true)}</Delta> sobre el capital asignado
            </span>
          </div>
        </div>
        <span className="live-tag" role="status">
          <span className={`dot ${settings.demo ? "warn" : status.error ? "bad" : engine === "parado" ? "warn" : "ok"}`} />
          <span>
            {settings.demo ? "Demostración" : status.error ? "Sin conexión" : ((engine && LIVE_LABEL[engine]) ?? "En directo")}
            <Since at={motor.as_of} />
          </span>
        </span>
      </section>

      <div className="grid-tiles">
        <Tile label="Capital asignado" value={money(motor.allocated_capital, "USD", 0)} note="Base de todos los tamaños" />
        <Tile label="Efectivo" value={money(motor.cash)} note={`${pct(motor.equity > 0 ? motor.cash / motor.equity : 0, 0)} de la cuenta`} />
        <Tile
          label="Caída desde el máximo"
          value={pct(motor.drawdown === 0 ? 0 : -motor.drawdown, 1)}
          note={`Máximo: ${money(motor.peak_equity, "USD", 0)}`}
        />
        <Tile
          label="Posiciones abiertas"
          value={String(motor.positions.length)}
          note={motor.pending_orders.length ? `${motor.pending_orders.length} orden(es) para la próxima vela` : "Sin órdenes pendientes"}
          onClick={() => goTo("posiciones")}
        />
      </div>

      <MarcadorReal />

      <div className="grid-main-side">
        <div style={{ display: "flex", flexDirection: "column", gap: 20, minWidth: 0 }}>
          <Card
            title="Evolución de la cuenta"
            subtitle={`Equity tras costes, en USD${demoNote}`}
            actions={
              <>
                <Segmented label="Periodo" value={range} options={RANGES} onChange={setRange} />
                <button className="btn small ghost" onClick={() => setTable(!table)} aria-pressed={table} title={table ? "Ver gráfico" : "Ver tabla"}>
                  <Icon name={table ? "chart" : "table"} size={14} />
                </button>
              </>
            }
          >
            <div className={curve.loading && curve.data ? "loading" : ""}>
              {curve.error && !curve.data ? (
                <ErrorState error={curve.error} onRetry={curve.refresh} />
              ) : !curve.data ? (
                <Empty title="Cargando…" />
              ) : pts.length < 2 ? (
                <Empty icon="chart" title={range === "todo" ? "Aún no hay curva" : "Sin datos en este periodo"}>
                  {range === "todo" ? (
                    "Aparece cuando el motor lleve al menos dos pasos."
                  ) : (
                    <button className="btn small" onClick={() => setRange("todo")}>
                      Ver toda la curva
                    </button>
                  )}
                </Empty>
              ) : table ? (
                <CurveTable points={curve.data.puntos} />
              ) : (
                <LineChart
                  points={pts}
                  label="Equity"
                  color="var(--series-1)"
                  formatValue={(v) => money(v)}
                  formatTick={(v) => compactNumber(v)}
                  reference={{ value: motor.allocated_capital, label: "Capital asignado" }}
                />
              )}
            </div>
          </Card>

          {pts.length >= 2 && !table ? (
            <Card title="Caída desde el máximo" subtitle={`Drawdown: cuánto se ha bajado desde el mejor momento${demoNote}`}>
              <LineChart
                points={dd}
                label="Drawdown"
                color="var(--series-2)"
                height={150}
                baseline="zero"
                formatValue={(v) => pct(v, 2)}
                formatTick={(v) => pct(v, Number.isInteger(Math.round(v * 1e6) / 1e4) ? 0 : 1)}
              />
            </Card>
          ) : null}
        </div>

        <Card
          title="Actividad reciente"
          actions={
            <button className="btn small ghost" onClick={() => goTo("diario")}>
              Ver diario <Icon name="chevron" size={12} />
            </button>
          }
          flush
        >
          {recent.error && !recent.data ? (
            <ErrorState error={recent.error} onRetry={recent.refresh} />
          ) : !recent.data ? (
            <Empty title="Cargando…" />
          ) : activity.length === 0 ? (
            <Empty icon="diario" title="Sin actividad todavía" />
          ) : (
            <div className="list">
              {activity.map((e, i) => {
                const s = entrySummary(e);
                return (
                  <div className="list-item" key={`${e.at}-${i}`} style={{ alignItems: "flex-start" }}>
                    <span className={`pill ${s.tone}`} style={{ marginTop: 1 }}>{s.kind}</span>
                    <div style={{ minWidth: 0 }}>
                      <div className="entry-title wrap">
                        {s.title} {e.tipo === "fill" || e.tipo === "decision" ? <VelasPill velas={e.velas} /> : null}
                      </div>
                      <div className="muted" style={{ fontSize: 12 }}>{dateTime(e.at)}</div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Card>
      </div>

      <Salud status={status.data} />
    </>
  );
}

function Tile({ label, value, note, onClick }: { label: string; value: string; note?: string; onClick?: () => void }) {
  const body = (
    <>
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      {note ? <div className="tile-note">{note}</div> : null}
    </>
  );
  if (onClick) {
    return (
      <button className="card tile" onClick={onClick} style={{ border: 0, textAlign: "left", cursor: "pointer", font: "inherit", color: "inherit" }}>
        {body}
      </button>
    );
  }
  return <div className="card tile">{body}</div>;
}

function CurveTable({ points }: { points: Curve["puntos"] }) {
  const rows = [...points].reverse().slice(0, 200);
  return (
    <div style={{ maxHeight: 300, overflow: "auto", margin: "0 -20px" }}>
      <table className="table">
        <thead>
          <tr>
            <th>Fecha</th>
            <th className="num">Equity</th>
            <th className="num">Efectivo</th>
            <th className="num">Drawdown</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((p) => (
            <tr key={p.at}>
              <td>{dateLong(p.at)}, {clock(p.at)}</td>
              <td className="num">{money(p.equity)}</td>
              <td className="num">{money(p.cash)}</td>
              <td className="num">{pct(p.drawdown === 0 ? 0 : -p.drawdown, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Primera vez (o motor apagado): qué hacer, en dos pasos. */
function Welcome({ url, onDemo, onSettings }: { url: string; onDemo: () => void; onSettings: () => void }) {
  return (
    <Card>
      <div style={{ maxWidth: 560, margin: "24px auto", display: "flex", flexDirection: "column", gap: 18 }}>
        <div>
          <h2 style={{ fontSize: 20, fontWeight: 600, letterSpacing: "-0.015em" }}>Te damos la bienvenida a AI Trader</h2>
          <p className="muted" style={{ marginTop: 6 }}>
            Esta app es el panel de control del bot. No lo encuentra en <span className="mono">{url}</span>; tienes dos opciones:
          </p>
        </div>
        <div className="kv" style={{ gridTemplateColumns: "1fr", gap: 14 }}>
          <div>
            <dt>Opción 1 · Conectar con el bot</dt>
            <dd style={{ fontWeight: 400, marginTop: 6 }}>
              Si el bot está en este ordenador, espera unos segundos: se conecta sola. Si no, ciérrala con «Salir» en su
              icono junto al reloj y vuelve a abrirla. Si el bot está en otro, abre la app allí y pon su dirección en
              «Ajustes de conexión».
            </dd>
          </div>
          <div>
            <dt>Opción 2 · Solo mirar</dt>
            <dd style={{ fontWeight: 400, marginTop: 6 }}>
              El modo demostración enseña todas las pantallas con datos ficticios. No se conecta a nada.
            </dd>
          </div>
        </div>
        <div style={{ display: "flex", gap: 10 }}>
          <button className="btn primary" onClick={onDemo}>
            Ver la demostración
          </button>
          <button className="btn" onClick={onSettings}>
            Ajustes de conexión
          </button>
        </div>
      </div>
    </Card>
  );
}

/** «Actualizado hace N s»: cuenta en vivo desde el último paso del motor (se repinta cada segundo). */
function Since({ at }: { at: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const t = new Date(at).getTime();
  if (!Number.isFinite(t)) return null;
  const s = Math.max(0, Math.round((now - t) / 1000));
  const txt = s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h`;
  return <small className="since">Actualizado hace {txt}</small>;
}

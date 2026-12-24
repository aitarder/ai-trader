import { useMemo, useState } from "react";
import { BarChart } from "../components/BarChart";
import { ExportButton } from "../components/ExportButton";
import { Icon } from "../components/Icon";
import { Card, Delta, Empty, ErrorState, Segmented } from "../components/ui";
import { useResource } from "../lib/api";
import { compactNumber, count, dateShort, frameName, money, num, pct, signedMoney, strategyName } from "../lib/format";
import { useSettings } from "../lib/settings";
import type { StatGroup, Stats } from "../lib/types";
import { InformeSemanal } from "./InformeSemanal";

type Range = "1m" | "3m" | "1a" | "todo";
const RANGES: { value: Range; label: string; days: number | null }[] = [
  { value: "1m", label: "1M", days: 30 },
  { value: "3m", label: "3M", days: 91 },
  { value: "1a", label: "1A", days: 365 },
  { value: "todo", label: "Todo", days: null },
];

const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"];
const monthLabel = (ym: string) => {
  const [y, m] = ym.split("-");
  return `${MONTHS[Number(m) - 1] ?? m} ${y?.slice(2)}`;
};

function pf(v: StatGroup["profit_factor"]): string {
  if (v === "inf") return "∞";
  return v === null ? "—" : num(v, 2);
}

function hours(h: number | null): string {
  if (h === null) return "—";
  if (h < 48) return `${num(h, 1)} h`;
  return `${num(h / 24, 1)} días`;
}

export function Estadisticas() {
  const { settings } = useSettings();
  const [range, setRange] = useState<Range>("todo");
  const since = useMemo(() => {
    const days = RANGES.find((r) => r.value === range)?.days;
    return days ? new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10) : null;
  }, [range]);
  const res = useResource<Stats>(`/estadisticas${since ? `?desde=${since}` : ""}`, 60_000);
  const s = res.data;
  const demo = settings.demo ? " · datos ficticios" : "";

  const header = (
    <div className="toolbar">
      <Segmented label="Periodo" value={range} options={RANGES} onChange={setRange} />
      <span className="muted" style={{ fontSize: 12.5 }}>
        Todo neto de costes{s?.cuenta.desde ? ` · desde ${dateShort(s.cuenta.desde)}` : ""}
      </span>
      <span style={{ marginLeft: "auto", display: "inline-flex", gap: 8 }}>
        <ExportButton kind="operaciones" label="Exportar operaciones" />
        <ExportButton kind="estadisticas" label="Exportar estadísticas" params={since ? { desde: since } : undefined} />
      </span>
      <button className="btn small ghost" onClick={res.refresh} title="Actualizar">
        <Icon name="refresh" size={13} />
      </button>
    </div>
  );

  if (res.error && !s) return <>{header}<Card><ErrorState error={res.error} onRetry={res.refresh} /></Card></>;
  if (!s) return <>{header}<Card><Empty title="Cargando…" /></Card></>;


  const r = s.resumen;
  const few = r.operaciones > 0 && r.operaciones < 30;

  return (
    <div className={res.loading ? "loading" : ""} style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      {header}

      <InformeSemanal />

      {r.operaciones === 0 ? (
        <Card>
          <Empty icon="estadisticas" title="Aún no hay operaciones cerradas en este periodo">
            Las estadísticas se calculan con operaciones completas (de abrir a cerrar). Mientras tanto, el Diario muestra
            cada decisión.
          </Empty>
        </Card>
      ) : (
        <>
          {few ? (
            <div className="banner demo" style={{ borderRadius: "var(--radius)", border: 0, padding: "10px 16px" }} role="note">
              <Icon name="info" />
              <span>
                <strong>Solo {count(r.operaciones, "operación", "operaciones")}.</strong> Con menos de ~30, los porcentajes cambian mucho con
                cada operación: tómalos como orientación, no como prueba.
              </span>
            </div>
          ) : null}

          <div className="grid-tiles">
            <div className="card tile">
              <div className="tile-label">Acierto</div>
              <div className="tile-value">{pct(r.acierto, 1)}</div>
              <div className="tile-note">
                {count(r.ganadoras, "ganadora", "ganadoras")} de {count(r.operaciones, "operación", "operaciones")}
              </div>
            </div>
            <div className="card tile">
              <div className="tile-label">Resultado neto</div>
              <div className="tile-value">
                <Delta value={r.resultado_neto ?? 0}>{signedMoney(r.resultado_neto)}</Delta>
              </div>
              <div className="tile-note">Tras {money(r.costes)} de costes</div>
            </div>
            <div className="card tile">
              <div className="tile-label">Profit factor</div>
              <div className="tile-value">{pf(r.profit_factor)}</div>
              <div className="tile-note">Ganado ÷ perdido (más de 1 = gana)</div>
            </div>
            <div className="card tile">
              <div className="tile-label">Esperanza por operación</div>
              <div className="tile-value">
                <Delta value={r.esperanza ?? 0}>{signedMoney(r.esperanza)}</Delta>
              </div>
              <div className="tile-note">Lo que deja de media cada una</div>
            </div>
          </div>

          <div className="grid-main-side">
            <Card title="Ganadoras y perdedoras" subtitle={`Reparto de las operaciones cerradas${demo}`}>
              <WinLoss wins={r.ganadoras} losses={r.perdedoras} total={r.operaciones} />
              <dl className="kv" style={{ marginTop: 16 }}>
                <KV label="Ganado en total" value={money(r.ganancias)} />
                <KV label="Perdido en total" value={money(r.perdidas)} />
                <KV label="Ganancia media" value={money(r.ganancia_media)} />
                <KV label="Pérdida media" value={money(r.perdida_media)} />
                <KV label="Mejor operación" value={signedMoney(r.mejor)} />
                <KV label="Peor operación" value={signedMoney(r.peor)} />
                <KV label="Ganancia media ÷ pérdida media" value={r.ratio_ganancia_perdida === null ? "—" : `${num(r.ratio_ganancia_perdida, 2)}×`} />
                <KV label="Duración media" value={hours(r.duracion_media_horas)} />
                <KV label="Racha ganadora más larga" value={String(r.racha_ganadora)} />
                <KV label="Racha perdedora más larga" value={String(r.racha_perdedora)} />
                <KV label="Operaciones abiertas" value={String(r.abiertas)} />
                <KV label="Ejecuciones" value={String(r.ejecuciones)} />
              </dl>
            </Card>

            <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              <Card title="La cuenta" subtitle="Sobre la curva de equity">
                <dl className="kv" style={{ gridTemplateColumns: "1fr 1fr", margin: 0 }}>
                  <KV label="Rentabilidad" value={pct(s.cuenta.rentabilidad, 2, true)} />
                  <KV label="Caída máxima" value={pct(s.cuenta.max_drawdown === null ? null : -s.cuenta.max_drawdown, 2)} />
                  <KV label="Sharpe (anual)" value={num(s.cuenta.sharpe, 2)} />
                  <KV label="Sortino (anual)" value={num(s.cuenta.sortino, 2)} />
                </dl>
              </Card>
              <Card title="Control de riesgo" subtitle={`${count(s.decisiones.total, "decisión", "decisiones")} en el periodo`}>
                <dl className="kv" style={{ gridTemplateColumns: "1fr 1fr 1fr", margin: 0 }}>
                  <KV label="Aprobadas" value={String(s.decisiones.approve)} />
                  <KV label="Reducidas" value={String(s.decisiones.reduce)} />
                  <KV label="Bloqueadas" value={String(s.decisiones.block)} />
                </dl>
              </Card>
            </div>
          </div>

          <Card title="Resultado neto por mes" subtitle={`Suma de las operaciones cerradas en cada mes${demo}`}>
            <BarChart
              ariaLabel="Resultado neto por mes"
              bars={s.por_mes.map((m) => ({
                key: m.mes,
                label: monthLabel(m.mes),
                value: m.resultado_neto ?? 0,
                detail: `${m.operaciones} op. · acierto ${pct(m.acierto, 0)}`,
              }))}
              formatValue={(v) => signedMoney(v)}
              formatTick={(v) => compactNumber(v)}
            />
          </Card>

          <Card
            title="Por estrategia"
            subtitle={`Cómo le va a cada una según votó · ${s.atribuidas} de ${count(r.operaciones, "operación", "operaciones")} con su decisión de entrada`}
            flush
          >
            {s.por_estrategia.length === 0 ? (
              <Empty icon="estrategias" title="Sin votos que atribuir" />
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th>Estrategia</th>
                      <th className="num" title="Votos a favor que ganaron + votos en contra que perdieron">Acierto del voto</th>
                      <th className="num">A favor</th>
                      <th className="num">Acierto a favor</th>
                      <th className="num">Resultado a favor</th>
                      <th className="num">Profit factor</th>
                      <th className="num">En contra</th>
                      <th className="num">Neutral</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...s.por_estrategia]
                      .sort((a, b) => (b.acierto_voto ?? -1) - (a.acierto_voto ?? -1))
                      .map((x) => (
                        <tr key={x.id}>
                          <td>{strategyName(x.id)}</td>
                          <td className="num">
                            <strong>{pct(x.acierto_voto, 0)}</strong>{" "}
                            <span className="muted" style={{ fontSize: 12 }}>de {x.votos_juzgados}</span>
                          </td>
                          <td className="num">{x.a_favor.operaciones}</td>
                          <td className="num">{pct(x.a_favor.acierto, 0)}</td>
                          <td className="num">
                            <Delta value={x.a_favor.resultado_neto ?? 0}>{signedMoney(x.a_favor.resultado_neto)}</Delta>
                          </td>
                          <td className="num">{pf(x.a_favor.profit_factor)}</td>
                          <td className="num">{x.en_contra}</td>
                          <td className="num">{x.neutral}</td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <div className="grid-2">
            <GroupTable title="Por activo" rows={s.por_activo.map((g) => ({ name: g.simbolo, g }))} />
            <GroupTable
              title="Por sentido"
              rows={s.por_direccion.map((g) => ({ name: g.direccion === "long" ? "Compras" : "Ventas en corto", g }))}
            />
          </div>

          <Card title="Operaciones cerradas" subtitle="Las más recientes primero" flush>
            <div style={{ maxHeight: 420, overflow: "auto" }}>
              <table className="table">
                <thead>
                  <tr>
                    <th>Cerrada</th>
                    <th>Activo</th>
                    <th title="Velas con las que se hizo la operación">Velas</th>
                    <th className="num">Duración</th>
                    <th className="num">Resultado neto</th>
                    <th className="num">Rentab.</th>
                    <th className="num">Costes</th>
                    <th>Votaron a favor</th>
                  </tr>
                </thead>
                <tbody>
                  {s.operaciones.map((t, i) => {
                    const favor = Object.entries(t.votos).filter(([, v]) => v === "a_favor").map(([k]) => strategyName(k));
                    const h = (new Date(t.cerrada).getTime() - new Date(t.abierta).getTime()) / 3_600_000;
                    return (
                      <tr key={`${t.cerrada}-${i}`}>
                        <td>{dateShort(t.cerrada)}</td>
                        <td className="symbol">{t.simbolo}</td>
                        <td style={{ whiteSpace: "nowrap" }}>{t.velas ? <span className="pill">{frameName(t.velas)}</span> : "—"}</td>
                        <td className="num">{hours(h)}</td>
                        <td className="num">
                          <Delta value={t.resultado_neto ?? 0}>{signedMoney(t.resultado_neto)}</Delta>
                        </td>
                        <td className="num">{pct(t.rentabilidad, 1, true)}</td>
                        <td className="num muted">{money(t.costes)}</td>
                        <td className="muted" style={{ whiteSpace: "normal", minWidth: 200 }}>{favor.join(", ") || "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}

function KV({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** Barra fina partida en dos (ganadoras / perdedoras), con leyenda y cifras fuera de la barra. */
function WinLoss({ wins, losses, total }: { wins: number; losses: number; total: number }) {
  const even = total - wins - losses;
  const w = total ? (wins / total) * 100 : 0;
  const l = total ? (losses / total) * 100 : 0;
  return (
    <div>
      <div
        role="img"
        aria-label={`${wins} ganadoras, ${losses} perdedoras${even ? `, ${even} sin resultado` : ""}`}
        style={{ display: "flex", gap: 2, height: 8 }}
      >
        {w > 0 ? <span style={{ width: `${w}%`, background: "var(--series-1)", borderRadius: 4 }} /> : null}
        {l > 0 ? <span style={{ width: `${l}%`, background: "var(--series-2)", borderRadius: 4 }} /> : null}
        {even > 0 ? <span style={{ flex: 1, background: "var(--axis)", borderRadius: 4 }} /> : null}
      </div>
      <div style={{ display: "flex", gap: 18, marginTop: 10, fontSize: 12.5, color: "var(--ink-2)" }}>
        <Legend color="var(--series-1)" text={`Ganadoras · ${wins} (${pct(total ? wins / total : null, 0)})`} />
        <Legend color="var(--series-2)" text={`Perdedoras · ${losses} (${pct(total ? losses / total : null, 0)})`} />
        {even ? <Legend color="var(--axis)" text={`Sin resultado · ${even}`} /> : null}
      </div>
    </div>
  );
}

function Legend({ color, text }: { color: string; text: string }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <span style={{ width: 10, height: 10, borderRadius: 3, background: color }} />
      {text}
    </span>
  );
}

function GroupTable({ title, rows }: { title: string; rows: { name: string; g: StatGroup }[] }) {
  return (
    <Card title={title} flush>
      {rows.length === 0 ? (
        <Empty title="Sin operaciones" />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th />
              <th className="num">Operaciones</th>
              <th className="num">Acierto</th>
              <th className="num">Resultado</th>
              <th className="num">PF</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ name, g }) => (
              <tr key={name}>
                <td className="symbol">{name}</td>
                <td className="num">{g.operaciones}</td>
                <td className="num">{pct(g.acierto, 0)}</td>
                <td className="num">
                  <Delta value={g.resultado_neto ?? 0}>{signedMoney(g.resultado_neto)}</Delta>
                </td>
                <td className="num">{pf(g.profit_factor)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

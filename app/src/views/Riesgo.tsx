import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { money, pct } from "../lib/format";
import type { Riesgo as RiesgoData } from "../lib/typesPantallas";

// S30 · Riesgo: «cuánto podría perder en un mal día» y cómo va cada límite de risk/.

export function Riesgo() {
  const res = useResource<RiesgoData>("/riesgo", 30_000);
  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;
  const d = res.data;
  const stops = d.mal_dia.si_saltan_todos_los_stops;
  const hist = d.mal_dia.peor_dia_historico_5pct;
  return (
    <>
      <div className="grid-tiles">
        <div className="card tile">
          <div className="tile-label">Si saltan todos los stops</div>
          <div className="tile-value">{money(stops)}</div>
          <div className="tile-note">{pct(d.capital_asignado > 0 ? stops / d.capital_asignado : 0, 1)} del capital asignado</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Un mal día (1 de cada 20)</div>
          <div className="tile-value">{hist === null ? "—" : money(hist)}</div>
          <div className="tile-note">{hist === null ? "Hacen falta 20 días de historia" : "Según los días ya vividos"}</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Posiciones sin stop</div>
          <div className="tile-value">{d.mal_dia.sin_stop.length}</div>
          <div className="tile-note">{d.mal_dia.sin_stop.join(", ") || "Todas protegidas"}</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Cortos</div>
          <div className="tile-value">{d.cortos_permitidos ? "Permitidos" : "No"}</div>
          <div className="tile-note">Máx. {d.operaciones_max_dia ?? "—"} entradas al día</div>
        </div>
      </div>
      <Card title="Cuánto podría perder"><p className="hint" style={{ margin: 0 }}>{d.mal_dia.explicacion}</p></Card>
      <Card title="Límites de riesgo" subtitle="Lo que se está usando de cada límite. El riesgo manda: nada llega al broker sin pasar por aquí" flush>
        <table className="table">
          <thead><tr><th>Límite</th><th className="num">Usado</th><th className="num">Máximo</th><th style={{ width: "30%" }}></th><th>Qué pasa</th></tr></thead>
          <tbody>
            {d.limites.map((l) => {
              const share = l.usado === null || l.limite <= 0 ? null : Math.min(1, l.usado / l.limite);
              return (
                <tr key={l.nombre}>
                  <td>{l.nombre}</td>
                  <td className="num">{l.usado === null ? "—" : pct(l.usado, 1)}</td>
                  <td className="num">{pct(l.limite, 1)}</td>
                  <td>
                    {share === null ? null : (
                      <span
                        className="meter"
                        role="meter"
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Math.round(share * 100)}
                        aria-label={`${pct(share, 0)} del límite`}
                      >
                        <span style={{ width: `${share * 100}%`, ...(share > 0.8 ? { background: "var(--bad-ink)" } : {}) }} />
                      </span>
                    )}
                  </td>
                  <td className="wrap">{l.explicacion}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>
      {d.posiciones.length ? (
        <Card title="Por posición" flush>
          <table className="table">
            <thead><tr><th>Activo</th><th className="num">Valor</th><th className="num">Peso</th><th className="num">Stop</th><th className="num">Pérdida si salta</th></tr></thead>
            <tbody>
              {d.posiciones.map((p) => (
                <tr key={p.simbolo}>
                  <td>{p.simbolo}</td>
                  <td className="num">{money(p.valor)}</td>
                  <td className="num">{p.peso === null ? "—" : pct(p.peso, 1)}</td>
                  <td className="num">{p.stop === null ? "Sin stop" : money(p.stop)}</td>
                  <td className="num">{p.perdida_si_salta_el_stop === null ? "—" : money(p.perdida_si_salta_el_stop)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      ) : null}
    </>
  );
}

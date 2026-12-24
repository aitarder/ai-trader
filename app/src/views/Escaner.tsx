import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { ago, ASSET_CLASS } from "../lib/format";
import type { Escaner as EscanerData } from "../lib/typesPantallas";

// S30 · Escáner: la lista del día del motor en tiempo real (S29), con el motivo de cada activo.

export function Escaner() {
  const res = useResource<EscanerData>("/escaner", 60_000);
  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;
  const d = res.data;
  if (!d.activo) return <Card><Empty icon="table" title="Sin lista del día">{d.explicacion}</Empty></Card>;
  return (
    <>
      <div className="grid-tiles">
        <div className="card tile">
          <div className="tile-label">Activos hoy</div>
          <div className="tile-value">{d.activos.length}</div>
          <div className="tile-note">Sesión {d.sesion}</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Líneas de datos</div>
          <div className="tile-value">{d.lineas_usadas} / {d.lineas_max}</div>
          <div className="tile-note">Gratis en IBKR (cripto no gasta línea)</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Se quedaron fuera</div>
          <div className="tile-value">{d.fuera.length}</div>
          <div className="tile-note">Actualizado {d.actualizado ? ago(d.actualizado) : "—"}</div>
        </div>
      </div>
      {d.avisos && d.avisos.length ? <Card title="Avisos">{d.avisos.map((a) => <div key={a}>{a}</div>)}</Card> : null}
      <Card title="Lista del día" subtitle="Primero las posiciones abiertas, luego los fijos y después el escáner" flush>
        <table className="table">
          <thead><tr><th>#</th><th>Activo</th><th>Tipo</th><th>Por qué está</th></tr></thead>
          <tbody>
            {d.activos.map((a, i) => (
              <tr key={a.simbolo}><td>{i + 1}</td><td><strong>{a.simbolo}</strong></td><td>{ASSET_CLASS[a.clase] ?? a.clase}</td><td className="wrap">{a.motivo}</td></tr>
            ))}
          </tbody>
        </table>
      </Card>
      {d.fuera.length ? <Card title="Se quedaron fuera">{d.fuera.map((f) => <div key={f} className="hint">{f}</div>)}</Card> : null}
    </>
  );
}

import { Card, Delta, Empty, ErrorState } from "../components/ui";
import type { Resource } from "../lib/api";
import { ASSET_CLASS, DIRECTION, ago, money, num, pct, signedMoney } from "../lib/format";
import type { Status } from "../lib/types";

export function Posiciones({ status }: { status: Resource<Status> }) {
  const motor = status.data?.motor ?? null;
  if (status.error && !status.data) return <Card><ErrorState error={status.error} onRetry={status.refresh} /></Card>;
  if (!status.data) return <Card><Empty title="Cargando…" /></Card>;
  if (!motor) return <Card><Empty icon="posiciones" title="El motor aún no ha dado ningún paso" /></Card>;

  const rows = motor.positions.map((p) => {
    const value = p.quantity * p.last_price;
    const pnl = (p.last_price - p.avg_price) * p.quantity;
    const pnlPct = p.avg_price > 0 ? (p.last_price / p.avg_price - 1) * Math.sign(p.quantity) : 0;
    const toStop = p.stop !== null && p.last_price > 0 ? Math.abs(p.last_price - p.stop) / p.last_price : null;
    return { ...p, value, pnl, pnlPct, toStop };
  });
  const exposure = rows.reduce((a, r) => a + Math.abs(r.value), 0);
  const openPnl = rows.reduce((a, r) => a + r.pnl, 0);

  return (
    <>
      <div className="grid-tiles">
        <div className="card tile">
          <div className="tile-label">Exposición</div>
          <div className="tile-value">{money(exposure)}</div>
          <div className="tile-note">{pct(motor.allocated_capital > 0 ? exposure / motor.allocated_capital : 0, 0)} del capital asignado</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Resultado abierto</div>
          <div className="tile-value">
            <Delta value={openPnl}>{signedMoney(openPnl)}</Delta>
          </div>
          <div className="tile-note">Sin realizar, antes de costes de cierre</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Posiciones</div>
          <div className="tile-value">{rows.length}</div>
          <div className="tile-note">{rows.filter((r) => r.stop !== null).length} con stop de protección</div>
        </div>
        <div className="card tile">
          <div className="tile-label">Último paso del motor</div>
          <div className="tile-value">{ago(motor.as_of)}</div>
          <div className="tile-note">Precios y posiciones de ese momento</div>
        </div>
      </div>

      <Card title="Posiciones abiertas" subtitle="Cada posición con su stop de protección y lo lejos que está" flush>
        {rows.length === 0 ? (
          <Empty icon="posiciones" title="No hay posiciones abiertas">
            Cuando el motor compre algo, aparecerá aquí con su stop.
          </Empty>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table className="table">
              <thead>
                <tr>
                  <th>Activo</th>
                  <th className="num">Cantidad</th>
                  <th className="num">Precio medio</th>
                  <th className="num">Último</th>
                  <th className="num">Valor</th>
                  <th className="num">Resultado</th>
                  <th className="num">Stop</th>
                  <th className="num">Distancia al stop</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.symbol}>
                    <td>
                      <span className="symbol">{r.symbol}</span>{" "}
                      <span className="muted" style={{ fontSize: 12 }}>{ASSET_CLASS[r.asset_class] ?? r.asset_class}</span>
                    </td>
                    <td className="num">{num(r.quantity, 6)}</td>
                    <td className="num">{money(r.avg_price)}</td>
                    <td className="num">{money(r.last_price)}</td>
                    <td className="num">{money(r.value)}</td>
                    <td className="num">
                      <Delta value={r.pnl}>
                        {signedMoney(r.pnl)} · {pct(r.pnlPct, 1, true)}
                      </Delta>
                    </td>
                    <td className="num">{r.stop === null ? <span className="pill warn">Sin stop</span> : money(r.stop)}</td>
                    <td className="num">{r.toStop === null ? "—" : pct(r.toStop, 1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Órdenes pendientes" subtitle="Se ejecutan en la próxima vela, nunca en la misma en la que se deciden" flush>
        {motor.pending_orders.length === 0 ? (
          <Empty icon="check" title="Nada pendiente" />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Activo</th>
                <th>Dirección</th>
                <th>Enviada</th>
              </tr>
            </thead>
            <tbody>
              {motor.pending_orders.map((o) => (
                <tr key={`${o.symbol}-${o.submitted_at}`}>
                  <td className="symbol">{o.symbol}</td>
                  <td>{DIRECTION[o.direction] ?? o.direction}</td>
                  <td className="muted">{ago(o.submitted_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}

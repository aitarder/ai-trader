import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { stopDistance } from "../lib/alerts";
import { useResource, type Resource } from "../lib/api";
import { ASSET_CLASS, DIRECTION, ago, frameName, money, num, pct, signedMoney } from "../lib/format";
import { uniqueKeys } from "../lib/keys";
import type { Position, Status } from "../lib/types";
import type { Justificaciones } from "../lib/typesPorQue";

/** Tipo de operación en palabras sencillas: en una compra se gana si sube; en una venta en corto, si baja. */
function operacion(quantity: number): { label: string; hint: string; tone: string } {
  return quantity >= 0
    ? { label: "Compra", hint: "gana si sube", tone: "good" }
    : { label: "Venta en corto", hint: "gana si baja", tone: "accent" };
}

/** Cómo se mueve el stop: el dinámico sigue al precio a favor y nunca va hacia atrás (en un corto, baja con él). */
function tipoStop(p: Position): string | null {
  if (p.stop === null || !p.stop_kind) return null;
  if (p.stop_kind === "fixed") return "fijo";
  return p.quantity >= 0 ? "dinámico: sube con el precio" : "dinámico: baja con el precio";
}

function fecha(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d.toLocaleDateString("es-ES", { day: "2-digit", month: "2-digit" });
}

export function Posiciones({ status }: { status: Resource<Status> }) {
  const motor = status.data?.motor ?? null;
  // Qué estrategias abrieron cada posición y desde cuándo (lo mismo que la pantalla «Por qué»).
  const porQue = useResource<Justificaciones>(motor && motor.positions.length ? "/justificaciones?limite=1" : null, 60_000);
  const origen = new Map((porQue.data?.mantener ?? []).map((h) => [h.simbolo, h]));
  if (status.error && !status.data) return <Card><ErrorState error={status.error} onRetry={status.refresh} /></Card>;
  if (!status.data) return <Card><Empty title="Cargando…" /></Card>;
  if (!motor) return <Card><Empty icon="posiciones" title="El motor aún no ha dado ningún paso" /></Card>;

  const rows = motor.positions.map((p) => {
    const value = p.quantity * p.last_price;
    const pnl = (p.last_price - p.avg_price) * p.quantity;
    const pnlPct = p.avg_price > 0 ? (p.last_price / p.avg_price - 1) * Math.sign(p.quantity) : 0;
    const toStop = stopDistance(p);
    // Resultado (antes de costes) si el stop salta en su nivel actual: lo que de verdad queda asegurado o en riesgo.
    const atStop = p.stop !== null && p.avg_price > 0 ? (p.stop / p.avg_price - 1) * Math.sign(p.quantity) : null;
    return { ...p, value, pnl, pnlPct, toStop, atStop };
  });
  const exposure = rows.reduce((a, r) => a + Math.abs(r.value), 0);
  const openPnl = rows.reduce((a, r) => a + r.pnl, 0);
  const orderKeys = uniqueKeys(motor.pending_orders, (o) => `${o.symbol}-${o.submitted_at}`);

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

      <Card
        title="Posiciones abiertas"
        subtitle="Cada posición con su tipo de operación, su stop de protección y lo que le falta al precio para tocarlo"
        flush
      >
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
                  <th>Operación</th>
                  <th title="Velas con las que el bot analiza este activo">Velas</th>
                  <th className="num">Cantidad</th>
                  <th className="num">Precio medio</th>
                  <th className="num">Último</th>
                  <th className="num">Valor</th>
                  <th className="num">Resultado</th>
                  <th className="num">Stop</th>
                  <th className="num" title="Lo que tiene que moverse el precio en contra para que salte el stop. Baja cuando el precio se acerca al stop, aunque el stop no se mueva">
                    Le falta para el stop
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const op = operacion(r.quantity);
                  const stopKind = tipoStop(r);
                  const from = origen.get(r.symbol);
                  const strategies = (from?.a_favor ?? []).map((v) => v.estrategia).slice(0, 3);
                  const since = fecha(from?.desde);
                  const velas = r.velas ?? from?.velas;
                  return (
                  <tr key={r.symbol}>
                    <td>
                      <span className="symbol">{r.symbol}</span>{" "}
                      <span className="muted" style={{ fontSize: 12 }}>{ASSET_CLASS[r.asset_class] ?? r.asset_class}</span>
                    </td>
                    <td>
                      <span className={`pill ${op.tone}`}>{op.label}</span>{" "}
                      <span className="muted" style={{ fontSize: 12 }}>{op.hint}</span>
                      {strategies.length || since ? (
                        <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                          {strategies.length ? `Por ${strategies.join(", ")}` : "Abierta"}
                          {since ? ` · desde el ${since}` : ""}
                        </div>
                      ) : null}
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>{velas ? <span className="pill">{frameName(velas)}</span> : "—"}</td>
                    <td className="num">{num(r.quantity, 6)}</td>
                    <td className="num">{money(r.avg_price)}</td>
                    <td className="num">{money(r.last_price)}</td>
                    <td className="num">{money(r.value)}</td>
                    <td className="num">
                      <Delta value={r.pnl}>
                        {signedMoney(r.pnl)} · {pct(r.pnlPct, 1, true)}
                      </Delta>
                    </td>
                    <td className="num">
                      {r.stop === null ? <span className="pill warn">Sin stop</span> : money(r.stop)}
                      {stopKind ? (
                        <div className="muted" style={{ fontSize: 12, marginTop: 4, whiteSpace: "normal", minWidth: 110 }}>
                          {stopKind}
                        </div>
                      ) : null}
                      {r.atStop !== null ? (
                        <div className="muted" style={{ fontSize: 12, marginTop: 4 }} title="Resultado aproximado de la posición si el stop salta en ese nivel, antes de costes">
                          {r.atStop >= 0 ? "asegura" : "arriesga"} {pct(r.atStop, 1, true)}
                        </div>
                      ) : null}
                    </td>
                    <td className="num">
                      {r.toStop === null ? "—" : r.toStop > 0 ? pct(r.toStop, 1) : <span className="pill bad">Ya lo ha tocado</span>}
                    </td>
                  </tr>
                  );
                })}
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
              {motor.pending_orders.map((o, i) => (
                <tr key={orderKeys[i]}>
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

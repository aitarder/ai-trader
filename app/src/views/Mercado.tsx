import { useState } from "react";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { ago, money, num, pct, strategyName } from "../lib/format";
import type { FilaMercado, Mercado as MercadoData } from "../lib/typesPantallas";

// S30 · Mercado en vivo: precio de cada activo, el voto de cada estrategia, la decisión y su motivo.

const DIR: Record<string, string> = { long: "Compra", short: "Venta (corto)", flat: "Fuera" };
const VERDICT: Record<string, string> = { approved: "Aprobada", reduced: "Reducida", blocked: "Bloqueada" };

export function Mercado() {
  const res = useResource<MercadoData>("/mercado", 15_000);
  const [open, setOpen] = useState<string | null>(null);
  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;
  const rows = res.data.activos;
  return (
    <Card title="Mercado en vivo" subtitle={`Se actualiza solo cada 15 s · ${ago(res.data.actualizado)}`} flush>
      {rows.length === 0 ? (
        <Empty icon="chart" title="Aún no hay decisiones">El motor decide al cierre de cada vela de cada activo.</Empty>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="table">
            <thead>
              <tr>
                <th>Activo</th>
                <th className="num">Precio</th>
                <th>Votos</th>
                <th>Decisión</th>
                <th className="num">Probabilidad</th>
                <th>Riesgo</th>
                <th>Cuándo</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <Row key={r.simbolo} r={r} open={open === r.simbolo} onToggle={() => setOpen(open === r.simbolo ? null : r.simbolo)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function Row({ r, open, onToggle }: { r: FilaMercado; open: boolean; onToggle: () => void }) {
  const count = (d: string) => r.votos.filter((v) => v.direccion === d).length;
  return (
    <>
      <tr onClick={onToggle} style={{ cursor: "pointer" }} aria-expanded={open}>
        <td><strong>{r.simbolo}</strong>{r.posicion ? <span className="hint"> · en cartera</span> : null}</td>
        <td className="num">{r.precio === null ? "—" : money(r.precio, "USD", r.precio > 1000 ? 0 : 2)}</td>
        <td>{r.votos.length ? `${count("long")} ↑ · ${count("short")} ↓ · ${count("flat")} =` : "—"}</td>
        <td>{r.direccion ? DIR[r.direccion] ?? r.direccion : "—"}</td>
        <td className="num">{r.probabilidad === null ? "—" : pct(r.probabilidad, 0)}</td>
        <td>{r.veredicto ? VERDICT[r.veredicto] ?? r.veredicto : "—"}</td>
        <td>{r.decidido ? ago(r.decidido) : "—"}</td>
      </tr>
      {open ? (
        <tr>
          <td colSpan={7} style={{ background: "var(--surface-2, transparent)" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 13 }}>
              <div><strong>Motivo:</strong> {r.motivo ?? "—"}</div>
              {r.motivos_riesgo.length ? <div><strong>Riesgo:</strong> {r.motivos_riesgo.join(" · ")}</div> : null}
              {r.votos.map((v) => (
                <div key={v.estrategia}>
                  {strategyName(v.estrategia)}: <strong>{DIR[v.direccion] ?? v.direccion}</strong>
                  {v.fuerza !== null ? ` · fuerza ${num(v.fuerza, 2)}` : ""}
                  {v.motivo ? ` · ${v.motivo}` : ""}
                </div>
              ))}
            </div>
          </td>
        </tr>
      ) : null}
    </>
  );
}

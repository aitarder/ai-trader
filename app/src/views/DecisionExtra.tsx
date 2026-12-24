import { Icon } from "../components/Icon";
import { Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { DIRECTION, dateTime, money, num, pct, signedMoney, strategyName } from "../lib/format";
import type { DecisionEntry } from "../lib/types";
import type { DecisionDetail } from "../lib/typesFuncional";

// Detalle ampliado de una decisión (S7e): pesos del modelo, probabilidad del director frente a Monte Carlo,
// cada límite de riesgo y lo que pasó después con la ejecución y sus costes. Solo lectura.

const CHECK_LABEL: Record<string, string> = {
  kill_switch: "Kill-switch",
  daily_loss: "Pérdida diaria",
  drawdown: "Caída máxima",
  exposure_per_asset: "Exposición por activo",
  gross_exposure: "Exposición total",
  short_not_allowed: "Cortos no permitidos",
  opposite_position: "Posición contraria",
  nothing_to_close: "Nada que cerrar",
};

const HORIZON_WORD: Record<string, string> = { short: "corto", medium: "medio", long: "largo" };

export function DecisionExtra({ e }: { e: DecisionEntry }) {
  const q = `at=${encodeURIComponent(e.decided_at)}&simbolo=${encodeURIComponent(e.simbolo)}`;
  const res = useResource<DecisionDetail>(`/diario/decision?${q}`);
  const d = res.data;
  if (res.error && !d) return <div style={{ marginTop: 14 }}><ErrorState error={res.error} onRetry={res.refresh} /></div>;
  if (!d) return <p className="muted" style={{ marginTop: 14 }}>Cargando el detalle…</p>;

  const dir = d.director;
  const mc = dir.monte_carlo;
  const vote = dir.votacion;
  return (
    <div style={{ marginTop: 18, display: "flex", flexDirection: "column", gap: 18 }}>
      <section>
        <h3 style={{ fontSize: 13, margin: "0 0 8px" }}>Director frente a Monte Carlo</h3>
        {vote && mc ? (
          <>
            <div className="grid-2" style={{ gap: 12 }}>
              <ProbBar label="Votación de las estrategias" value={vote.probabilidad} note={`Puntuación ${num(vote.puntuacion, 3)}`} limits={dir.limita === "votacion"} />
              <ProbBar
                label={`Monte Carlo (horizonte ${HORIZON_WORD[mc.horizonte] ?? mc.horizonte})`}
                value={mc.probabilidad}
                note={`Resultado medio ${pct(mc.media, 2, true)} · toca el stop en ${pct(mc.toca_stop, 0)} de los caminos`}
                limits={dir.limita === "monte_carlo"}
              />
            </div>
            <p className="muted" style={{ fontSize: 12.5, margin: "8px 0 0" }}>
              La probabilidad final del director es la menor de las dos: <strong>{pct(dir.probabilidad_final, 1)}</strong>
              {dir.limita === "monte_carlo" ? " (la limitó Monte Carlo)." : dir.limita === "votacion" ? " (la limitó la votación)." : "."}
            </p>
          </>
        ) : (
          <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
            Probabilidad final {pct(dir.probabilidad_final, 1)}. Esta decisión no trae el desglose de votación y Monte Carlo
            (un cierre de posición, o una versión anterior del texto del director).
          </p>
        )}
      </section>

      <section>
        <h3 style={{ fontSize: 13, margin: "0 0 8px" }}>
          Votos y pesos{d.version_modelo !== null ? ` · modelo v${d.version_modelo}` : " · sin modelo aprendido (peso normal)"}
        </h3>
        <table className="table">
          <thead>
            <tr>
              <th>Estrategia</th>
              <th>Voto</th>
              <th className="num">Fuerza × confianza</th>
              <th className="num">Peso del modelo</th>
            </tr>
          </thead>
          <tbody>
            {d.votos.map((v) => (
              <tr key={v.estrategia}>
                <td>{strategyName(v.estrategia)}</td>
                <td>{DIRECTION[v.direccion] ?? v.direccion}</td>
                <td className="num">{num(v.fuerza * v.confianza, 2)}</td>
                <td className="num">{v.peso_ml === null ? "×1 (normal)" : `×${num(v.peso_ml, 2)}`}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {vote && vote.grupos.length > 0 ? (
          <p className="muted" style={{ fontSize: 12.5, margin: "8px 0 0" }}>
            Las estrategias que votan parecido se cuentan casi como un solo voto:{" "}
            {vote.grupos.map((g) => `${g.estrategias.map(strategyName).join(" + ")} (×${num(g.peso_correlacion, 2)})`).join(" · ")}.
          </p>
        ) : null}
      </section>

      <section>
        <h3 style={{ fontSize: 13, margin: "0 0 8px" }}>Control de riesgo: {d.riesgo.veredicto === "approve" ? "aprobada" : d.riesgo.veredicto === "reduce" ? "reducida" : "bloqueada"}</h3>
        <div className="checks" aria-label="Cada límite de riesgo">
          {d.riesgo.checks.map((c) => (
            <span key={c.clave} className={`pill ${c.superado ? "bad" : "good"}`}>
              <Icon name={c.superado ? "x" : "check"} size={12} /> {CHECK_LABEL[c.clave] ?? c.clave.replace(/_/g, " ")}: {c.superado ? "superado" : "dentro"}
            </span>
          ))}
        </div>
        <p style={{ fontSize: 12.5, margin: "8px 0 0" }}>
          {d.riesgo.motivos.length ? d.riesgo.motivos.join(" · ") : "Sin objeciones."} Cantidad aprobada {num(d.riesgo.cantidad_aprobada, 6)} · costes estimados {money(d.riesgo.costes_estimados)}.
        </p>
      </section>

      <section>
        <h3 style={{ fontSize: 13, margin: "0 0 8px" }}>Ejecución y costes</h3>
        {d.ejecucion.ejecuciones.length === 0 ? (
          <Empty icon="info" title="Sin ejecuciones después de esta decisión">
            {d.riesgo.veredicto === "block" ? "Fue bloqueada: no se envió ninguna orden." : "Aún no se ha ejecutado (la orden va en la vela siguiente) o no llegó a ejecutarse."}
          </Empty>
        ) : (
          <>
            <table className="table">
              <thead>
                <tr><th>Cuándo</th><th className="num">Cantidad</th><th className="num">Precio</th><th className="num">Costes</th></tr>
              </thead>
              <tbody>
                {d.ejecucion.ejecuciones.map((f, i) => (
                  <tr key={i}>
                    <td>{dateTime(f.at)}</td>
                    <td className="num">{f.cantidad > 0 ? "Compra" : "Venta"} {num(Math.abs(f.cantidad), 6)}</td>
                    <td className="num">{money(f.precio)}</td>
                    <td className="num">{money(f.costes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p style={{ fontSize: 12.5, margin: "8px 0 0" }}>
              Costes totales {money(d.ejecucion.costes_totales)}.{" "}
              {d.ejecucion.operacion
                ? `Operación cerrada: resultado neto ${signedMoney(d.ejecucion.operacion.neto)} (bruto ${signedMoney(d.ejecucion.operacion.bruto)}).`
                : "La operación sigue abierta o aún no tiene resultado."}
            </p>
          </>
        )}
      </section>
    </div>
  );
}

function ProbBar({ label, value, note, limits }: { label: string; value: number; note: string; limits: boolean }) {
  return (
    <div>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12.5 }}>
        <span>{label}</span>
        <strong>{pct(value, 1)}</strong>
      </div>
      <span className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)} aria-label={`${label}: ${pct(value, 1)}`}>
        <span style={{ width: `${Math.min(100, Math.max(0, value * 100))}%`, background: limits ? "var(--warn)" : undefined }} />
      </span>
      <span className="muted" style={{ fontSize: 12 }}>{note}{limits ? " · es la que limita" : ""}</span>
    </div>
  );
}

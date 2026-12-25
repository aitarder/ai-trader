import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { count, money, pct, signedMoney } from "../lib/format";
import type { ComparadoCon, Marcador } from "../lib/typesPantallas";

// Marcador hacia el dinero real: solo lectura (GET /marcador, product_api/marcador.py).

const TONE: Record<Marcador["veredicto"], string> = { pronto: "", bien: "good", listo: "good", sin_ventaja: "warn", mal: "bad" };
const TAG: Record<Marcador["veredicto"], string> = {
  pronto: "Aún es pronto",
  bien: "Va bien",
  listo: "Completo",
  sin_ventaja: "Todavía no",
  mal: "No está listo",
};
const RESULT: Record<ComparadoCon, { label: string; tone: string }> = {
  pronto: { label: "Pronto", tone: "" },
  igual: { label: "Igual", tone: "accent" },
  mejor: { label: "Mejor", tone: "good" },
  peor: { label: "Peor", tone: "bad" },
};
/** Sin céntimos: es una media con mucho ruido. */
const dollars = (r: number | null): string => {
  if (r === null) return "—";
  const v = Math.round(r * 100);
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v)} $`;
};
const ROWS: { key: keyof Marcador["medidas"]; label: string; fmt: (v: number | null) => string }[] = [
  { key: "r_medio", label: "Por cada 100 $ arriesgados", fmt: dollars },
  { key: "acierto", label: "Operaciones que ganan", fmt: (v) => pct(v, 0) },
  { key: "neto_pct", label: "Resultado de cada operación", fmt: (v) => pct(v, 2, true) },
];

/** «unos 9 meses»: el ritmo cambia mucho, así que sin decimales. */
function wait(days: number): string {
  if (days < 14) return count(days, "día", "días");
  if (days < 60) return `unas ${count(Math.round(days / 7), "semana", "semanas")}`;
  return `unos ${count(Math.round(days / 30), "mes", "meses")}`;
}

export function MarcadorReal() {
  const res = useResource<Marcador>("/marcador", 60_000);
  const title = "Camino al dinero real";
  if (res.error && !res.data) return <Card title={title}><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card title={title}><Empty title="Cargando…" /></Card>;
  const d = res.data;
  const done = Math.min(d.operaciones, d.objetivo);
  return (
    <Card
      title={title}
      subtitle="Si la demo gana lo que dijo la historia. Solo informa: no cambia cómo opera el bot"
      actions={<span className={`pill ${TONE[d.veredicto]}`}>{TAG[d.veredicto]}</span>}
    >
      <div className="marcador">
        <div>
          <div className="marcador-count">
            <strong>{d.operaciones}</strong> <span>de {d.objetivo} operaciones cerradas</span>
          </div>
          <div
            className="meter marcador-meter"
            role="progressbar"
            aria-label="Operaciones cerradas"
            aria-valuemin={0}
            aria-valuemax={d.objetivo}
            aria-valuenow={done}
          >
            <span style={{ width: `${(done / d.objetivo) * 100}%` }} />
            <i className="mark" style={{ left: `${(d.minimo_para_comparar / d.objetivo) * 100}%` }} title={`Desde ${d.minimo_para_comparar} se compara con la historia`} />
          </div>
          <h3>{d.titulo}</h3>
          <p>{d.texto}</p>
          <p className="muted">
            {d.dias_restantes !== null ? `A este ritmo, faltan ${wait(d.dias_restantes)}. ` : ""}
            {d.anteriores > 0
              ? `${count(d.anteriores, "operación anterior no cuenta: se abrió", "operaciones anteriores no cuentan: se abrieron")} con otras velas o sin dato para comparar.`
              : ""}
          </p>
        </div>
        <div>
          <table className="table marcador-table">
            <thead>
              <tr>
                <th>De media, tras costes</th>
                <th className="num">Demo</th>
                <th className="num">Historia</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {ROWS.map((r) => {
                const m = d.medidas[r.key];
                return (
                  <tr key={r.key}>
                    <td>{r.label}</td>
                    <td className="num"><strong>{r.fmt(m.demo)}</strong></td>
                    <td className="num">{r.fmt(m.esperado)}</td>
                    <td><span className={`pill ${RESULT[m.resultado].tone}`}>{RESULT[m.resultado].label}</span></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {d.operaciones > 0 ? (
            <p className="muted">
              En total: <Delta value={d.neto ?? 0}>{signedMoney(d.neto)}</Delta> después de {money(d.costes)} de costes.
            </p>
          ) : null}
          <p className="muted">Historia: {d.origen}. «Igual» quiere decir que la diferencia cabe en la suerte.</p>
        </div>
      </div>
    </Card>
  );
}

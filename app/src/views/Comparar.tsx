import { useState } from "react";
import { MultiLineChart } from "../components/MultiLineChart";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { dateTime, money, num, pct, signedMoney } from "../lib/format";
import type { SavedRun } from "../lib/types";
import type { Comparison } from "../lib/typesFuncional";

// Comparar backtests (S7e): de 2 a 6 guardados lado a lado, con las curvas superpuestas (base 100 = capital inicial)
// y sus métricas, todas netas de costes.

const MAX = 6;

export function Comparar() {
  const runs = useResource<{ backtests: SavedRun[] }>("/backtests/guardados", 30_000);
  const list = runs.data?.backtests ?? [];
  const [picked, setPicked] = useState<string[] | null>(null); // sin tocar nada, los dos últimos
  const chosen = picked ?? list.slice(0, 2).map((x) => x.nombre);
  const cmp = useResource<Comparison>(chosen.length >= 2 ? `/backtests/comparar?runs=${chosen.map(encodeURIComponent).join(",")}` : null);

  const toggle = (name: string) => {
    setPicked(chosen.includes(name) ? chosen.filter((x) => x !== name) : chosen.length >= MAX ? chosen : [...chosen, name]);
  };
  const data = cmp.data?.backtests ?? [];
  // «inf»: ninguna operación con pérdidas, el mejor profit factor posible.
  const amount = (v: number | "inf" | null) => (v === "inf" ? Infinity : v);
  const best = (key: keyof Comparison["backtests"][number]["metricas"], high = true) => {
    const vals = data.map((d) => amount(d.metricas[key])).filter((v): v is number => typeof v === "number");
    return vals.length < 2 ? null : high ? Math.max(...vals) : Math.min(...vals);
  };
  const rows: {
    label: string;
    key: keyof Comparison["backtests"][number]["metricas"];
    fmt: (v: number | "inf" | null) => string;
    high?: boolean; // ¿es mejor cuanto más alto? (por defecto, sí)
    neutral?: boolean; // ni mejor ni peor
  }[] = [
    { label: "Rentabilidad", key: "rentabilidad", fmt: (v) => pct(v as number | null, 1, true) },
    { label: "Caída máxima", key: "max_drawdown", fmt: (v) => pct(v as number | null, 1), high: false },
    { label: "Sharpe", key: "sharpe", fmt: (v) => num(v as number | null, 2) },
    { label: "Sortino", key: "sortino", fmt: (v) => num(v as number | null, 2) },
    { label: "Operaciones", key: "operaciones", fmt: (v) => num(v as number | null, 0), neutral: true },
    { label: "Acierto", key: "acierto", fmt: (v) => pct(v as number | null, 1) },
    { label: "Resultado neto", key: "resultado_neto", fmt: (v) => signedMoney(v as number | null) },
    { label: "Profit factor", key: "profit_factor", fmt: (v) => (v === "inf" ? "∞" : num(v, 2)) },
    { label: "Esperanza por operación", key: "esperanza", fmt: (v) => signedMoney(v as number | null) },
    { label: "Costes", key: "costes", fmt: (v) => money(v as number | null), high: false },
  ];

  return (
    <Card title="Comparar backtests" subtitle="Elige de 2 a 6 guardados: curvas superpuestas (100 = capital inicial) y métricas lado a lado">
      {runs.error && !runs.data ? (
        <ErrorState error={runs.error} onRetry={runs.refresh} />
      ) : !runs.data ? (
        <Empty title="Cargando…" />
      ) : list.length < 2 ? (
        <Empty icon="backtests" title="Hacen falta al menos dos backtests guardados">
          Lanza otro con un periodo o unos activos distintos y podrás compararlos aquí.
        </Empty>
      ) : (
        <>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 14 }} role="group" aria-label="Backtests a comparar">
            {list.map((x) => {
              const on = chosen.includes(x.nombre);
              return (
                <button key={x.nombre} type="button" className={`btn small ${on ? "primary" : ""}`} aria-pressed={on} onClick={() => toggle(x.nombre)} title={dateTime(x.fecha)}>
                  {x.nombre}
                </button>
              );
            })}
          </div>
          {chosen.length < 2 ? (
            <Empty title="Elige al menos dos para compararlos" />
          ) : cmp.error && !cmp.data ? (
            <ErrorState error={cmp.error} onRetry={cmp.refresh} />
          ) : data.length < 2 ? (
            <Empty title="Cargando…" />
          ) : (
            <>
              <MultiLineChart
                ariaLabel="Curvas de los backtests, base 100"
                reference={100}
                series={data.map((d) => ({
                  name: d.nombre,
                  points: d.curva.filter((p) => p.valor !== null).map((p) => ({ t: new Date(p.at).getTime(), v: p.valor as number })),
                }))}
                formatValue={(v) => num(v, 1)}
                formatTick={(v) => num(v, 0)}
              />
              <div style={{ overflowX: "auto", marginTop: 14 }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th />
                      {data.map((d) => (
                        <th key={d.nombre} className="num">{d.nombre}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((r) => {
                      const top = r.neutral ? null : best(r.key, r.high ?? true);
                      return (
                        <tr key={r.key}>
                          <td>{r.label}</td>
                          {data.map((d) => {
                            const v = d.metricas[r.key];
                            const wins = top !== null && amount(v) === top;
                            return (
                              <td key={d.nombre} className="num" style={wins ? { fontWeight: 650 } : undefined} title={wins ? "El mejor de los comparados" : undefined}>
                                {r.fmt(v)}
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
                En negrita, el mejor de cada fila. Con pocas operaciones la diferencia puede ser puro azar: mira también las
                validaciones fuera de muestra.
              </p>
            </>
          )}
        </>
      )}
    </Card>
  );
}

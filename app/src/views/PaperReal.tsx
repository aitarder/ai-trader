import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, Segmented } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { money, pct } from "../lib/format";
import type { BacktestJob, BacktestRequest } from "../lib/types";
import type { ColumnaPaperReal } from "../lib/typesPantallas";

// S30 · Paper frente a real (y paper interno de S32), más el botón «Probar»: paper en el pasado desde la app.

const ROWS: { key: string; from: "resumen" | "cuenta" | "decisiones"; label: string; fmt: (v: number) => string }[] = [
  { key: "resultado_neto", from: "resumen", label: "Resultado neto", fmt: (v) => money(v) },
  { key: "rentabilidad", from: "cuenta", label: "Rentabilidad", fmt: (v) => pct(v, 1, true) },
  { key: "operaciones", from: "resumen", label: "Operaciones cerradas", fmt: (v) => String(v) },
  { key: "acierto", from: "resumen", label: "Acierto", fmt: (v) => pct(v, 0) },
  { key: "max_drawdown", from: "cuenta", label: "Caída máxima", fmt: (v) => pct(v, 1) },
  { key: "costes_totales", from: "resumen", label: "Costes pagados", fmt: (v) => money(v) },
  { key: "total", from: "decisiones", label: "Decisiones", fmt: (v) => String(v) },
];

export function PaperReal() {
  const res = useResource<{ columnas: ColumnaPaperReal[] }>("/paper-real", 60_000);
  return (
    <>
      {res.error && !res.data ? (
        <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>
      ) : !res.data ? (
        <Card><Empty title="Cargando…" /></Card>
      ) : (
        <Card title="Paper frente a real" subtitle="Mismo bot, mismas reglas: resultados netos de costes uno al lado del otro" flush>
          <div style={{ overflowX: "auto" }}>
            <table className="table">
              <thead>
                <tr>
                  <th></th>
                  {res.data.columnas.map((c) => <th key={c.nombre} className="num">{c.nombre}</th>)}
                </tr>
              </thead>
              <tbody>
                {ROWS.map((r) => (
                  <tr key={r.key}>
                    <td>{r.label}</td>
                    {res.data!.columnas.map((c) => {
                      const v = c.datos?.[r.from]?.[r.key];
                      return <td key={c.nombre} className="num">{typeof v === "number" ? r.fmt(v) : "—"}</td>;
                    })}
                  </tr>
                ))}
                <tr>
                  <td className="hint">Nota</td>
                  {res.data.columnas.map((c) => <td key={c.nombre} className="hint">{c.nota ?? ""}</td>)}
                </tr>
              </tbody>
            </table>
          </div>
        </Card>
      )}
      <Probar />
    </>
  );
}

type Periodo = "semana" | "mes" | "trimestre";
const DAYS: Record<Periodo, number> = { semana: 7, mes: 30, trimestre: 91 };

/** «Probar»: lanza el motor de hoy sobre un periodo pasado (paper en el pasado) y enseña lo que habría hecho. */
function Probar() {
  const api = useApiClient();
  const [periodo, setPeriodo] = useState<Periodo>("mes");
  const [job, setJob] = useState<BacktestJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const running = job?.estado === "en_marcha" ? job.id : null;

  useEffect(() => {
    if (!running) return;
    let here = true;
    const timer = window.setInterval(() => {
      api<BacktestJob>(`/backtests/${encodeURIComponent(running)}`).then(
        (j) => {
          if (!here) return;
          setJob(j);
          setError(null);
        },
        (e: unknown) => {
          if (!here) return;
          setError(e instanceof ApiError ? e.message : String(e)); // un corte no es el final: se vuelve a preguntar
          if (e instanceof ApiError && e.status === 404) setJob(null); // el servidor se ha reiniciado y ya no lo tiene
        },
      );
    }, 2000);
    return () => {
      here = false;
      window.clearInterval(timer);
    };
  }, [api, running]);

  const start = async () => {
    setBusy(true);
    setError(null);
    const desde = new Date(Date.now() - DAYS[periodo] * 86_400_000).toISOString().slice(0, 10);
    const body: BacktestRequest = { desde, hasta: null, simbolos: null, capital: null };
    try {
      setJob(await api<BacktestJob>("/backtests", { method: "POST", body }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Probar" subtitle="Qué habría hecho el bot de hoy en el pasado reciente, con las mismas reglas y costes. No envía nada a IBKR">
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <Segmented<Periodo>
          value={periodo}
          onChange={setPeriodo}
          label="Periodo"
          options={[
            { value: "semana", label: "Última semana" },
            { value: "mes", label: "Último mes" },
            { value: "trimestre", label: "Últimos 3 meses" },
          ]}
        />
        <button type="button" className="btn primary" disabled={busy || running !== null} onClick={() => void start()}>
          <Icon name="play" size={13} /> {running ? "Probando…" : "Probar"}
        </button>
      </div>
      {error ? <div style={{ color: "var(--bad-ink)", fontSize: 12.5, marginTop: 10 }}>{error}</div> : null}
      {job && job.estado !== "en_marcha" ? (
        <pre style={{ whiteSpace: "pre-wrap", fontSize: 12, marginTop: 12 }}>
          {job.estado === "error" ? job.error : job.informe || "Terminado. El resultado está en Backtests."}
        </pre>
      ) : null}
    </Card>
  );
}

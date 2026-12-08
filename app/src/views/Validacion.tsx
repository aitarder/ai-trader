import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, Switch } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { ago } from "../lib/format";
import type { ValidationJob, ValidationRequest } from "../lib/typesFuncional";
import { Markdown } from "./Chat";

// Validación desde la app (S7e): lanza «python -m tools.validar_todo» en el ordenador del motor, enseña el progreso
// y, al terminar, el informe. Es la misma validación que en la terminal (fuera de muestra, costes reales).

const STATE: Record<ValidationJob["estado"], { label: string; tone: string }> = {
  en_marcha: { label: "En marcha", tone: "accent" },
  terminado: { label: "Terminada", tone: "good" },
  error: { label: "Error", tone: "bad" },
};

export function Validacion() {
  const api = useApiClient();
  const [watching, setWatching] = useState<string | null>(null);
  const [download, setDownload] = useState(false);
  const [quick, setQuick] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const list = useResource<{ validaciones: ValidationJob[] }>("/validacion", 15_000);
  const jobs = list.data?.validaciones ?? [];
  const current = jobs.find((j) => j.id === watching) ?? jobs[0] ?? null;
  const running = current?.estado === "en_marcha";
  const poll = useResource<ValidationJob>(running && current ? `/validacion/${current.id}` : null, 2000);
  const fresh = poll.data !== null && current !== null && poll.data.id === current.id ? poll.data : null;
  const job = (running ? fresh : null) ?? current;

  // al terminar, refresca la lista (y con ella el estado final) y los informes
  const refreshList = list.refresh;
  const finished = fresh !== null && fresh.estado !== "en_marcha";
  useEffect(() => {
    if (finished) refreshList();
  }, [finished, refreshList]);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      const body: ValidationRequest = { descargar: download, rapido: quick, estrategias: null };
      const created = await api<ValidationJob>("/validacion", { method: "POST", body });
      setWatching(created.id);
      list.refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="Validar desde la app"
      subtitle="Lanza la validación completa (walk-forward, CPCV, Sharpe deflactado y robustez) en el ordenador del motor"
    >
      {list.error && !list.data ? (
        <ErrorState error={list.error} onRetry={list.refresh} />
      ) : (
        <>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 20, alignItems: "center" }}>
            <label style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
              <Switch checked={quick} onChange={setQuick} label="Prueba rápida" />
              <span>Prueba rápida <span className="muted">(menos variantes: solo para comprobar que funciona)</span></span>
            </label>
            <label style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
              <Switch checked={download} onChange={setDownload} label="Descargar datos antes" />
              <span>Descargar datos antes <span className="muted">(necesita internet)</span></span>
            </label>
            <button className="btn primary" disabled={busy || running} onClick={() => void start()} style={{ marginLeft: "auto" }}>
              <Icon name="play" size={13} /> {running ? "Hay una en marcha…" : busy ? "Lanzando…" : "Lanzar validación"}
            </button>
          </div>
          {error ? (
            <p style={{ color: "var(--bad-ink)", fontSize: 13, margin: "12px 0 0" }}>
              {error}
            </p>
          ) : null}

          {!job ? (
            <Empty icon="backtests" title="Aún no has lanzado ninguna validación">
              Una validación completa puede tardar mucho; la prueba rápida, unos minutos. Puedes seguir usando la app.
            </Empty>
          ) : (
            <div style={{ marginTop: 16 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <span className={`pill ${STATE[job.estado].tone}`}>{STATE[job.estado].label}</span>
                <span className="muted" style={{ fontSize: 12.5 }}>Lanzada {ago(job.empezado)}</span>
              </div>
              {job.estado === "en_marcha" ? (
                <div style={{ marginTop: 10 }}>
                  <span className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round((job.progreso ?? 0) * 100)} aria-label="Progreso de la validación">
                    <span style={{ width: `${Math.round((job.progreso ?? 0) * 100)}%` }} />
                  </span>
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    {job.progreso === null ? "Calculando…" : `${Math.round(job.progreso * 100)} %`} · {job.paso}
                  </div>
                </div>
              ) : null}
              {job.aviso_internet ? (
                <p style={{ fontSize: 13, color: "var(--warn-ink)" }}>
                  <Icon name="info" size={13} /> Alguna descarga falló: puede que no haya internet. La validación usó los datos que ya estaban guardados.
                </p>
              ) : null}
              {job.estado === "error" ? <pre className="code-block" style={{ color: "var(--bad-ink)" }}>{job.error || "Error sin detalle."}</pre> : null}
              {job.lineas.length > 0 ? (
                <details style={{ marginTop: 10 }} open={job.estado === "en_marcha"}>
                  <summary className="muted" style={{ cursor: "pointer", fontSize: 12.5 }}>Registro ({job.lineas.length} líneas)</summary>
                  <pre className="code-block" style={{ maxHeight: 220, overflow: "auto" }}>{job.lineas.slice(-60).join("\n")}</pre>
                </details>
              ) : null}
              {job.estado === "terminado" ? <ReportView name={job.informe} /> : null}
            </div>
          )}
        </>
      )}
    </Card>
  );
}

function ReportView({ name }: { name: string | null }) {
  const report = useResource<{ nombre: string; texto: string }>(name ? `/informes/${encodeURIComponent(name)}` : null);
  if (!name) return <p className="muted">La validación terminó, pero no dejó un informe; mira el registro.</p>;
  if (report.error && !report.data) return <ErrorState error={report.error} onRetry={report.refresh} />;
  if (!report.data) return <p className="muted">Cargando el informe…</p>;
  return (
    <div style={{ marginTop: 14 }}>
      <strong style={{ fontSize: 13 }}>Informe · <span className="mono">{report.data.nombre}</span></strong>
      <div className="report" style={{ marginTop: 8 }}>
        <Markdown text={report.data.texto} />
      </div>
    </div>
  );
}

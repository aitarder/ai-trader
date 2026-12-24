import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { NoteButton } from "../components/Nota";
import { NumberInput } from "../components/NumberInput";
import { useNoteCounts } from "../lib/equipo";
import { Card, Empty, ErrorState } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { LineChart } from "../components/LineChart";
import { ago, compactNumber, count, dateTime, money, num, pct, signedMoney } from "../lib/format";
import type { BacktestJob, BacktestRequest, Curve, SavedRun, Stats } from "../lib/types";
import { Markdown } from "./Chat";
import { Comparar } from "./Comparar";
import { Validacion } from "./Validacion";

const STATE: Record<BacktestJob["estado"], { label: string; tone: string }> = {
  en_marcha: { label: "En marcha", tone: "accent" },
  terminado: { label: "Terminado", tone: "good" },
  error: { label: "Error", tone: "bad" },
};

export function Backtests() {
  const [running, setRunning] = useState(false);
  const jobs = useResource<{ backtests: BacktestJob[] }>("/backtests", running ? 2000 : 15_000);
  const list = [...(jobs.data?.backtests ?? [])].sort((a, b) => b.empezado.localeCompare(a.empezado));
  const anyRunning = list.some((j) => j.estado === "en_marcha");
  useEffect(() => setRunning(anyRunning), [anyRunning]);
  const [selected, setSelected] = useState<string | null>(null);
  const current = list.find((j) => j.id === selected) ?? list[0] ?? null;

  return (
    <>
    <div className="grid-main-side" style={{ gridTemplateColumns: "340px minmax(0, 1fr)" }}>
      <NewBacktest disabled={anyRunning} onStarted={(id) => { setSelected(id); jobs.refresh(); }} />
      <div style={{ display: "flex", flexDirection: "column", gap: 20, minWidth: 0 }}>
        <Card title="Resultado" subtitle={current ? `Lanzado ${ago(current.empezado)}` : undefined}
          actions={current ? <span className={`pill ${STATE[current.estado].tone}`}>{STATE[current.estado].label}</span> : null}>
          {jobs.error && !jobs.data ? (
            <ErrorState error={jobs.error} onRetry={jobs.refresh} />
          ) : !jobs.data ? (
            <Empty title="Cargando…" />
          ) : !current ? (
            <Empty icon="backtests" title="Aún no has lanzado ninguno">
              Elige un periodo a la izquierda. El backtest usa el mismo motor que en real, con costes y sin mirar el
              futuro; tarda de segundos a unos minutos.
            </Empty>
          ) : current.estado === "en_marcha" ? (
            <Empty icon="refresh" title="Calculando…">El informe aparecerá aquí al terminar.</Empty>
          ) : current.estado === "error" ? (
            <pre className="code-block" style={{ color: "var(--bad-ink)" }}>{current.error || "Error sin detalle."}</pre>
          ) : (
            <>
              <pre className="code-block">{current.informe.trim() || "Sin informe."}</pre>
              <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>
                Archivos completos en <span className="mono">{current.carpeta}</span> (en el ordenador del motor).
              </p>
            </>
          )}
        </Card>

        {list.length > 1 ? (
          <Card title="Historial de esta sesión" subtitle="La API recuerda los backtests hasta que se reinicia" flush>
            <div className="list">
              {list.map((j) => (
                <button key={j.id} className="list-item nav-item" style={{ borderRadius: 0, padding: "11px 20px", color: "var(--ink)" }}
                  aria-current={j.id === current?.id ? "true" : undefined} onClick={() => setSelected(j.id)}>
                  <span className={`pill ${STATE[j.estado].tone}`}>{STATE[j.estado].label}</span>
                  <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{j.argumentos.filter((a) => a !== "--salida" && !a.startsWith("runs")).join(" ")}</span>
                  <span className="muted" style={{ marginLeft: "auto", fontSize: 12 }}>{dateTime(j.empezado)}</span>
                </button>
              ))}
            </div>
          </Card>
        ) : null}
      </div>
    </div>
    <SavedRuns />
    <Comparar />
    <Validacion />
    <Reports />
    </>
  );
}

/** Backtests guardados en runs/: curva y números de cada uno. Sus velas y su Monte Carlo están en Gráficos y Monte Carlo. */
function SavedRuns() {
  const runs = useResource<{ backtests: SavedRun[] }>("/backtests/guardados", 30_000);
  const noteCounts = useNoteCounts("backtest"); // S23
  const list = runs.data?.backtests ?? [];
  const [name, setName] = useState<string | null>(null);
  const run = name ?? list[0]?.nombre ?? null;
  const q = run ? `run=${encodeURIComponent(run)}` : null;
  const curve = useResource<Curve>(q ? `/curva?${q}&puntos=1500` : null, 120_000);
  const stats = useResource<Stats>(q ? `/estadisticas?${q}` : null, 120_000);
  const pts = (curve.data?.puntos ?? []).map((p) => ({ t: new Date(p.at).getTime(), v: p.equity }));
  const r = stats.data?.resumen;
  const c = stats.data?.cuenta;
  return (
    <Card
      title="Backtests guardados"
      subtitle="Cada uno con su curva y sus números netos de costes. Sus velas y su Monte Carlo están en Gráficos y Monte Carlo."
      actions={
        list.length ? (
          <>
            {run ? <NoteButton kind="backtest" refId={run} label={run} counts={noteCounts} /> : null}
            <select className="input" style={{ height: 30, width: 220 }} aria-label="Backtest" value={run ?? ""} onChange={(e) => setName(e.target.value)}>
              {list.map((x) => (
                <option key={x.nombre} value={x.nombre}>
                  {x.nombre} · {dateTime(x.fecha)}
                </option>
              ))}
            </select>
          </>
        ) : null
      }
    >
      {runs.error && !runs.data ? (
        <ErrorState error={runs.error} onRetry={runs.refresh} />
      ) : !runs.data ? (
        <Empty title="Cargando…" />
      ) : !list.length ? (
        <Empty icon="backtests" title="No hay backtests guardados">
          Cada backtest que lances (aquí o con «python -m engine.backtest») se guarda en la carpeta runs/ y aparece aquí.
        </Empty>
      ) : (
        <>
          {r && c ? (
            <div className="grid-tiles" style={{ marginBottom: 16 }}>
              <div className="card tile">
                <div className="tile-label">Rentabilidad</div>
                <div className="tile-value">{pct(c.rentabilidad, 1, true)}</div>
                <div className="tile-note">Caída máxima {pct(c.max_drawdown, 1)}</div>
              </div>
              <div className="card tile">
                <div className="tile-label">Acierto</div>
                <div className="tile-value">{pct(r.acierto, 1)}</div>
                <div className="tile-note">{count(r.operaciones, "operación cerrada", "operaciones cerradas")}</div>
              </div>
              <div className="card tile">
                <div className="tile-label">Resultado neto</div>
                <div className="tile-value">{signedMoney(r.resultado_neto)}</div>
                <div className="tile-note">Tras {money(r.costes)} de costes</div>
              </div>
              <div className="card tile">
                <div className="tile-label">Sharpe</div>
                <div className="tile-value">{num(c.sharpe, 2)}</div>
                <div className="tile-note">Anualizado, sin deflactar</div>
              </div>
            </div>
          ) : null}
          {stats.error && !stats.data ? <ErrorState error={stats.error} onRetry={stats.refresh} /> : null}
          {pts.length > 1 ? (
            <LineChart points={pts} label="Equity" color="var(--series-1)" formatValue={(v) => money(v)} formatTick={(v) => compactNumber(v)} />
          ) : curve.data ? (
            <Empty title="Este backtest no tiene curva guardada" />
          ) : curve.error && !stats.error ? (
            <ErrorState error={curve.error} onRetry={curve.refresh} />
          ) : null}
        </>
      )}
    </Card>
  );
}

/** Informes de validación (walk-forward, CPCV, robustez) que deja validation/ en reports/. */
function Reports() {
  const list = useResource<{ informes: { nombre: string; fecha: string }[] }>("/informes", 60_000);
  const items = list.data?.informes ?? [];
  const [name, setName] = useState<string | null>(null);
  const current = name ?? items[0]?.nombre ?? null;
  const report = useResource<{ nombre: string; texto: string }>(current ? `/informes/${encodeURIComponent(current)}` : null);
  return (
    <Card
      title="Informes de validación"
      subtitle="Walk-forward, CPCV y robustez: si el sistema tiene ventaja real fuera de muestra"
      actions={
        items.length ? (
          <select className="input" style={{ height: 30, width: 240 }} aria-label="Informe" value={current ?? ""} onChange={(e) => setName(e.target.value)}>
            {items.map((x) => (
              <option key={x.nombre} value={x.nombre}>
                {x.nombre}
              </option>
            ))}
          </select>
        ) : null
      }
    >
      {list.error && !list.data ? (
        <ErrorState error={list.error} onRetry={list.refresh} />
      ) : list.data && !items.length ? (
        <Empty icon="table" title="Aún no hay informes">
          Los genera «Validar desde la app», aquí arriba.
        </Empty>
      ) : report.data ? (
        <div className="report">
          <Markdown text={report.data.texto} />
        </div>
      ) : report.error ? (
        <ErrorState error={report.error} onRetry={report.refresh} />
      ) : (
        <Empty title="Cargando…" />
      )}
    </Card>
  );
}

function NewBacktest({ disabled, onStarted }: { disabled: boolean; onStarted: (id: string) => void }) {
  const api = useApiClient();
  const [desde, setDesde] = useState("2018-01-01");
  const [hasta, setHasta] = useState("");
  const [simbolos, setSimbolos] = useState("");
  const [capital, setCapital] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    const body: BacktestRequest = {
      desde,
      hasta: hasta || null,
      simbolos: simbolos.trim() ? simbolos.split(/[\s,;]+/).filter(Boolean).map((s) => s.toUpperCase()) : null,
      capital,
    };
    try {
      const job = await api<BacktestJob>("/backtests", { method: "POST", body });
      onStarted(job.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Nuevo backtest" subtitle="Con los datos y la configuración del motor">
      <form
        style={{ display: "flex", flexDirection: "column", gap: 14 }}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="grid-2" style={{ gap: 12 }}>
          <div className="field">
            <label htmlFor="bt-desde">Desde</label>
            <input id="bt-desde" type="date" className="input" value={desde} onChange={(e) => setDesde(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="bt-hasta">Hasta</label>
            <input id="bt-hasta" type="date" className="input" value={hasta} onChange={(e) => setHasta(e.target.value)} />
          </div>
        </div>
        <div className="field">
          <label htmlFor="bt-simbolos">Activos</label>
          <input id="bt-simbolos" className="input" value={simbolos} onChange={(e) => setSimbolos(e.target.value)} placeholder="Todos los del universo" />
          <span className="hint">Separados por comas, p. ej. SPY, QQQ, BTC</span>
        </div>
        <div className="field">
          <label htmlFor="bt-capital">Capital (USD)</label>
          <NumberInput id="bt-capital" thousands min={1} className="input" value={capital} onChange={setCapital} placeholder="El de la configuración" />
        </div>
        {error ? <div style={{ color: "var(--bad-ink)", fontSize: 12.5 }}>{error}</div> : null}
        <button type="submit" className="btn primary" disabled={busy || disabled || !desde}>
          <Icon name="play" size={13} /> {disabled ? "Hay uno en marcha…" : busy ? "Lanzando…" : "Lanzar backtest"}
        </button>
      </form>
    </Card>
  );
}

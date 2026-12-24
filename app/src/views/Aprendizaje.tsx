import { Icon } from "../components/Icon";
import { LineChart } from "../components/LineChart";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource, type ApiError } from "../lib/api";
import { compactNumber, count, dateLong, num, pct, strategyName } from "../lib/format";
import type {
  LearningSummary,
  ModelVersion,
  ModelsInfo,
  ProposalState,
  ProposalsInfo,
  TrialsInfo,
} from "../lib/typesAprendizaje";

// Cómo aprende el bot (S7d). Solo lectura: la pantalla no reentrena, no aprueba modelos ni cambia parámetros.

const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"];
const monthLabel = (ym: string) => {
  const [y, m] = ym.split("-");
  return `${MONTHS[Number(m) - 1] ?? m} ${y?.slice(2)}`;
};

const TREND: Record<string, { text: string; cls: string }> = {
  mejora: { text: "Mejora", cls: "good" },
  empeora: { text: "Se degrada", cls: "bad" },
  estable: { text: "Estable", cls: "" },
};

const STATE: Record<ProposalState, { text: string; cls: string }> = {
  pendiente: { text: "Pendiente de validar", cls: "warn" },
  validada: { text: "Validada", cls: "good" },
  rechazada: { text: "Rechazada", cls: "bad" },
};

export function Aprendizaje() {
  const summary = useResource<LearningSummary>("/aprendizaje", 60_000);
  const models = useResource<ModelsInfo>("/aprendizaje/modelos", 60_000);
  const trials = useResource<TrialsInfo>("/aprendizaje/pruebas", 60_000);
  const proposals = useResource<ProposalsInfo>("/aprendizaje/propuestas", 60_000);
  const s = summary.data;

  const refresh = () => {
    summary.refresh();
    models.refresh();
    trials.refresh();
    proposals.refresh();
  };
  const header = (
    <div className="toolbar">
      <span className="muted" style={{ fontSize: 12.5 }}>
        Solo lectura: aquí se mira cómo aprende el bot; no se reentrena ni se cambia nada desde la app.
      </span>
      <button className="btn small ghost" style={{ marginLeft: "auto" }} onClick={refresh} title="Actualizar">
        <Icon name="refresh" size={13} />
      </button>
    </div>
  );

  if (summary.error && !s) return <>{header}<Card><ErrorState error={summary.error} onRetry={summary.refresh} /></Card></>;
  if (!s) return <>{header}<Card><Empty title="Cargando…" /></Card></>;

  const inUse = s.modelo_en_uso;
  const next = s.proximo_reentreno;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      {header}

      {s.aviso_sin_modelo ? (
        <div className="banner demo" style={{ borderRadius: "var(--radius)", border: 0, padding: "10px 16px" }} role="note">
          <Icon name="info" />
          <span><strong>El director vota sin ML.</strong> {s.aviso_sin_modelo}</span>
        </div>
      ) : null}
      {s.ml.error ? (
        <div className="banner offline" role="status"><span className="dot bad" /><span>{s.ml.error}</span></div>
      ) : null}

      <div className="grid-tiles">
        <div className="card tile">
          <div className="tile-label">Modelo en uso</div>
          <div className="tile-value">{inUse ? `v${inUse.version}` : "Ninguno"}</div>
          <div className="tile-note">
            {inUse ? `Entrenado el ${dateLong(inUse.entrenado)} con ${inUse.operaciones} operaciones` : "Todas las estrategias, peso normal"}
          </div>
        </div>
        <div className="card tile">
          <div className="tile-label">Próximo reentreno</div>
          <div className="tile-value">
            {next.toca_ya ? "Toca ya" : next.fecha_prevista ? dateLong(next.fecha_prevista) : "—"}
          </div>
          <div className="tile-note">
            {next.faltan_operaciones > 0
              ? `${next.faltan_operaciones === 1 ? "Falta" : "Faltan"} ${count(next.faltan_operaciones, "operación cerrada", "operaciones cerradas")}`
              : `${count(next.operaciones_cerradas, "operación cerrada", "operaciones cerradas")} (mínimo ${next.operaciones_minimas})`}
          </div>
        </div>
        <div className="card tile">
          <div className="tile-label">Pruebas registradas</div>
          <div className="tile-value">{s.pruebas.n_pruebas}</div>
          <div className="tile-note">
            {s.pruebas.sharpe_deflactado === null ? "Sin Sharpe deflactado aún" : `Sharpe deflactado ${pct(s.pruebas.sharpe_deflactado, 0)}`}
          </div>
        </div>
        <div className="card tile">
          <div className="tile-label">Propuestas del laboratorio</div>
          <div className="tile-value">{s.propuestas.total}</div>
          <div className="tile-note">
            {count(s.propuestas.pendiente, "pendiente", "pendientes")} · {count(s.propuestas.validada, "validada", "validadas")} ·{" "}
            {count(s.propuestas.rechazada, "rechazada", "rechazadas")}
          </div>
        </div>
      </div>

      <Card
        title="Próximo reentreno"
        subtitle={`El modelo se reentrena cada ${next.cada_dias === 1 ? "día" : `${next.cada_dias} días`}${
          next.cada_operaciones > 0 ? ` o cada ${next.cada_operaciones} operaciones nuevas, lo que llegue antes,` : ""
        } y con al menos ${next.operaciones_minimas} operaciones cerradas`}
      >
        <p style={{ margin: 0 }}>{next.texto}</p>
        {next.faltan_operaciones > 0 || next.operaciones_cerradas > 0 ? (
          <div style={{ marginTop: 12 }}>
            <span
              className="meter"
              role="meter"
              aria-valuemin={0}
              aria-valuemax={next.operaciones_minimas}
              aria-valuenow={Math.min(next.operaciones_cerradas, next.operaciones_minimas)}
              aria-label={`${next.operaciones_cerradas} de ${next.operaciones_minimas} operaciones`}
            >
              <span style={{ width: `${Math.min(100, (next.operaciones_cerradas / Math.max(1, next.operaciones_minimas)) * 100)}%` }} />
            </span>
            <span className="muted" style={{ fontSize: 12.5 }}>
              {next.operaciones_cerradas} de {next.operaciones_minimas} operaciones cerradas
            </span>
          </div>
        ) : null}
      </Card>

      <Versions models={models.data} error={models.error} retry={models.refresh} />
      <Weights s={s} />
      <Accuracy s={s} />
      <Trials trials={trials.data} error={trials.error} retry={trials.refresh} />
      <Proposals data={proposals.data} error={proposals.error} retry={proposals.refresh} />
    </div>
  );
}

function Versions({ models, error, retry }: { models: ModelsInfo | null; error: ApiError | null; retry: () => void }) {
  const list: ModelVersion[] = models ? [...models.versiones].reverse() : [];
  return (
    <Card
      title="Versiones del modelo"
      subtitle="Cada reentreno guarda una versión; solo la última aprobada se usa. Pérdida logarítmica fuera de muestra: menos es mejor"
      flush
    >
      {error && !models ? (
        <ErrorState error={error} onRetry={retry} />
      ) : !models ? (
        <Empty title="Cargando…" />
      ) : list.length === 0 ? (
        <Empty icon="backtests" title="Aún no hay ninguna versión">
          El primer reentreno se hace cuando haya operaciones cerradas suficientes.
        </Empty>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="table">
            <thead>
              <tr>
                <th>Versión</th>
                <th>Fecha</th>
                <th className="num">Operaciones</th>
                <th>Datos hasta</th>
                <th>Resultado</th>
                <th className="num" title="Pérdida del modelo frente a la de la referencia (solo la tasa de acierto)">Pérdida · referencia</th>
                <th>Nota</th>
              </tr>
            </thead>
            <tbody>
              {list.map((v) => (
                <tr key={v.version}>
                  <td className="symbol">
                    v{v.version}{" "}
                    {v.en_uso ? <span className="pill accent">En uso</span> : null}
                  </td>
                  <td>{dateLong(v.entrenado)}</td>
                  <td className="num">{v.operaciones}</td>
                  <td>{dateLong(v.fin_datos)}</td>
                  <td>
                    <span className={`pill ${v.aprobada ? "good" : "bad"}`}>
                      <Icon name={v.aprobada ? "check" : "x"} size={12} /> {v.aprobada ? "Aprobada" : "Rechazada"}
                    </span>
                  </td>
                  <td className="num">
                    {v.perdida_modelo === null ? "—" : `${num(v.perdida_modelo, 3)} · ${num(v.perdida_referencia, 3)}`}
                  </td>
                  <td className="muted">{v.nota || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

// El gráfico es de una sola serie (como el resto de la app): una pequeña por estrategia, todas con la misma escala.
function Weights({ s }: { s: LearningSummary }) {
  const series = s.pesos.series;
  const charts = series
    .map((x) => ({
      id: x.id,
      points: x.puntos.filter((p) => p.peso !== null).map((p) => ({ t: new Date(p.entrenado).getTime(), v: p.peso as number })),
    }))
    .filter((x) => x.points.length >= 2);
  return (
    <Card
      title="Pesos por estrategia"
      subtitle="Cuánto cuenta el voto de cada una según el modelo (1 = sin cambio) y cómo ha cambiado entre versiones aprobadas"
    >
      {s.pesos.en_uso.length === 0 ? (
        <Empty icon="estrategias" title="Sin pesos aprendidos">
          Mientras no haya un modelo aprobado, todas las estrategias votan con peso 1.
        </Empty>
      ) : (
        <>
          <table className="table">
            <thead>
              <tr>
                <th>Estrategia</th>
                <th className="num">Peso en uso</th>
                <th className="num">Versión anterior</th>
                <th className="num">Cambio</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {s.pesos.en_uso.map((w) => (
                <tr key={w.id}>
                  <td className="symbol">{strategyName(w.id)}</td>
                  <td className="num"><strong>×{num(w.peso, 2)}</strong></td>
                  <td className="num">{w.anterior === null ? "—" : `×${num(w.anterior, 2)}`}</td>
                  <td className="num">
                    {w.cambio === null ? "—" : `${w.cambio > 0 ? "+" : w.cambio < 0 ? "−" : ""}${num(Math.abs(w.cambio), 2)}`}
                  </td>
                  <td className="muted">{w.peso >= 1.25 ? "Pesa más" : w.peso <= 0.8 ? "Pesa menos" : "Normal"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {charts.length > 0 ? (
            <div className="grid-2" style={{ marginTop: 20 }}>
              {charts.map((c) => (
                <div key={c.id}>
                  <strong style={{ fontSize: 13 }}>{strategyName(c.id)}</strong>
                  <LineChart
                    points={c.points}
                    label={`Peso de ${strategyName(c.id)}`}
                    color="var(--series-1)"
                    height={170}
                    formatValue={(v) => `×${num(v, 2)}`}
                    formatTick={(v) => num(v, 2)}
                    reference={{ value: 1, label: "Sin cambio" }}
                  />
                </div>
              ))}
            </div>
          ) : (
            <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
              Con una sola versión aprobada aún no hay evolución que dibujar.
            </p>
          )}
        </>
      )}
    </Card>
  );
}

function Accuracy({ s }: { s: LearningSummary }) {
  const list = s.acierto_mensual.estrategias;
  return (
    <Card
      title="Acierto de cada estrategia en el tiempo"
      subtitle="Acierto de su voto por mes de cierre, neto de costes: votó a favor y la operación ganó, o votó en contra y perdió"
    >
      {list.length === 0 ? (
        <Empty icon="estadisticas" title="Aún no hay votos que juzgar">
          Hacen falta operaciones cerradas con su decisión de entrada en el diario.
        </Empty>
      ) : (
        <div className="grid-2">
          {list.map((x) => {
            const points = x.meses.map((m) => ({ t: new Date(`${m.mes}-01T00:00:00Z`).getTime(), v: m.acierto }));
            const votes = x.meses.reduce((a, m) => a + m.votos, 0);
            const trend = x.tendencia ? TREND[x.tendencia] : undefined;
            return (
              <div key={x.id}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <strong style={{ fontSize: 13 }}>{strategyName(x.id)}</strong>
                  {trend ? <span className={`pill ${trend.cls}`}>{trend.text}</span> : <span className="muted" style={{ fontSize: 12 }}>Pocos votos para decidir la tendencia</span>}
                  <span className="muted" style={{ fontSize: 12, marginLeft: "auto" }}>{count(votes, "voto", "votos")}</span>
                </div>
                {points.length >= 2 ? (
                  <LineChart
                    points={points}
                    label={`Acierto de ${strategyName(x.id)}`}
                    color="var(--series-1)"
                    height={170}
                    formatValue={(v) => pct(v, 0)}
                    formatTick={(v) => pct(v, 0)}
                    reference={{ value: 0.5, label: "Azar (50 %)" }}
                  />
                ) : (
                  <p className="muted" style={{ fontSize: 12.5 }}>
                    {x.meses[0] ? `${monthLabel(x.meses[0].mes)}: ${pct(x.meses[0].acierto, 0)} (${count(x.meses[0].votos, "voto", "votos")}). ` : ""}
                    Hace falta más de un mes para dibujar la evolución.
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}

function Trials({ trials, error, retry }: { trials: TrialsInfo | null; error: ApiError | null; retry: () => void }) {
  if (error && !trials) return <Card title="Registro de pruebas"><ErrorState error={error} onRetry={retry} /></Card>;
  if (!trials) return <Card title="Registro de pruebas"><Empty title="Cargando…" /></Card>;
  const dsr = trials.serie
    .filter((p) => p.sharpe_deflactado !== null)
    .map((p) => ({ t: new Date(p.registrada).getTime(), v: p.sharpe_deflactado as number }));
  const best = trials.serie
    .filter((p) => p.mejor_sharpe !== null)
    .map((p) => ({ t: new Date(p.registrada).getTime(), v: p.mejor_sharpe as number }));
  return (
    <Card
      title="Registro de pruebas"
      subtitle="Cada variante que se prueba cuenta: cuantas más pruebas, más fácil es que el mejor resultado sea suerte"
    >
      {trials.error ? (
        <Empty icon="info" title="El registro no se puede leer">{trials.error}</Empty>
      ) : trials.n_pruebas === 0 ? (
        <Empty icon="backtests" title="Aún no hay pruebas registradas">
          Se registran solas cada vez que el modelo se reentrena o se prueba una variante.
        </Empty>
      ) : (
        <>
          {trials.sobreajuste ? (
            <div className="banner offline" role="alert" style={{ borderRadius: "var(--radius)", marginBottom: 16 }}>
              <Icon name="info" />
              <span>
                <strong>Aviso de sobreajuste.</strong> {trials.avisos.join(" ")}
              </span>
            </div>
          ) : null}
          <dl className="kv" style={{ marginTop: 0 }}>
            <div><dt>Pruebas distintas</dt><dd>{trials.n_pruebas}</dd></div>
            <div><dt>Líneas en el registro</dt><dd>{trials.n_lineas}</dd></div>
            <div><dt>Mejor Sharpe (anual)</dt><dd>{trials.mejor ? `${num(trials.mejor.sharpe_anual, 2)} · ${strategyName(trials.mejor.estrategia)}` : "—"}</dd></div>
            <div><dt>Sharpe deflactado del mejor</dt><dd>{trials.sharpe_deflactado === null ? "—" : pct(trials.sharpe_deflactado, 0)}</dd></div>
          </dl>
          <p className="muted" style={{ fontSize: 12.5 }}>{trials.texto}</p>
          <div className="grid-2">
            {best.length >= 2 ? (
              <div>
                <strong style={{ fontSize: 13 }}>Mejor Sharpe anual hasta cada prueba (por fecha de registro)</strong>
                <LineChart points={best} label="Mejor Sharpe" color="var(--series-1)" height={170}
                  formatValue={(v) => num(v, 2)} formatTick={(v) => num(v, 1)} />
              </div>
            ) : null}
            {dsr.length >= 2 ? (
              <div>
                <strong style={{ fontSize: 13 }}>Sharpe deflactado (1 = seguro que no es suerte)</strong>
                <LineChart points={dsr} label="Sharpe deflactado" color="var(--series-2)" height={170}
                  formatValue={(v) => pct(v, 0)} formatTick={(v) => pct(v, 0)}
                  reference={{ value: 0.95, label: "Umbral 95 %" }} />
              </div>
            ) : null}
          </div>
          <p className="muted" style={{ fontSize: 12, margin: "8px 0 0" }}>
            Cada punto es una prueba nueva; en total {compactNumber(trials.n_pruebas)}.
          </p>
          {trials.por_estrategia.length > 0 ? (
            <table className="table" style={{ marginTop: 12 }}>
              <thead>
                <tr><th>Estrategia</th><th className="num">Pruebas</th><th className="num">Mejor Sharpe (anual)</th></tr>
              </thead>
              <tbody>
                {trials.por_estrategia.map((e) => (
                  <tr key={e.id}>
                    <td className="symbol">{strategyName(e.id)}</td>
                    <td className="num">{e.n_pruebas}</td>
                    <td className="num">{num(e.mejor_sharpe, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </>
      )}
    </Card>
  );
}

function validationText(v: unknown): string {
  if (v === null || v === undefined || v === "") return "Aún sin resultado de validation/.";
  if (typeof v === "string") return v;
  return Object.entries(v as Record<string, unknown>)
    .map(([k, x]) => `${k}: ${typeof x === "number" ? num(x, 3) : String(x)}`)
    .join(" · ");
}

function Proposals({ data, error, retry }: { data: ProposalsInfo | null; error: ApiError | null; retry: () => void }) {
  return (
    <Card
      title="Propuestas del laboratorio"
      subtitle="Variantes de parámetros que propone Claude. Nada se aplica solo: primero se validan fuera de muestra y decide una persona"
      flush
    >
      {error && !data ? (
        <ErrorState error={error} onRetry={retry} />
      ) : !data ? (
        <Empty title="Cargando…" />
      ) : data.propuestas.length === 0 ? (
        <Empty icon="chat" title="Sin propuestas todavía">
          Aparecen cuando el laboratorio (engine_ai) revisa el diario y propone alguna variante.
        </Empty>
      ) : (
        <div className="list">
          {data.propuestas.map((p, i) => {
            const st = STATE[p.estado];
            return (
              <div key={`${p.creada}-${i}`} className="list-item" style={{ display: "block", padding: "14px 20px" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <strong>{strategyName(p.estrategia)}</strong>
                  <span className={`pill ${st.cls}`}>{st.text}</span>
                  <span className="muted" style={{ fontSize: 12, marginLeft: "auto" }}>
                    {p.creada ? dateLong(p.creada) : ""}
                    {p.modelo ? ` · ${p.modelo}` : ""}
                  </span>
                </div>
                <div className="mono" style={{ fontSize: 12.5, margin: "6px 0" }}>
                  {Object.entries(p.parametros).map(([k, v]) => (
                    <span key={k} style={{ marginRight: 14 }}>
                      {k}: {p.actuales[k] !== undefined && p.actuales[k] !== null ? `${num(p.actuales[k], 4)} → ` : ""}
                      <strong>{num(v, 4)}</strong>
                    </span>
                  ))}
                </div>
                <div style={{ fontSize: 13 }}><span className="muted">Motivo: </span>{p.motivo || "—"}</div>
                <div style={{ fontSize: 13, marginTop: 4 }}>
                  <span className="muted">Resultado de la validación: </span>{validationText(p.validacion)}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {data && data.ilegibles > 0 ? (
        <p className="muted" style={{ fontSize: 12, padding: "0 20px 14px" }}>
          {data.ilegibles} línea(s) del archivo de propuestas no se han podido leer.
        </p>
      ) : null}
    </Card>
  );
}

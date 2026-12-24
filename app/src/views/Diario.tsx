import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { ExportButton } from "../components/ExportButton";
import { NoteButton } from "../components/Nota";
import { useNoteCounts } from "../lib/equipo";
import { Card, Empty, ErrorState, Segmented, VelasPill } from "../components/ui";
import { useResource } from "../lib/api";
import { DIRECTION, HORIZON, VERDICT, count, dateTime, money, num, pct, strategyName } from "../lib/format";
import { uniqueKeys } from "../lib/keys";
import type { DecisionEntry, Journal, JournalEntry, Strategy } from "../lib/types";
import { DecisionExtra } from "./DecisionExtra";

type Filter = "todo" | "decision" | "fill" | "note";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "todo", label: "Todo" },
  { value: "decision", label: "Decisiones" },
  { value: "fill", label: "Ejecuciones" },
  { value: "note", label: "Avisos" },
];

// Límites de risk/ (claves fijas de RiskVerdict.checks). En el diario, true = ese límite se ha SUPERADO.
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

/** Resumen de una entrada en una línea (lo usa también el Panel). */
export function entrySummary(e: JournalEntry): { kind: string; tone: string; title: string } {
  switch (e.tipo) {
    case "decision": {
      const v = e.verdict;
      const dir = DIRECTION[v.proposal.direction] ?? v.proposal.direction;
      const tone = v.decision === "approve" ? "good" : v.decision === "block" ? "bad" : "warn";
      return {
        kind: VERDICT[v.decision] ?? v.decision,
        tone,
        title: `${e.simbolo} · ${dir} · probabilidad ${pct(v.proposal.probability, 0)}`,
      };
    }
    case "fill": {
      const buy = e.quantity > 0;
      return {
        kind: buy ? "Compra" : "Venta",
        tone: "accent",
        title: `${e.simbolo} · ${num(Math.abs(e.quantity), 6)} a ${money(e.price)}`,
      };
    }
    case "note":
      // El informe diario trae debajo el resumen para el móvil: en el Diario basta su primera línea.
      return { kind: "Aviso", tone: "", title: e.mensaje.split("\n")[0] ?? e.mensaje };
    case "equity":
      return { kind: "Cuenta", tone: "", title: `Equity ${money(e.equity)}` };
  }
}

/** Qué entrada es, para que siga abierta la misma cuando llegan otras más nuevas. */
function entryId(e: JournalEntry): string {
  const what = e.tipo === "fill" ? `${e.quantity}@${e.price}` : e.tipo === "note" ? e.mensaje : "";
  return [e.tipo, e.at, e.simbolo, what].join("|");
}

const MAX_ENTRIES = 1000; // lo más que manda el servidor de una vez

export function Diario() {
  const [filter, setFilter] = useState<Filter>("todo");
  const [symbolInput, setSymbolInput] = useState("");
  const [symbol, setSymbol] = useState("");
  const [limit, setLimit] = useState(100);
  const [open, setOpen] = useState<string | null>(null);
  // S7e: búsqueda y filtros extra (fechas, estrategia, veredicto de riesgo y resultado de la operación)
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [strategy, setStrategy] = useState("");
  const [verdict, setVerdict] = useState("");
  const [outcome, setOutcome] = useState("");
  const strategies = useResource<{ estrategias: Strategy[] }>("/estrategias");
  const noteCounts = useNoteCounts("decision"); // S23: «Nota (n)» en cada decisión

  // espera a que se deje de escribir para filtrar
  useEffect(() => {
    const t = window.setTimeout(() => setSymbol(symbolInput.trim().toUpperCase()), 300);
    return () => window.clearTimeout(t);
  }, [symbolInput]);

  const params = new URLSearchParams({ limite: String(limit) });
  params.set("tipo", filter === "todo" ? "decision,fill,note" : filter);
  if (symbol) params.set("simbolo", symbol);
  const extra: Record<string, string> = {};
  if (since) extra.desde = since;
  if (until) extra.hasta = until;
  if (strategy) extra.estrategia = strategy;
  if (verdict) extra.veredicto = verdict;
  if (outcome) extra.resultado = outcome;
  // estrategia, veredicto y resultado solo existen en las decisiones: dejan fuera ejecuciones y avisos
  const onlyDecisions = Boolean(strategy || verdict || outcome);
  if (onlyDecisions) params.set("tipo", "decision");
  for (const [k, v] of Object.entries(extra)) params.set(k, v);
  const exportParams: Record<string, string> = { ...extra, tipo: params.get("tipo") ?? "decision,fill,note" };
  if (symbol) exportParams.simbolo = symbol;
  const filtered = Object.keys(extra).length > 0;
  const journal = useResource<Journal>(`/diario?${params.toString()}`, 15_000);
  const entries = journal.data?.entradas ?? [];
  const keys = uniqueKeys(entries, entryId);
  const total = journal.data?.total ?? 0;

  return (
    <>
      <div className="toolbar">
        <Segmented label="Tipo de entrada" value={filter} options={FILTERS} onChange={setFilter} />
        <input
          className="input"
          style={{ width: 160, height: 30 }}
          placeholder="Filtrar por activo"
          aria-label="Filtrar por activo"
          value={symbolInput}
          onChange={(e) => setSymbolInput(e.target.value)}
        />
        <span className="muted" style={{ marginLeft: "auto", fontSize: 12.5 }}>
          {journal.data ? `${entries.length} de ${count(total, "entrada", "entradas")}` : ""}
        </span>
        <ExportButton kind="diario" params={exportParams} />
        <button className="btn small ghost" onClick={journal.refresh} title="Actualizar">
          <Icon name="refresh" size={13} />
        </button>
      </div>
      <div className="toolbar" style={{ flexWrap: "wrap" }}>
        <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
          Desde
          <input className="input" type="date" style={{ height: 30 }} value={since} max={until || undefined} onChange={(e) => setSince(e.target.value)} />
        </label>
        <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
          Hasta
          <input className="input" type="date" style={{ height: 30 }} value={until} min={since || undefined} onChange={(e) => setUntil(e.target.value)} />
        </label>
        <select className="input" style={{ height: 30, width: 190 }} aria-label="Estrategia" value={strategy} onChange={(e) => setStrategy(e.target.value)}>
          <option value="">Cualquier estrategia</option>
          {(strategies.data?.estrategias ?? []).map((x) => (
            <option key={x.id} value={x.id}>{strategyName(x.id)}</option>
          ))}
        </select>
        <select className="input" style={{ height: 30, width: 170 }} aria-label="Veredicto de riesgo" value={verdict} onChange={(e) => setVerdict(e.target.value)}>
          <option value="">Cualquier veredicto</option>
          <option value="approve">Aprobada</option>
          <option value="reduce">Reducida</option>
          <option value="block">Bloqueada</option>
        </select>
        <select className="input" style={{ height: 30, width: 190 }} aria-label="Resultado de la operación" value={outcome} onChange={(e) => setOutcome(e.target.value)}>
          <option value="">Cualquier resultado</option>
          <option value="ganadora">Operación ganadora</option>
          <option value="perdedora">Operación perdedora</option>
          <option value="sin_resultado">Sin resultado aún</option>
        </select>
        {filtered ? (
          <button className="btn small ghost" onClick={() => { setSince(""); setUntil(""); setStrategy(""); setVerdict(""); setOutcome(""); }}>
            Quitar filtros
          </button>
        ) : null}
        {onlyDecisions ? <span className="muted" style={{ fontSize: 12 }}>Estos filtros solo miran decisiones.</span> : null}
      </div>

      <Card flush>
        <div className={journal.loading && journal.data ? "loading" : ""}>
          {journal.error && !journal.data ? (
            <ErrorState error={journal.error} onRetry={journal.refresh} />
          ) : !journal.data ? (
            <Empty title="Cargando…" />
          ) : entries.length === 0 ? (
            <Empty icon="diario" title="Nada que mostrar">
              {symbol || filter !== "todo" || filtered
                ? "No hay entradas con estos filtros."
                : "Aquí aparecerá cada decisión del motor con su motivo, cada ejecución y cada aviso."}
            </Empty>
          ) : (
            <div className="list">
              {entries.map((e, i) => {
                const key = keys[i]!;
                const s = entrySummary(e);
                const expandable = e.tipo === "decision";
                const isOpen = open === key;
                return (
                  <div key={key}>
                    <div
                      className={`entry ${expandable ? "clickable" : ""}`}
                      onClick={expandable ? () => setOpen(isOpen ? null : key) : undefined}
                      onKeyDown={
                        expandable
                          ? (ev) => {
                              // Solo con la fila enfocada: dentro hay botones que también se pulsan con el teclado.
                              if (ev.target === ev.currentTarget && (ev.key === "Enter" || ev.key === " ")) {
                                ev.preventDefault();
                                setOpen(isOpen ? null : key);
                              }
                            }
                          : undefined
                      }
                      role={expandable ? "button" : undefined}
                      tabIndex={expandable ? 0 : undefined}
                      aria-expanded={expandable ? isOpen : undefined}
                    >
                      <span className="entry-time">{dateTime(e.at)}</span>
                      <span>
                        <span className={`pill ${s.tone}`}>{s.kind}</span>
                      </span>
                      <span className="entry-title">
                        {s.title}{" "}
                        {e.tipo === "fill" || e.tipo === "decision" ? <VelasPill velas={e.velas} /> : null}
                      </span>
                      <span className="muted">
                        {e.tipo === "fill" ? `costes ${money(e.costs)}` : null}
                        {e.tipo === "decision" ? (
                          <NoteButton kind="decision" refId={`${e.at}|${e.simbolo}`} label={`${e.simbolo} · ${dateTime(e.at)}`} counts={noteCounts} />
                        ) : null}
                        {expandable ? (
                          <span style={{ display: "inline-flex", transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .15s" }}>
                            <Icon name="chevron" size={14} />
                          </span>
                        ) : null}
                      </span>
                      {isOpen && e.tipo === "decision" ? (
                        <div className="entry-detail" onClick={(ev) => ev.stopPropagation()}>
                          <DecisionDetail e={e} />
                          <DecisionExtra e={e} />
                        </div>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </Card>
      {journal.data && total > limit && limit < MAX_ENTRIES ? (
        <div style={{ textAlign: "center" }}>
          <button className="btn" onClick={() => setLimit(limit + 100)}>
            Cargar más
          </button>
        </div>
      ) : journal.data && total > limit ? (
        <p className="muted" style={{ textAlign: "center", fontSize: 12.5 }}>
          Aquí caben las {num(MAX_ENTRIES, 0)} más recientes. Para ver las anteriores, acota las fechas de arriba o expórtalas.
        </p>
      ) : null}
    </>
  );
}

function DecisionDetail({ e }: { e: DecisionEntry }) {
  const v = e.verdict;
  const p = v.proposal;
  const exceeded = Object.entries(v.checks)
    .filter(([, hit]) => hit)
    .map(([k]) => k);
  const reasons = v.reasons.filter((r) => r !== "ok");
  return (
    <div>
      <dl className="kv" style={{ margin: 0 }}>
        <div>
          <dt>Probabilidad del director</dt>
          <dd>{pct(p.probability, 1)}</dd>
        </div>
        <div>
          <dt>Tamaño propuesto</dt>
          <dd>{pct(p.proposed_fraction, 1)} del capital</dd>
        </div>
        <div>
          <dt>Cantidad aprobada</dt>
          <dd>{num(v.approved_quantity, 6)}</dd>
        </div>
        <div>
          <dt>Costes estimados</dt>
          <dd>{money(v.estimated_costs)}</dd>
        </div>
        <div>
          <dt>Stop</dt>
          <dd>
            {pct(p.stop_distance, 1)} · {p.stop_kind === "trailing" ? "dinámico" : "fijo"}
          </dd>
        </div>
        <div style={{ gridColumn: "span 3" }}>
          <dt>Motivo</dt>
          <dd style={{ fontWeight: 400 }}>{p.reason || "—"}</dd>
        </div>
        <div style={{ gridColumn: "1 / -1" }}>
          <dt>Riesgo</dt>
          <dd style={{ fontWeight: 400 }}>{reasons.join(" · ") || "Sin objeciones"}</dd>
        </div>
      </dl>

      <div className="checks" aria-label="Límites de riesgo">
        {exceeded.length === 0 ? (
          <span className="pill good">
            <Icon name="check" size={12} /> Todos los límites de riesgo, dentro
          </span>
        ) : (
          exceeded.map((k) => (
            <span key={k} className="pill bad">
              <Icon name="x" size={12} /> Límite superado: {CHECK_LABEL[k] ?? k.replace(/_/g, " ")}
            </span>
          ))
        )}
      </div>

      {p.contributing_signals.length ? (
        <div className="votes">
          <table className="table">
            <thead>
              <tr>
                <th>Estrategia</th>
                <th>Voto</th>
                <th className="num">Fuerza</th>
                <th className="num">Confianza</th>
                <th>Horizonte</th>
                <th>Por qué</th>
              </tr>
            </thead>
            <tbody>
              {p.contributing_signals.map((s) => (
                <tr key={s.strategy_id}>
                  <td>{strategyName(s.strategy_id)}</td>
                  <td>{DIRECTION[s.direction] ?? s.direction}</td>
                  <td className="num">{pct(s.strength, 0)}</td>
                  <td className="num">{pct(s.confidence, 0)}</td>
                  <td className="muted">{HORIZON[s.horizon] ?? s.horizon}</td>
                  <td className="muted" style={{ whiteSpace: "normal" }}>{s.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

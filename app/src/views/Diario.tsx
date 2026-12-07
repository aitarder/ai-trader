import { useEffect, useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, Segmented } from "../components/ui";
import { useResource } from "../lib/api";
import { DIRECTION, HORIZON, VERDICT, dateTime, money, num, pct, strategyName } from "../lib/format";
import type { DecisionEntry, Journal, JournalEntry } from "../lib/types";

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
      return { kind: "Aviso", tone: "", title: e.mensaje };
    case "equity":
      return { kind: "Cuenta", tone: "", title: `Equity ${money(e.equity)}` };
  }
}

export function Diario() {
  const [filter, setFilter] = useState<Filter>("todo");
  const [symbolInput, setSymbolInput] = useState("");
  const [symbol, setSymbol] = useState("");
  const [limit, setLimit] = useState(100);
  const [open, setOpen] = useState<string | null>(null);

  // espera a que se deje de escribir para filtrar
  useEffect(() => {
    const t = window.setTimeout(() => setSymbol(symbolInput.trim().toUpperCase()), 300);
    return () => window.clearTimeout(t);
  }, [symbolInput]);

  const params = new URLSearchParams({ limite: String(limit) });
  params.set("tipo", filter === "todo" ? "decision,fill,note" : filter);
  if (symbol) params.set("simbolo", symbol);
  const journal = useResource<Journal>(`/diario?${params.toString()}`, 15_000);
  const entries = journal.data?.entradas ?? [];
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
          {journal.data ? `${entries.length} de ${total} entradas` : ""}
        </span>
        <button className="btn small ghost" onClick={journal.refresh} title="Actualizar">
          <Icon name="refresh" size={13} />
        </button>
      </div>

      <Card flush>
        <div className={journal.loading && journal.data ? "loading" : ""}>
          {journal.error && !journal.data ? (
            <ErrorState error={journal.error} onRetry={journal.refresh} />
          ) : !journal.data ? (
            <Empty title="Cargando…" />
          ) : entries.length === 0 ? (
            <Empty icon="diario" title="Nada que mostrar">
              {symbol || filter !== "todo"
                ? "No hay entradas con estos filtros."
                : "Aquí aparecerá cada decisión del motor con su motivo, cada ejecución y cada aviso."}
            </Empty>
          ) : (
            <div className="list">
              {entries.map((e, i) => {
                const key = `${e.tipo}-${e.at}-${i}`;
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
                              if (ev.key === "Enter" || ev.key === " ") {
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
                      <span className="entry-title">{s.title}</span>
                      <span className="muted">
                        {e.tipo === "fill" ? `costes ${money(e.costs)}` : null}
                        {expandable ? (
                          <span style={{ display: "inline-flex", transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .15s" }}>
                            <Icon name="chevron" size={14} />
                          </span>
                        ) : null}
                      </span>
                      {isOpen && e.tipo === "decision" ? (
                        <div className="entry-detail" onClick={(ev) => ev.stopPropagation()}>
                          <DecisionDetail e={e} />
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
      {journal.data && total > limit ? (
        <div style={{ textAlign: "center" }}>
          <button className="btn" onClick={() => setLimit(limit + 100)}>
            Cargar más
          </button>
        </div>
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

import { useState } from "react";
import { Icon } from "../components/Icon";
import { NoteButton } from "../components/Nota";
import { useNoteCounts } from "../lib/equipo";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { num, strategyName } from "../lib/format";
import type { Strategy } from "../lib/types";
import { PanelEstrategias } from "./PanelEstrategias";

// Peso del ML (S20): entre 0,25 y 3; 1 = voto normal. Se dibuja de 0 a 3 con una marca en el 1.
const W_MIN = 0;
const W_MAX = 3;
const at = (w: number) => ((Math.min(W_MAX, Math.max(W_MIN, w)) - W_MIN) / (W_MAX - W_MIN)) * 100;

function weightWord(w: number): string {
  if (w >= 1.25) return "Pesa más";
  if (w <= 0.8) return "Pesa menos";
  return "Normal";
}

export function Estrategias() {
  const res = useResource<{ estrategias: Strategy[] }>("/estrategias", 60_000);
  const [open, setOpen] = useState<string | null>(null);
  const noteCounts = useNoteCounts("estrategia"); // S23
  const list = res.data?.estrategias ?? [];
  const hasModel = list.some((s) => s.peso_ml !== null);

  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;

  return (
    <>
      <PanelEstrategias />
      <Card
        title="Votos y pesos"
        subtitle={
          hasModel
            ? "Cada estrategia vota; el modelo aprendido decide cuánto cuenta su voto (1 = normal)"
            : "Aún no hay modelo aprendido aprobado: todas las estrategias votan con peso normal"
        }
        flush
      >
        {list.length === 0 ? (
          <Empty icon="estrategias" title="No hay estrategias configuradas" />
        ) : (
          <div className="list">
            {list.map((s) => {
              const isOpen = open === s.id;
              const params = Object.entries(s.parametros).filter(([, v]) => typeof v !== "object" || v === null);
              return (
                <div key={s.id} style={{ borderTop: "1px solid var(--hairline)" }} className="strategy">
                  <button
                    className="entry clickable"
                    style={{ gridTemplateColumns: "minmax(180px, 1.2fr) minmax(160px, 1fr) 150px 24px", width: "100%", border: 0, background: "transparent", textAlign: "left", font: "inherit", color: "inherit", borderTop: 0 }}
                    onClick={() => setOpen(isOpen ? null : s.id)}
                    aria-expanded={isOpen}
                  >
                    <span>
                      <span style={{ fontWeight: 550 }}>{strategyName(s.id)}</span>
                      <span className="muted mono" style={{ display: "block", fontSize: 11.5 }}>{s.id}</span>
                    </span>
                    <span>
                      {s.peso_ml === null ? (
                        <span className="muted">Peso normal (sin modelo)</span>
                      ) : (
                        <span className="meter" role="meter" aria-valuemin={W_MIN} aria-valuemax={W_MAX} aria-valuenow={s.peso_ml} aria-label={`Peso ${num(s.peso_ml, 2)}`}>
                          <span style={{ width: `${at(s.peso_ml)}%` }} />
                          <span className="mark" style={{ left: `${at(1)}%` }} />
                        </span>
                      )}
                    </span>
                    <span style={{ textAlign: "right" }}>
                      {s.peso_ml === null ? (
                        <span className="muted">—</span>
                      ) : (
                        <>
                          <strong style={{ fontVariantNumeric: "tabular-nums" }}>×{num(s.peso_ml, 2)}</strong>{" "}
                          <span className="muted" style={{ fontSize: 12 }}>{weightWord(s.peso_ml)}</span>
                        </>
                      )}
                    </span>
                    <span className="muted" style={{ display: "inline-flex", transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .15s" }}>
                      <Icon name="chevron" size={14} />
                    </span>
                  </button>
                  {isOpen ? (
                    <div style={{ padding: "0 20px 16px" }}>
                      <div style={{ marginBottom: 8 }}>
                        <NoteButton kind="estrategia" refId={s.id} label={strategyName(s.id)} counts={noteCounts} />
                      </div>
                      {params.length === 0 ? (
                        <span className="muted">Sin parámetros.</span>
                      ) : (
                        <dl className="kv" style={{ margin: 0 }}>
                          {params.map(([k, v]) => (
                            <div key={k}>
                              <dt className="mono">{k}</dt>
                              <dd>{typeof v === "number" ? num(v, 4) : String(v)}</dd>
                            </div>
                          ))}
                        </dl>
                      )}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </Card>
      <p className="muted" style={{ fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start" }}>
        <Icon name="info" size={14} />
        Los parámetros se cambian en config/strategies.yaml del motor y solo tras validarlos fuera de muestra (walk-forward).
        La app los muestra, no los edita.
      </p>
    </>
  );
}

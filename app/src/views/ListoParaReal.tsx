import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";

// S44 · «¿Listo para dinero real?»: solo lectura (GET /listo-para-real, tools/listo_para_real.py).

interface Criterio {
  key: string;
  nombre: string;
  ok: boolean;
  valor: string;
  objetivo: string;
  falta: string;
}
interface Fuente {
  fuente: string;
  listo: boolean;
  criterios: Criterio[];
}
interface Listo {
  listo: boolean;
  fuentes: Fuente[];
  aviso: string;
}

export function ListoParaReal() {
  const res = useResource<Listo>("/listo-para-real", 300_000);
  if (res.error && !res.data) return <Card title="¿Listo para dinero real?"><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card title="¿Listo para dinero real?"><Empty title="Cargando…" /></Card>;
  const d = res.data;
  return (
    <Card title="¿Listo para dinero real?" subtitle="Criterios objetivos del plan: todos deben dar ✓. Solo informa; no activa nada">
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <span className={`pill ${d.listo ? "good" : "bad"}`} style={{ alignSelf: "flex-start" }}>
          <Icon name={d.listo ? "check" : "x"} size={12} /> {d.listo ? "Todo ✓: podéis decidir pasar a real" : "Todavía no"}
        </span>
        {d.aviso ? <div className="muted" style={{ fontSize: 13 }}>{d.aviso}</div> : null}
        {d.fuentes.map((f) => (
          <div key={f.fuente}>
            <strong style={{ fontSize: 13 }}>{f.fuente}</strong>
            <ul style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: 12.5 }}>
              {f.criterios.map((c) => (
                <li key={c.key} className={c.ok ? "" : "muted"}>
                  {c.ok ? "✓" : "✗"} {c.nombre}: {c.valor} (objetivo {c.objetivo}){c.falta ? ` — ${c.falta}` : ""}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </Card>
  );
}

import { MultiLineChart } from "../components/MultiLineChart";
import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { useResource } from "../lib/api";
import { count, dateLong, dateTime, money, num, pct } from "../lib/format";
import type { Clasificacion, Competicion as Datos } from "../lib/typesCompeticion";

// Competición de bots simulados: cada noche, varias versiones repasan la sesión con los mismos precios y dinero
// ficticio. La clasificación siempre va con su veredicto: con pocas semanas, ir primero puede ser suerte.

const VEREDICTO: Record<Clasificacion["veredicto"], { texto: string; tono: string }> = {
  sin_empezar: { texto: "Sin empezar", tono: "" },
  pronto: { texto: "Aún es pronto", tono: "" },
  puede_ser_suerte: { texto: "Puede ser suerte", tono: "warn" },
  claro: { texto: "Ventaja clara", tono: "good" },
};

const noon = (day: string) => new Date(`${day}T12:00:00`);

export function Competicion() {
  const res = useResource<Datos>("/competicion", 60_000);
  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;
  const { clasificacion: c, encendida, simulando, problema, versiones } = res.data;
  const orden = versiones.map((v) => v.id);
  const nota = simulando ? "Simulando ahora la última sesión…" : problema;

  return (
    <>
      {c && c.sesiones > 0 ? (
        <Carrera c={c} nota={nota} orden={orden} />
      ) : (
        <Card title="La competición">
          <Empty icon="estadisticas" title={encendida ? "Empieza en la próxima sesión de bolsa" : "Apagada en este ordenador"}>
            {encendida
              ? "Cada noche, con la bolsa cerrada, cada versión repasa el día y aquí sale quién va ganando."
              : "Solo se simula en el ordenador del bot, con la competición encendida en config/paper_twin."}
          </Empty>
          {nota ? <p className="muted" role="status">{nota}</p> : null}
        </Card>
      )}
      <Card title="Las versiones" subtitle="Mismos valores, precios, costes y límites de riesgo. Dinero ficticio: no tocan la cuenta de IBKR">
        <ul style={{ margin: 0, paddingLeft: 18, display: "grid", gap: 8 }}>
          {versiones.map((v) => (
            <li key={v.id}>
              <strong>{v.nombre}</strong>
              {v.que_cambia ? <span className="muted">. {v.que_cambia}.</span> : null}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

function Carrera({ c, nota, orden }: { c: Clasificacion; nota: string | null; orden: string[] }) {
  const v = VEREDICTO[c.veredicto];
  const start = c.desde ? noon(c.desde).getTime() - 86_400_000 : 0; // todos salen de 100 el día anterior
  // Orden fijo, no el de la clasificación: así cada versión conserva su color aunque cambie de puesto.
  const lines = [...[...c.perfiles].sort((a, b) => orden.indexOf(a.id) - orden.indexOf(b.id)), ...c.referencias]
    .filter((s) => s.curva.length > 0)
    .map((s) => ({
      name: s.nombre,
      points: [{ t: start, v: 100 }, ...s.curva.map((p) => ({ t: noon(p.dia).getTime(), v: p.valor }))],
    }));
  return (
    <>
      <Card
        title="Quién va ganando"
        subtitle={c.desde && c.hasta ? `Del ${dateLong(noon(c.desde))} al ${dateLong(noon(c.hasta))}` : undefined}
        actions={<span className={`pill ${v.tono}`}>{v.texto}</span>}
        flush
      >
        <p style={{ margin: 0, padding: "0 20px 14px" }}>{c.texto}</p>
        <div style={{ overflowX: "auto" }}>
          <table className="table">
            <thead>
              <tr>
                <th>Versión</th>
                <th className="num">Ha ganado</th>
                <th className="num">Último día</th>
                <th className="num">Tiene</th>
                <th className="num">Peor caída</th>
                <th className="num">Operaciones</th>
                <th className="num">Costes</th>
                <th>Abierto ahora</th>
              </tr>
            </thead>
            <tbody>
              {c.perfiles.map((p, i) => (
                <tr key={p.id}>
                  <td>
                    <span className="muted">{i + 1}.</span> <strong>{p.nombre}</strong>
                  </td>
                  <td className="num"><Delta value={p.rentabilidad}>{pct(p.rentabilidad, 2, true)}</Delta></td>
                  <td className="num">{pct(p.hoy, 2, true)}</td>
                  <td className="num">{money(p.equity)}</td>
                  <td className="num">{pct(p.caida_maxima, 1)}</td>
                  <td className="num" title={count(p.ganadoras, "ganadora", "ganadoras")}>
                    {p.operaciones ? `${p.operaciones} (${pct(p.ganadoras / p.operaciones, 0)} bien)` : "0"}
                  </td>
                  <td className="num">{money(p.costes)}</td>
                  <td>{p.abiertas.map((a) => (a.cantidad < 0 ? `${a.simbolo} (a la baja)` : a.simbolo)).join(", ") || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title="La carrera día a día" subtitle="100 = el dinero al empezar. El S&P 500 y la cuenta paper están para comparar, no compiten">
        <MultiLineChart
          ariaLabel="Evolución de cada versión, base 100"
          reference={100}
          series={lines}
          formatValue={(x) => num(x, 2)}
          formatTick={(x) => num(x, 1)}
        />
        <p className="muted" style={{ fontSize: 12.5, margin: "12px 0 0" }}>
          {nota ? `${nota} ` : ""}Actualizado: {dateTime(c.actualizado)}.
        </p>
      </Card>
    </>
  );
}

import { useEffect, useState } from "react";
import { FanChart, Histogram } from "../components/FanChart";
import { Card, Empty, ErrorState, Segmented } from "../components/ui";
import { useResource } from "../lib/api";
import { compactNumber, money, num, pct } from "../lib/format";
import type { Asset, AssetMonteCarlo, SavedRun, TradesMonteCarlo } from "../lib/types";

// Dos preguntas, dos simulaciones:
// 1) «¿Qué le puede pasar a la cuenta?»: remezcla las operaciones reales (paper o un backtest) y proyecta las
//    próximas N; también reordena las ya hechas para ver la caída máxima que podría haber tocado por mala suerte.
// 2) «¿Qué puede hacer este activo?»: lo mismo que usa el director antes de cada operación: caminos de precio
//    a partir de sus retornos, probabilidad de acabar a favor y de tocar el stop.

export function MonteCarlo() {
  return (
    <>
      <AccountMonteCarlo />
      <AssetMonteCarloCard />
    </>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="card tile">
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      <div className="tile-note">{note}</div>
    </div>
  );
}

function AccountMonteCarlo() {
  const runs = useResource<{ backtests: SavedRun[] }>("/backtests/guardados", 60_000);
  const [run, setRun] = useState("");
  const [future, setFuture] = useState("100");
  const path = `/montecarlo?simulaciones=2000&futuras=${future}${run ? `&run=${encodeURIComponent(run)}` : ""}`;
  const mc = useResource<TradesMonteCarlo>(path, 120_000);
  const d = mc.data;

  return (
    <>
      <div className="toolbar">
        <select className="input" style={{ height: 30, width: 270 }} aria-label="Operaciones de" value={run} onChange={(e) => setRun(e.target.value)}>
          <option value="">Operaciones del motor (paper)</option>
          {(runs.data?.backtests ?? []).map((r) => (
            <option key={r.nombre} value={r.nombre}>
              Backtest {r.nombre}
            </option>
          ))}
        </select>
        <Segmented
          label="Operaciones a proyectar"
          value={future}
          onChange={setFuture}
          options={[
            { value: "50", label: "50" },
            { value: "100", label: "100" },
            { value: "250", label: "250" },
          ]}
        />
        <span className="muted" style={{ fontSize: 12.5 }}>
          próximas operaciones · 2.000 simulaciones
        </span>
      </div>

      {mc.error && !d ? (
        <Card>
          <ErrorState error={mc.error} onRetry={mc.refresh} />
        </Card>
      ) : !d ? (
        <Card>
          <Empty title="Calculando…" />
        </Card>
      ) : d.operaciones < 2 || !d.abanico || !d.final || !d.drawdown ? (
        <Card>
          <Empty icon="chart" title="Aún no hay operaciones cerradas suficientes">
            El Monte Carlo de la cuenta remezcla operaciones reales. Cuando el motor (o un backtest) cierre al menos
            dos, aparece aquí. Mientras, prueba con un backtest guardado en el selector de arriba.
          </Empty>
        </Card>
      ) : (
        <>
          <div className="grid-tiles">
            <Tile
              label="Probabilidad de perder"
              value={pct(d.final.prob_perder, 0)}
              note={`De acabar por debajo de ${money(d.capital)} tras ${d.futuras} operaciones`}
            />
            <Tile label="Escenario central" value={money(d.final.p50)} note={`Mitad de los casos: ${money(d.final.p25)} a ${money(d.final.p75)}`} />
            <Tile label="Caída máxima probable" value={pct(d.drawdown.p95, 1)} note={`El 95 % de los órdenes caen menos (real: ${pct(d.drawdown.real, 1)})`} />
            <Tile
              label="Superar el límite de caída"
              value={d.drawdown.prob_superar_limite === null ? "—" : pct(d.drawdown.prob_superar_limite, 1)}
              note={d.drawdown.limite === null ? "Sin límite configurado en riesgo" : `Límite de riesgo: ${pct(d.drawdown.limite, 0)}`}
            />
          </div>

          <Card title="Cuenta en las próximas operaciones" subtitle={`Remezclando las ${d.operaciones} operaciones cerradas, con sus costes reales`}>
            <FanChart
              fan={d.abanico}
              paths={d.caminos}
              reference={{ value: d.capital ?? 0, label: "Capital" }}
              formatValue={(v) => compactNumber(v)}
              stepLabel={(s) => (s === 0 ? "Hoy" : `+${s} op.`)}
              ariaLabel="Abanico de la cuenta simulada"
            />
          </Card>

          <div className="grid-2">
            <Card title="Dónde acaba la cuenta" subtitle="Reparto del capital final en las simulaciones">
              <Histogram
                bins={d.histograma ?? []}
                reference={{ value: d.capital ?? 0, label: "El capital inicial" }}
                formatValue={(v) => compactNumber(v)}
                ariaLabel="Histograma del capital final"
              />
            </Card>
            <Card title="Caída máxima si el orden hubiera sido otro" subtitle="Las mismas operaciones, en 2.000 órdenes distintos">
              <DrawdownTable dd={d.drawdown} />
            </Card>
          </div>
        </>
      )}
    </>
  );
}

function DrawdownTable({ dd }: { dd: NonNullable<TradesMonteCarlo["drawdown"]> }) {
  const rows: [string, number, string][] = [
    ["Con el orden real", dd.real, "Lo que pasó"],
    ["Media", dd.media, ""],
    ["Mediana (p50)", dd.p50, "La mitad de los órdenes caen menos"],
    ["p90", dd.p90, "1 de cada 10 cae más"],
    ["p95", dd.p95, "1 de cada 20 cae más"],
    ["p99", dd.p99, "1 de cada 100 cae más"],
  ];
  const max = Math.max(...rows.map((r) => r[1]), dd.limite ?? 0, 0.0001);
  return (
    <table className="table">
      <tbody>
        {rows.map(([label, v, note]) => (
          <tr key={label}>
            <td>
              {label}
              {note ? <div className="muted" style={{ fontSize: 11.5 }}>{note}</div> : null}
            </td>
            <td style={{ width: "40%" }}>
              <span className="meter" title={pct(v, 1)}>
                <span style={{ width: `${(v / max) * 100}%`, background: dd.limite !== null && v > dd.limite ? "var(--series-2)" : undefined }} />
                {dd.limite !== null ? <i className="mark" style={{ left: `${(dd.limite / max) * 100}%` }} /> : null}
              </span>
            </td>
            <td className="num">{pct(v, 1)}</td>
          </tr>
        ))}
        <tr>
          <td>Ruina (cuenta a cero)</td>
          <td />
          <td className="num">{pct(dd.prob_ruina, 2)}</td>
        </tr>
      </tbody>
    </table>
  );
}

function AssetMonteCarloCard() {
  const assets = useResource<{ activos: Asset[] }>("/activos", 300_000);
  const list = assets.data?.activos ?? [];
  const [symbol, setSymbol] = useState("");
  const [horizon, setHorizon] = useState("20");
  const [stop, setStop] = useState("5");
  const [direction, setDirection] = useState("long");
  useEffect(() => {
    if (!symbol && list.length) setSymbol(list[0]!.simbolo);
  }, [list, symbol]);
  const stopFrac = Math.min(0.5, Math.max(0.005, Number(stop) / 100 || 0.05));
  const h = Math.min(250, Math.max(1, Math.round(Number(horizon)) || 20));
  const path = symbol
    ? `/montecarlo/activo?simbolo=${encodeURIComponent(symbol)}&horizonte=${h}&stop=${stopFrac}&direccion=${direction}&simulaciones=2000`
    : null;
  const mc = useResource<AssetMonteCarlo>(path, 300_000);
  const d = mc.data;

  return (
    <Card
      title="Monte Carlo de un activo"
      subtitle="El contraste que hace el director antes de proponer una operación: caminos de precio a partir de sus retornos recientes"
    >
      <div className="form-row" style={{ marginBottom: 14 }}>
        <label>
          Activo
          <select className="input" style={{ height: 30, width: 140 }} value={symbol} onChange={(e) => setSymbol(e.target.value)}>
            {list.map((a) => (
              <option key={a.simbolo} value={a.simbolo}>
                {a.simbolo}
              </option>
            ))}
          </select>
        </label>
        <label>
          Sentido
          <Segmented
            label="Sentido"
            value={direction}
            onChange={setDirection}
            options={[
              { value: "long", label: "Compra" },
              { value: "short", label: "Venta corta" },
            ]}
          />
        </label>
        <label>
          Horizonte (velas)
          <input className="input" style={{ height: 30, width: 90 }} type="number" min={1} max={250} value={horizon} onChange={(e) => setHorizon(e.target.value)} />
        </label>
        <label>
          Stop (% del precio)
          <input className="input" style={{ height: 30, width: 90 }} type="number" min={0.5} max={50} step={0.5} value={stop} onChange={(e) => setStop(e.target.value)} />
        </label>
      </div>
      {list.length === 0 && assets.data ? (
        <Empty icon="chart" title="No hay velas guardadas todavía" />
      ) : mc.error && !d ? (
        <ErrorState error={mc.error} onRetry={mc.refresh} />
      ) : !d ? (
        <Empty title="Calculando…" />
      ) : !d.abanico ? (
        <Empty title="Muy pocas velas para simular" />
      ) : (
        <>
          <div className="grid-tiles" style={{ marginBottom: 14 }}>
            <Tile label="Probabilidad a favor" value={pct(d.probabilidad, 0)} note={`De acabar ganando en ${d.horizonte} velas, tras costes`} />
            <Tile label="Toca el stop" value={pct(d.prob_stop, 0)} note={`Stop en ${num(d.stop, 2)} (${pct(stopFrac, 1)} del precio)`} />
            <Tile label="Resultado medio" value={pct(d.resultado_medio, 2, true)} note="Por operación, con el stop aplicado" />
            <Tile label="Precio actual" value={num(d.ultimo, 2)} note={`Con ${d.retornos} retornos de historia`} />
          </div>
          <FanChart
            fan={d.abanico}
            paths={d.caminos}
            reference={d.stop !== undefined ? { value: d.stop, label: "Stop", tone: "bad" } : undefined}
            formatValue={(v) => num(v, v >= 100 ? 0 : 2)}
            stepLabel={(s) => (s === 0 ? "Ahora" : `+${s}`)}
            ariaLabel={`Abanico de precio simulado de ${d.simbolo ?? ""}`}
          />
          <p className="muted" style={{ fontSize: 11.5, marginBottom: 0 }}>
            Caminos sin el stop para ver todo el abanico; la probabilidad y el resultado medio sí lo aplican. Coste
            supuesto: 0,1 % por operación.
          </p>
        </>
      )}
    </Card>
  );
}

import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  TickMarkType,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type LineData,
  type SeriesMarker,
  type Time,
  type WhitespaceData,
} from "lightweight-charts";
import { useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Delta, Empty, ErrorState } from "../components/ui";
import { AnalisisPrimitive, GROUPS, type Group } from "../lib/analisisPrimitive";
import { CLAUDE_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";
import { DIRECTION, VERDICT, clock, count, dateLong, money, num, pct, signedMoney, strategyName } from "../lib/format";
import { bollinger, donchian, num as param, rsi, sma, type Series } from "../lib/indicators";
import { uniqueKeys } from "../lib/keys";
import { useSettings } from "../lib/settings";
import { readStored, writeStored } from "../lib/storage";
import type { AnalisisGrafico, Asset, CandleData, SavedRun, Strategy } from "../lib/types";
import { isIntraday } from "../lib/velas";

// Gráfico de velas estilo TradingView (lightweight-charts, de TradingView, licencia Apache 2.0):
// velas y volumen, indicadores de cada estrategia con SUS parámetros, entradas y salidas, stop de cada operación,
// decisiones con los votos, y un panel inferior con el RSI. Pasa el ratón por una vela para ver qué decidió el motor.

type Layer = "trend" | "bollinger" | "rsi" | "volumen" | "operaciones" | "stops" | "decisiones";

const LAYERS: { id: Layer; label: string; hint: string }[] = [
  { id: "operaciones", label: "Entradas y salidas", hint: "Flechas en cada ejecución" },
  { id: "stops", label: "Stops", hint: "Stop inicial de cada operación y el actual" },
  { id: "decisiones", label: "Decisiones", hint: "Puntos donde el riesgo bloqueó o redujo" },
  { id: "trend", label: "Trend: medias y Donchian", hint: "trend_v1" },
  { id: "bollinger", label: "Mean reversion: Bollinger", hint: "mean_reversion_v1" },
  { id: "rsi", label: "RSI", hint: "Panel inferior" },
  { id: "volumen", label: "Volumen", hint: "Barras al pie" },
];

const LAYERS_KEY = "ai-trader.graficos.capas.v1";

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}

/** Cuándo es una vela o una operación: el día y, si hay varias velas al día, también la hora (la de aquí). */
function whenText(t: number, intraday: boolean): string {
  const at = new Date(t * 1000);
  return intraday ? `${dateLong(at)}, ${clock(at)}` : dateLong(at);
}

/** Serie de líneas con huecos donde el indicador aún no tiene valor. */
function line(times: Time[], values: Series): (LineData | WhitespaceData)[] {
  return times.map((time, i) => {
    const v = values[i];
    return v === null || v === undefined ? { time } : { time, value: v };
  });
}

export function Graficos() {
  const { settings } = useSettings();
  const assets = useResource<{ activos: Asset[] }>("/activos", 60_000);
  const runs = useResource<{ backtests: SavedRun[] }>("/backtests/guardados", 60_000);
  const strategies = useResource<{ estrategias: Strategy[] }>("/estrategias", 300_000);
  const [symbol, setSymbol] = useState<string | null>(null);
  const [run, setRun] = useState<string>("");
  const [layers, setLayers] = useState<Set<Layer>>(() => {
    try {
      const raw = readStored(LAYERS_KEY);
      if (raw) return new Set(JSON.parse(raw) as Layer[]);
    } catch {
      /* por defecto */
    }
    return new Set<Layer>(["operaciones", "stops", "decisiones", "trend", "rsi", "volumen"]);
  });
  useEffect(() => writeStored(LAYERS_KEY, JSON.stringify([...layers])), [layers]);

  const list = assets.data?.activos ?? [];
  useEffect(() => {
    if (!symbol && list.length) setSymbol((list.find((a) => a.abierta) ?? list[0])!.simbolo);
  }, [list, symbol]);

  const path = symbol ? `/velas?simbolo=${encodeURIComponent(symbol)}&limite=2000${run ? `&run=${encodeURIComponent(run)}` : ""}` : null;
  const data = useResource<CandleData>(path, 60_000);

  const params = useMemo(() => {
    const by = Object.fromEntries((strategies.data?.estrategias ?? []).map((s) => [s.id, s.parametros]));
    const t = by["trend_v1"];
    const m = by["mean_reversion_v1"];
    return {
      fast: param(t, "fast_ma", 20),
      slow: param(t, "slow_ma", 50),
      channel: param(t, "donchian_window", 20),
      bbWindow: param(m, "bb_window", 20),
      bbStd: param(m, "bb_std", 2),
      rsiPeriod: param(m, "rsi_period", 14),
      rsiLow: param(m, "rsi_oversold", 30),
      rsiHigh: param(m, "rsi_overbought", 70),
    };
  }, [strategies.data]);

  // S37: «Analizar este gráfico». Los dibujos los calcula el motor; Claude solo explica.
  const api = useApiClient();
  const [marco, setMarco] = useState<"1d" | "1h">("1d");
  const [analysis, setAnalysis] = useState<AnalisisGrafico | null>(null);
  const [shown, setShown] = useState<Set<Group>>(new Set(GROUPS.map((g) => g.id)));
  const [asking, setAsking] = useState(false);
  const [aError, setAError] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    setAnalysis(null); // otro activo o marco: los dibujos de antes ya no valen, ni los que vengan en camino
    setAError(null);
    return () => request.current?.abort();
  }, [symbol, marco]);
  const analyze = (q: string) => {
    if (!symbol || asking) return;
    const control = new AbortController();
    request.current = control;
    setAsking(true);
    setAError(null);
    const qs = `marco=${marco}&claude=1${q.trim() ? `&pregunta=${encodeURIComponent(q.trim().slice(0, 500))}` : ""}`;
    api<AnalisisGrafico>(`/analisis/grafico/${encodeURIComponent(symbol)}?${qs}`, { timeoutMs: CLAUDE_TIMEOUT_MS, signal: control.signal })
      .then((a) => {
        if (control.signal.aborted) return;
        setAnalysis(a);
        setShown(new Set(GROUPS.map((g) => g.id)));
      })
      .catch((e: unknown) => {
        if (!control.signal.aborted) setAError(e instanceof Error ? e.message : "No se pudo analizar el gráfico.");
      })
      .finally(() => setAsking(false));
  };
  const toggleGroup = (id: Group) =>
    setShown((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const toggle = (id: Layer) =>
    setLayers((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  if (assets.error && !assets.data) return <Card><ErrorState error={assets.error} onRetry={assets.refresh} /></Card>;

  return (
    <>
      <div className="toolbar">
        <select className="input" style={{ height: 30, width: 150 }} aria-label="Activo" value={symbol ?? ""} onChange={(e) => setSymbol(e.target.value)}>
          {list.length === 0 ? <option value="">Sin datos</option> : null}
          {list.map((a) => (
            <option key={a.simbolo} value={a.simbolo}>
              {a.simbolo}
              {a.abierta ? " ●" : ""}
            </option>
          ))}
        </select>
        <select className="input" style={{ height: 30, width: 270 }} aria-label="Operaciones de" value={run} onChange={(e) => setRun(e.target.value)}>
          <option value="">Operaciones del motor (paper)</option>
          {(runs.data?.backtests ?? []).map((r) => (
            <option key={r.nombre} value={r.nombre}>
              Backtest {r.nombre}
            </option>
          ))}
        </select>
        <span className="muted" style={{ fontSize: 12.5 }}>
          {data.data ? `${count(data.data.velas.length, "vela", "velas")} · ${count(data.data.operaciones.length, "operación cerrada", "operaciones cerradas")}` : ""}
          {settings.demo ? " · datos ficticios" : ""}
        </span>
        <button className="btn small ghost" style={{ marginLeft: "auto" }} onClick={data.refresh} title="Actualizar">
          <Icon name="refresh" size={13} />
        </button>
      </div>

      <div className="layer-bar" role="group" aria-label="Qué se dibuja">
        {LAYERS.map((l) => (
          <button key={l.id} className="chip" aria-pressed={layers.has(l.id)} title={l.hint} onClick={() => toggle(l.id)}>
            {layers.has(l.id) ? <Icon name="check" size={12} /> : null} {l.label}
          </button>
        ))}
      </div>

      <div className="analyze-bar" role="group" aria-label="Analizar este gráfico">
        <button className="btn small" disabled={!symbol || asking} onClick={() => analyze("")}>
          <Icon name="chart" size={13} /> {asking ? "Analizando…" : "Analizar este gráfico"}
        </button>
        <select className="input" style={{ height: 30, width: 90 }} aria-label="Marco de tiempo" value={marco} onChange={(e) => setMarco(e.target.value as "1d" | "1h")}>
          <option value="1d">Diario</option>
          <option value="1h">1 hora</option>
        </select>
        <form
          className="analyze-ask"
          onSubmit={(e) => {
            e.preventDefault();
            analyze(question);
          }}
        >
          <input className="input" aria-label="Pregunta sobre este gráfico" placeholder="Pregunta sobre este gráfico…" maxLength={500} value={question} onChange={(e) => setQuestion(e.target.value)} />
          <button className="btn small ghost" type="submit" disabled={!symbol || asking || !question.trim()}>
            Preguntar
          </button>
        </form>
        {analysis ? (
          <button className="btn small ghost" onClick={() => setAnalysis(null)} title="Quitar todos los dibujos del análisis">
            <Icon name="x" size={13} /> Quitar dibujos
          </button>
        ) : null}
      </div>
      {aError ? <p className="analyze-error" role="alert">{aError}</p> : null}
      {analysis ? <AnalysisLegend a={analysis} shown={shown} onToggle={toggleGroup} /> : null}

      <Card flush>
        {list.length === 0 && assets.data ? (
          <Empty icon="chart" title="No hay velas guardadas">
            El motor guarda las velas de sus activos cada vez que actualiza los datos. En cuanto haya, aparecen aquí.
          </Empty>
        ) : data.error && !data.data ? (
          <ErrorState error={data.error} onRetry={data.refresh} />
        ) : !data.data ? (
          <Empty title="Cargando…" />
        ) : (
          <TradingChart data={data.data} layers={layers} params={params} analysis={analysis && analysis.simbolo === data.data.simbolo ? analysis : null} shown={shown} />
        )}
      </Card>

      {data.data && data.data.operaciones.length ? <TradesTable data={data.data} /> : null}
      <p className="muted" style={{ fontSize: 11.5 }}>
        Gráfico con <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView Lightweight Charts™</a>.
        Indicadores calculados con los parámetros actuales de cada estrategia.
      </p>
    </>
  );
}

interface Params {
  fast: number;
  slow: number;
  channel: number;
  bbWindow: number;
  bbStd: number;
  rsiPeriod: number;
  rsiLow: number;
  rsiHigh: number;
}

function TradingChart({ data, layers, params, analysis, shown }: { data: CandleData; layers: Set<Layer>; params: Params; analysis: AnalisisGrafico | null; shown: Set<Group> }) {
  const host = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const [hoverT, setHoverT] = useState<number | null>(null);
  const [theme, setTheme] = useState(0);
  const intraday = useMemo(() => isIntraday(data.velas.map((b) => b.t)), [data]);
  // Trozo que se está mirando, en velas desde la última. El gráfico se rehace al llegar datos (cada minuto) y al poner
  // o quitar una capa: sin esto, cada vez se perdía el zoom.
  const zoom = useRef<{ of: string; from: number; to: number } | null>(null);

  // Repinta al cambiar claro/oscuro (los colores salen de las variables CSS).
  useEffect(() => {
    const obs = new MutationObserver(() => setTheme((x) => x + 1));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onMq = () => setTheme((x) => x + 1);
    mq.addEventListener("change", onMq);
    return () => {
      obs.disconnect();
      mq.removeEventListener("change", onMq);
    };
  }, []);

  useEffect(() => {
    const el = host.current;
    if (!el || data.velas.length === 0) return;
    const ink2 = cssVar("--ink-2");
    const grid = cssVar("--hairline");
    const surface = cssVar("--surface");
    const up = "#089981";
    const down = "#f23645";
    const s1 = cssVar("--series-1");
    const s2 = cssVar("--series-2");

    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: surface },
        textColor: ink2,
        fontFamily: getComputedStyle(document.body).fontFamily,
        fontSize: 11,
        panes: { separatorColor: grid, separatorHoverColor: grid, enableResize: true },
      },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      rightPriceScale: { borderColor: grid },
      timeScale: {
        borderColor: grid,
        timeVisible: intraday,
        rightOffset: 6,
        // La hora de aquí, como en el resto de la app: la librería pone la universal.
        tickMarkFormatter: (t: Time, type: TickMarkType) => (type >= TickMarkType.Time ? clock(new Date((t as number) * 1000)) : null),
      },
      crosshair: { mode: CrosshairMode.Normal },
      localization: { locale: "es-ES", timeFormatter: (t: Time) => whenText(t as number, intraday) },
    });
    chartRef.current = chart;

    const times = data.velas.map((b) => b.t as Time);
    const closes = data.velas.map((b) => b.c);
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: up,
      downColor: down,
      borderUpColor: up,
      borderDownColor: down,
      wickUpColor: up,
      wickDownColor: down,
      priceLineVisible: true,
    });
    candles.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: layers.has("volumen") ? 0.2 : 0.06 } });
    candles.setData(data.velas.map((b) => ({ time: b.t as Time, open: b.o, high: b.h, low: b.l, close: b.c })));

    if (layers.has("volumen")) {
      const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
      vol.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      vol.setData(data.velas.map((b) => ({ time: b.t as Time, value: b.v, color: b.c >= b.o ? "rgba(8,153,129,0.35)" : "rgba(242,54,69,0.35)" })));
    }

    const overlay = (values: Series, color: string, title: string, style: LineStyle = LineStyle.Solid, width: 1 | 2 = 1) => {
      const s = chart.addSeries(LineSeries, { color, lineWidth: width, lineStyle: style, title, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      s.setData(line(times, values));
    };

    if (layers.has("trend")) {
      overlay(sma(closes, params.fast), s1, `MA ${params.fast}`, LineStyle.Solid, 2);
      overlay(sma(closes, params.slow), "#f47230", `MA ${params.slow}`, LineStyle.Solid, 2);
      const d = donchian(data.velas.map((b) => b.h), data.velas.map((b) => b.l), params.channel);
      overlay(d.upper, ink2, `Donchian ${params.channel}`, LineStyle.Dotted);
      overlay(d.lower, ink2, "", LineStyle.Dotted);
    }
    if (layers.has("bollinger")) {
      const bb = bollinger(closes, params.bbWindow, params.bbStd);
      overlay(bb.upper, "#6a4ce2", `Bollinger ${params.bbWindow}, ${params.bbStd}`);
      overlay(bb.mid, "#6a4ce2", "", LineStyle.Dashed);
      overlay(bb.lower, "#6a4ce2", "");
    }

    // Stop inicial de cada operación: segmento horizontal de la entrada a la salida.
    if (layers.has("stops")) {
      const pts: (LineData | WhitespaceData)[] = [];
      const ops = [...data.operaciones].sort((a, b) => a.entrada - b.entrada);
      for (const t of times) {
        const op = ops.find((o) => o.stop_inicial !== null && (t as number) >= o.entrada && (t as number) <= o.salida);
        pts.push(op ? { time: t, value: op.stop_inicial! } : { time: t });
      }
      const stopSeries = chart.addSeries(LineSeries, { color: s2, lineWidth: 1, lineStyle: LineStyle.Dashed, title: "Stop", priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      stopSeries.setData(pts);
      if (data.stop_actual !== null) {
        candles.createPriceLine({ price: data.stop_actual, color: s2, lineWidth: 2, lineStyle: LineStyle.Solid, axisLabelVisible: true, title: "Stop actual" });
      }
    }

    const markers: SeriesMarker<Time>[] = [];
    if (layers.has("operaciones")) {
      for (const f of data.ejecuciones) {
        const buy = f.cantidad > 0;
        markers.push({
          time: snap(times, f.t),
          position: buy ? "belowBar" : "aboveBar",
          color: buy ? up : down,
          shape: buy ? "arrowUp" : "arrowDown",
          size: 1.4,
        });
      }
    }
    if (layers.has("decisiones")) {
      for (const d of data.decisiones) {
        if (d.veredicto === "approve") continue;
        markers.push({
          time: snap(times, d.t),
          position: "aboveBar",
          color: d.veredicto === "block" ? s2 : "#f2a600",
          shape: "circle",
          size: 0.8,
        });
      }
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    createSeriesMarkers(candles, markers);

    if (layers.has("rsi")) {
      const r = chart.addSeries(LineSeries, { color: "#6a4ce2", lineWidth: 1, title: `RSI ${params.rsiPeriod}`, priceLineVisible: false }, 1);
      r.setData(line(times, rsi(closes, params.rsiPeriod)));
      r.createPriceLine({ price: params.rsiHigh, color: grid, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: "" });
      r.createPriceLine({ price: params.rsiLow, color: grid, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: "" });
      const panes = chart.panes();
      panes[1]?.setHeight(110);
    }

    if (analysis) {
      // Dibujos del motor sobre las velas (cajas y camino llegan al futuro: se deja sitio a la derecha).
      const prim = new AnalisisPrimitive(analysis, data.velas.map((b) => b.t), shown);
      candles.attachPrimitive(prim);
      chart.timeScale().applyOptions({ rightOffset: prim.futureBars() });
    }

    chart.timeScale().fitContent();
    const of = `${data.simbolo}|${analysis?.as_of ?? ""}`;
    const last = data.velas.length - 1;
    if (zoom.current?.of === of) {
      chart.timeScale().setVisibleLogicalRange({ from: last + zoom.current.from, to: last + zoom.current.to });
    }
    chart.subscribeCrosshairMove((p) => setHoverT(p.time === undefined ? null : (p.time as number)));
    return () => {
      const seen = chart.timeScale().getVisibleLogicalRange();
      zoom.current = seen && { of, from: seen.from - last, to: seen.to - last };
      chart.remove();
      chartRef.current = null;
    };
  }, [data, intraday, layers, params, theme, analysis, shown]);

  const info = useMemo(() => {
    const t = hoverT ?? data.velas[data.velas.length - 1]?.t ?? null;
    if (t === null) return null;
    const bar = data.velas.find((b) => b.t === t);
    const idx = data.velas.findIndex((b) => b.t === t);
    const prevT = idx > 0 ? data.velas[idx - 1]!.t : -Infinity;
    const decision = data.decisiones.find((d) => d.t > prevT && d.t <= t) ?? null;
    const fills = data.ejecuciones.filter((f) => f.t > prevT && f.t <= t);
    return { bar, decision, fills, prev: idx > 0 ? data.velas[idx - 1] : undefined };
  }, [hoverT, data]);

  if (data.velas.length === 0) return <Empty icon="chart" title="Sin velas para este activo" />;

  const b = info?.bar;
  const ch = b && info?.prev ? b.c / info.prev.c - 1 : null;
  return (
    <div>
      <div className="ohlc">
        <strong>{data.simbolo}</strong>
        {b ? (
          <>
            <span>{whenText(b.t, intraday)}</span>
            <span>A {num(b.o, 2)}</span>
            <span>M {num(b.h, 2)}</span>
            <span>m {num(b.l, 2)}</span>
            <span>C {num(b.c, 2)}</span>
            {ch !== null ? <Delta value={ch}>{pct(ch, 2, true)}</Delta> : null}
          </>
        ) : null}
        {info?.fills.map((f, i) => (
          <span key={i} className={`pill ${f.cantidad > 0 ? "good" : "bad"}`}>
            {f.cantidad > 0 ? "Compra" : "Venta"} {num(Math.abs(f.cantidad), 4)} a {num(f.precio, 2)}
          </span>
        ))}
        {info?.decision ? (
          <span className="ohlc-decision">
            <span className={`pill ${info.decision.veredicto === "approve" ? "good" : info.decision.veredicto === "block" ? "bad" : "warn"}`}>
              {VERDICT[info.decision.veredicto] ?? info.decision.veredicto}
            </span>
            {DIRECTION[info.decision.direccion] ?? info.decision.direccion} · prob. {pct(info.decision.probabilidad, 0)} ·{" "}
            {info.decision.votos.map((v) => `${strategyName(v.estrategia)}: ${DIRECTION[v.voto] ?? v.voto}`).join(" · ")}
          </span>
        ) : null}
      </div>
      <div ref={host} className="tv-chart" />
    </div>
  );
}

/** Lleva una marca a la vela de su sesión (la primera vela con cierre en o después de ese momento). */
function snap(times: Time[], t: number): Time {
  for (const x of times) if ((x as number) >= t) return x;
  return times[times.length - 1] ?? (t as Time);
}

function TradesTable({ data }: { data: CandleData }) {
  const ops = [...data.operaciones].reverse();
  const keys = uniqueKeys(ops, (o) => `${o.entrada}-${o.salida}`);
  const intraday = isIntraday(data.velas.map((b) => b.t));
  return (
    <Card title={`Operaciones en ${data.simbolo}`} subtitle="Entrada, salida, stop inicial y resultado neto de costes" flush>
      <div style={{ maxHeight: 320, overflow: "auto" }}>
        <table className="table">
          <thead>
            <tr>
              <th>Entrada</th>
              <th>Salida</th>
              <th>Sentido</th>
              <th className="num">Precio entrada</th>
              <th className="num">Stop inicial</th>
              <th>Stop</th>
              <th className="num">Resultado</th>
            </tr>
          </thead>
          <tbody>
            {ops.map((o, i) => (
              <tr key={keys[i]}>
                <td>{whenText(o.entrada, intraday)}</td>
                <td>{whenText(o.salida, intraday)}</td>
                <td>{DIRECTION[o.direccion] ?? o.direccion}</td>
                <td className="num">{money(o.precio_entrada)}</td>
                <td className="num">{o.stop_inicial === null ? "—" : money(o.stop_inicial)}</td>
                <td className="muted">{o.tipo_stop === "trailing" ? "Dinámico" : o.tipo_stop === "fixed" ? "Fijo" : "—"}</td>
                <td className="num">
                  <Delta value={o.resultado_neto ?? 0}>{signedMoney(o.resultado_neto)}</Delta>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

/** Leyenda de los dibujos (cada grupo se puede quitar o poner) y el texto que explica el análisis. */
function AnalysisLegend({ a, shown, onToggle }: { a: AnalisisGrafico; shown: Set<Group>; onToggle: (g: Group) => void }) {
  const idea = a.idea;
  return (
    <Card className="analysis-card">
      <div className="layer-bar" role="group" aria-label="Dibujos del análisis">
        {GROUPS.map((g) => (
          <button key={g.id} className="chip" aria-pressed={shown.has(g.id)} title={g.hint} onClick={() => onToggle(g.id)}>
            <span className="swatch" style={{ background: g.color }} aria-hidden="true" />
            {g.label}
          </button>
        ))}
        <span className="pill">{a.mercado.etiqueta}</span>
        {idea.hay ? (
          <span className={`pill ${idea.direccion === "long" ? "good" : "bad"}`}>
            Idea: {DIRECTION[idea.direccion ?? ""] ?? idea.direccion} · prob. {pct(idea.probabilidad ?? 0, 0)}
          </span>
        ) : (
          <span className="pill">Sin idea de operación ahora</span>
        )}
      </div>
      <p className="analysis-text">{a.texto}</p>
      <p className="muted" style={{ fontSize: 11.5 }}>
        {a.texto_origen === "claude" ? "Texto redactado por Claude a partir de estos datos. " : "Texto de plantilla. "}
        {a.aviso} Cálculo con velas hasta {new Date(a.as_of).toLocaleString("es-ES")}.
      </p>
    </Card>
  );
}

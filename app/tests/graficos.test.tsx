import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { DeepPartial, LogicalRange, TickMarkFormatter, Time, TimeChartOptions, TimeFormatterFn } from "lightweight-charts";
import { TickMarkType } from "lightweight-charts";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AnalisisPrimitive } from "../src/lib/analisisPrimitive";
import { demoRequest } from "../src/lib/demo";
import type { AnalisisGrafico, CandleData } from "../src/lib/types";
import { barsPerStep, isIntraday } from "../src/lib/velas";
import { Graficos } from "../src/views/Graficos";
import { FakeServer, advance, later, renderWithApp, saveSettings } from "./helpers";

// Gráficos: el de verdad necesita un lienzo, así que aquí es uno falso que apunta lo que se le pide.

class FakeChart {
  range: { from: number; to: number } | null = null;
  constructor(readonly options: DeepPartial<TimeChartOptions>) {}
  timeScale = () => ({
    fitContent: () => (this.range = { from: 0, to: 99 }),
    applyOptions: () => undefined,
    getVisibleLogicalRange: () => this.range as LogicalRange | null,
    setVisibleLogicalRange: (r: { from: number; to: number }) => (this.range = r),
  });
  addSeries = () => ({
    setData: () => undefined,
    createPriceLine: () => undefined,
    attachPrimitive: () => undefined,
    priceScale: () => ({ applyOptions: () => undefined }),
  });
  panes = () => [];
  subscribeCrosshairMove = () => undefined;
  remove = () => undefined;
}
const charts: FakeChart[] = [];
vi.mock("lightweight-charts", async (original) => ({
  ...(await original<typeof import("lightweight-charts")>()),
  createChart: (_: HTMLElement, options: DeepPartial<TimeChartOptions>) => {
    const chart = new FakeChart(options);
    charts.push(chart);
    return chart;
  },
  createSeriesMarkers: () => undefined,
}));
beforeEach(() => void charts.splice(0));

const DAY = 86_400;
/** Cierres de una sesión de Nueva York (de 14:30 a 21:00, hora universal), durante ``days`` días. */
function session(minutes: number, days: number, end = Date.UTC(2026, 11, 23) / 1000): number[] {
  const out: number[] = [];
  for (let d = days - 1; d >= 0; d--) {
    const open = end - d * DAY + 14.5 * 3600;
    for (let t = open + minutes * 60; t < open + 6.5 * 3600; t += minutes * 60) out.push(t);
    out.push(open + 6.5 * 3600);
  }
  return out;
}

describe("cuánto ocupa un paso del análisis", () => {
  it.each([
    ["un día, con velas de 1 hora de una acción", session(60, 40), DAY, 7],
    ["un día, con velas de 15 minutos", session(15, 40), DAY, 26],
    ["un día, con velas diarias", session(390, 40), DAY, 1],
    ["un día, con velas de 1 hora de cripto", Array.from({ length: 480 }, (_, i) => (i + 1) * 3600), DAY, 24],
    ["una hora, con velas de 15 minutos", session(15, 40), 3600, 4],
  ])("%s", (_, times, step, expected) => expect(barsPerStep(times, step)).toBe(expected));

  it("se deja sitio para todo el camino a la derecha", () => {
    const a = { paso_segundos: DAY, idea: { hay: true, horizonte_velas: 10 }, camino: null } as unknown as AnalisisGrafico;
    expect(new AnalisisPrimitive(a, session(60, 40), new Set()).futureBars()).toBe(76);
  });

  it("sabe si hace falta la hora", () => {
    expect(isIntraday(session(60, 5))).toBe(true);
    expect(isIntraday(session(390, 5))).toBe(false);
    expect(isIntraday([1])).toBe(false);
  });
});

function candles(simbolo: string, times: number[]): CandleData {
  return {
    simbolo, clase: "stock", abierta: false, stop_actual: null, ejecuciones: [], decisiones: [],
    velas: times.map((t) => ({ t, o: 10, h: 11, l: 9, c: 10.5, v: 100 })),
    operaciones: [
      { direccion: "long", entrada: times[1]!, salida: times[3]!, precio_entrada: 10, resultado_neto: 5, stop_inicial: 9, tipo_stop: "fixed" },
    ],
  };
}

function server(times: number[]): FakeServer {
  saveSettings({});
  return new FakeServer()
    .withDemoData()
    .on("GET /activos", { activos: [{ simbolo: "AAPL", clase: "stock", abierta: true }, { simbolo: "MSFT", clase: "stock", abierta: false }] })
    .on("GET /velas", (c: { path: string }) => candles(c.path.includes("MSFT") ? "MSFT" : "AAPL", times))
    .install();
}
const chart = () => charts.at(-1)!;
/** El gráfico se crea justo después de pintar la pantalla: que se vea el texto no quiere decir que ya esté. */
const drawn = async () => {
  await waitFor(() => expect(charts).not.toHaveLength(0));
  return chart();
};

describe("Gráficos", () => {
  it("el zoom no se pierde cuando llegan velas nuevas ni al quitar una capa; otro activo empieza de cero", async () => {
    vi.useFakeTimers();
    const times = session(60, 20);
    const api = server(times);
    renderWithApp(<Graficos />);
    await advance(1000);
    chart().range = { from: 100, to: 139 };
    api.on("GET /velas", candles("AAPL", [...times, times.at(-1)! + DAY]));
    const before = charts.length;
    await advance(61_000);
    expect(charts.length).toBeGreaterThan(before);
    expect(chart().range).toEqual({ from: 101, to: 140 }); // el mismo trozo respecto a la última vela
    act(() => screen.getByRole("button", { name: /RSI/ }).click());
    expect(chart().range).toEqual({ from: 101, to: 140 });
    api.on("GET /velas", candles("MSFT", times));
    act(() => {
      const select = screen.getByLabelText<HTMLSelectElement>("Activo");
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(select, "MSFT");
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await advance(1000);
    expect(chart().range).toEqual({ from: 0, to: 99 });
  });

  it("si el navegador no deja guardar nada, los gráficos se ven igual", async () => {
    server(session(60, 20));
    const refuse = () => {
      throw new DOMException("The operation is insecure.", "SecurityError"); // Safari con las cookies bloqueadas
    };
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse);
    renderWithApp(<Graficos />);
    await drawn();
    expect(screen.getByLabelText<HTMLSelectElement>("Activo").value).toBe("AAPL");
  });

  it("con varias velas al día se ve la hora, y es la de aquí", async () => {
    const end = Date.UTC(2026, 6, 15) / 1000; // en verano, Canarias va una hora por delante de la universal
    server(session(60, 20, end));
    renderWithApp(<Graficos />);
    expect(await screen.findByText("15 jul 2026, 22:00")).toBeTruthy(); // cierre de Nueva York
    const { timeScale, localization } = (await drawn()).options;
    expect(timeScale!.timeVisible).toBe(true);
    const close = (end + 21 * 3600) as Time;
    const mark = timeScale!.tickMarkFormatter as TickMarkFormatter;
    expect(mark(close, TickMarkType.Time, "es-ES")).toBe("22:00");
    expect(mark(close, TickMarkType.DayOfMonth, "es-ES")).toBeNull();
    expect((localization!.timeFormatter as TimeFormatterFn<Time>)(close)).toBe("15 jul 2026, 22:00");
    const table = within(screen.getByText("Operaciones en AAPL").closest(".card") as HTMLElement);
    expect(table.getAllByText(/^\d+ jun 2026, \d\d:\d\d$/)).toHaveLength(2);
  });

  it("con velas de un día no se enseña una hora que no dice nada", async () => {
    server(session(390, 60));
    renderWithApp(<Graficos />);
    expect(await screen.findByText("23 dic 2026")).toBeTruthy();
    expect((await drawn()).options.timeScale!.timeVisible).toBe(false);
  });

  it("un análisis que llega después de cambiar de activo no se enseña en el otro", async () => {
    const api = server(session(60, 20));
    const slow = later<AnalisisGrafico>();
    const analysis = (await demoRequest("GET", "/analisis/grafico/AAPL?marco=1d", undefined)) as AnalisisGrafico;
    api.on("GET /analisis/grafico/AAPL", () => slow.promise);
    renderWithApp(<Graficos />);
    await screen.findByText("Operaciones en AAPL");
    await userEvent.click(screen.getByRole("button", { name: /Analizar este gráfico/ }));
    await userEvent.selectOptions(screen.getByLabelText("Activo"), "MSFT");
    slow.resolve(analysis);
    await screen.findByText("Operaciones en MSFT");
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Analizar este gráfico" }).disabled).toBe(false));
    expect(screen.queryByText(analysis.texto)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    // El del activo que se mira sí sale.
    api.on("GET /analisis/grafico/MSFT", { ...analysis, simbolo: "MSFT" });
    await userEvent.click(screen.getByRole("button", { name: "Analizar este gráfico" }));
    expect(await screen.findByText(analysis.texto)).toBeTruthy();
  });
});

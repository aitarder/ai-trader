import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { NotesPanel } from "../src/components/Nota";
import type { DecisionEntry, NoteEntry } from "../src/lib/types";
import type { Justificacion } from "../src/lib/typesPorQue";
import { Diario } from "../src/views/Diario";
import { Mercado } from "../src/views/Mercado";
import { PorQue } from "../src/views/PorQue";
import { FakeServer, Failure, advance, later, renderWithApp, saveSettings } from "./helpers";

// Listas que se actualizan solas mientras se están leyendo: Diario, Por qué, Mercado y las notas del equipo.

function decision(simbolo: string, at: string): DecisionEntry {
  const instrument = { symbol: simbolo, asset_class: "stock", currency: "USD" };
  return {
    tipo: "decision",
    at,
    simbolo,
    instrument,
    decided_at: at,
    verdict: {
      decision: "approve",
      approved_quantity: 3,
      reasons: ["ok"],
      estimated_costs: 1,
      checks: {},
      proposal: {
        instrument,
        direction: "long",
        probability: 0.61,
        proposed_fraction: 0.1,
        stop_distance: 0.02,
        stop_kind: "fixed",
        reason: `motivo de ${simbolo}`,
        contributing_signals: [],
      },
    },
  } as unknown as DecisionEntry;
}

const note = (mensaje: string, at: string): NoteEntry => ({ tipo: "note", at, simbolo: null, mensaje });

const DETAIL = {
  director: { probabilidad_final: 0.61, votacion: null, monte_carlo: null, limita: null },
  version_modelo: null,
  votos: [],
  riesgo: { veredicto: "approve", checks: [], motivos: [], cantidad_aprobada: 3, costes_estimados: 1 },
  ejecucion: {
    // Una orden que se hace en dos trozos a la vez.
    ejecuciones: [
      { at: "2026-12-23T15:05:00+00:00", cantidad: 2, precio: 10, costes: 1 },
      { at: "2026-12-23T15:05:00+00:00", cantidad: 1, precio: 10.01, costes: 1 },
    ],
    costes_totales: 2,
    operacion: null,
  },
};

describe("Diario", () => {
  const rows = [decision("AAPL", "2026-12-23T15:00:00+00:00"), decision("MSFT", "2026-12-23T14:00:00+00:00")];

  it("la decisión abierta sigue abierta cuando llega otra entrada", async () => {
    vi.useFakeTimers();
    saveSettings({});
    const api = new FakeServer().on("GET /diario", { total: 2, entradas: rows }).on("GET /diario/decision", DETAIL).install();
    renderWithApp(<Diario />);
    await advance(500);
    act(() => screen.getByRole("button", { name: /MSFT/ }).click());
    expect(screen.getByText("motivo de MSFT")).toBeTruthy();
    api.on("GET /diario", { total: 3, entradas: [note("nueva", "2026-12-23T15:10:00+00:00"), ...rows] });
    await advance(16_000);
    expect(screen.getByText("nueva")).toBeTruthy();
    expect(screen.getByText("motivo de MSFT")).toBeTruthy();
    expect(screen.queryByText("motivo de AAPL")).toBeNull();
  });

  it("los botones de dentro se pulsan con el teclado sin cerrar la decisión", async () => {
    saveSettings({});
    const api = new FakeServer()
      .on("GET /diario", { total: 2, entradas: rows })
      .on("GET /diario/decision", new Failure(500, "a medias"))
      .install();
    renderWithApp(<Diario />);
    await userEvent.click(await screen.findByRole("button", { name: /AAPL/ }));
    const retry = await screen.findByRole("button", { name: "Reintentar" });
    api.on("GET /diario/decision", DETAIL);
    retry.focus();
    await userEvent.keyboard("{Enter}");
    expect(await screen.findByText("Ejecución y costes")).toBeTruthy();
    expect(screen.getByText("motivo de AAPL")).toBeTruthy();
  });

  it("una orden hecha en dos trozos a la vez enseña los dos", async () => {
    const complaints = vi.spyOn(console, "error").mockImplementation(() => undefined);
    saveSettings({});
    new FakeServer().on("GET /diario", { total: 2, entradas: rows }).on("GET /diario/decision", DETAIL).install();
    renderWithApp(<Diario />);
    await userEvent.click(await screen.findByRole("button", { name: /AAPL/ }));
    const table = within((await screen.findByText("Ejecución y costes")).closest("section")!);
    expect(table.getAllByText(/^Compra/)).toHaveLength(2);
    expect(complaints.mock.calls.filter(([m]) => String(m).includes("same key"))).toEqual([]);
  });

  it("al llegar a lo máximo que manda el servidor, dice cómo ver el resto en vez de un botón que no hace nada", async () => {
    saveSettings({});
    const api = new FakeServer().on("GET /diario", { total: 2500, entradas: rows }).install();
    renderWithApp(<Diario />);
    for (let i = 0; i < 9; i++) await userEvent.click(await screen.findByRole("button", { name: "Cargar más" }));
    await waitFor(() => expect(api.calls.some((c) => c.path.includes("limite=1000"))).toBe(true));
    expect(screen.queryByRole("button", { name: "Cargar más" })).toBeNull();
    expect(screen.getByText(/las 1\.000 más recientes/)).toBeTruthy();
  });
});

describe("Por qué", () => {
  const event = (simbolo: string, at: string, tipo: Justificacion["tipo"] = "compra"): Justificacion => ({
    at, simbolo, tipo, accion: "compra", que: "", titular: `${simbolo} sube`, puntos: [], a_favor: [], en_contra: [],
    probabilidad: null, detalle_tecnico: `detalle de ${simbolo}`, resultado: null,
  });
  const answer = (eventos: Justificacion[]) => ({
    mantener: [], conteo: { compra: 1, venta: 0, no_entra: 1, mantener: 0 }, total: eventos.length, eventos,
  });

  it("el detalle abierto no salta a otra operación cuando llega una nueva", async () => {
    vi.useFakeTimers();
    saveSettings({});
    const old = [event("AAPL", "2026-12-23T15:00:00+00:00"), event("MSFT", "2026-12-23T14:00:00+00:00")];
    const api = new FakeServer().on("GET /justificaciones", answer(old)).install();
    renderWithApp(<PorQue />);
    await advance(500);
    act(() => screen.getAllByRole("button", { name: "Ver el detalle técnico" })[0]!.click());
    expect(screen.getByText("detalle de AAPL")).toBeTruthy();
    api.on("GET /justificaciones", answer([event("NVDA", "2026-12-23T15:10:00+00:00"), ...old]));
    await advance(21_000);
    expect(screen.getByText("NVDA sube")).toBeTruthy();
    expect(screen.getByText("detalle de AAPL")).toBeTruthy();
    expect(screen.queryByText("detalle de NVDA")).toBeNull();
  });

  it("«Todo» no llama compras y ventas a lo que al final no hizo", async () => {
    saveSettings({});
    new FakeServer().on("GET /justificaciones", answer([event("AAPL", "2026-12-23T15:00:00+00:00", "no_entra")])).install();
    renderWithApp(<PorQue />);
    expect(await screen.findByRole("heading", { name: "Lo que ha hecho y lo que no" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Compras y ventas" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^Compras/ }));
    expect(await screen.findByRole("heading", { name: "Compras" })).toBeTruthy();
  });
});

describe("Mercado", () => {
  it("dice en castellano lo que decidió el control de riesgo", async () => {
    saveSettings({});
    const row = (simbolo: string, veredicto: string) => ({
      simbolo, precio: 10, posicion: 0, decidido: null, direccion: "long", probabilidad: 0.6, veredicto,
      motivo: null, motivos_riesgo: [], votos: [],
    });
    const activos = [row("AAPL", "approve"), row("MSFT", "reduce"), row("NVDA", "block")];
    new FakeServer().on("GET /mercado", { actualizado: new Date().toISOString(), activos }).install();
    renderWithApp(<Mercado />);
    for (const text of ["Aprobada", "Reducida", "Bloqueada"]) expect(await screen.findByText(text)).toBeTruthy();
  });
});

describe("notas del equipo", () => {
  const panel = () => renderWithApp(<NotesPanel kind="activo" refId="AAPL" />);
  const box = () => screen.getByLabelText<HTMLTextAreaElement>("Nueva nota");
  const add = () => screen.getByRole("button", { name: "Añadir nota" });

  it("si no se puede guardar, lo escrito sigue ahí", async () => {
    saveSettings({});
    const api = new FakeServer().on("GET /equipo/notas", { notas: [] }).on("POST /equipo/notas", new Failure(500, "disco lleno")).install();
    panel();
    await userEvent.type(box(), "vigilar los resultados");
    await userEvent.click(add());
    expect(await screen.findByText(/disco lleno/)).toBeTruthy();
    expect(box().value).toBe("vigilar los resultados");
    api.on("POST /equipo/notas", {});
    await userEvent.click(add());
    await waitFor(() => expect(box().value).toBe(""));
  });

  it("dos clics seguidos no la guardan dos veces", async () => {
    saveSettings({});
    const slow = later<object>();
    const api = new FakeServer().on("GET /equipo/notas", { notas: [] }).on("POST /equipo/notas", () => slow.promise).install();
    panel();
    await userEvent.type(box(), "una");
    await userEvent.click(add());
    await userEvent.click(add());
    slow.resolve({});
    await waitFor(() => expect(box().value).toBe(""));
    expect(api.sent("POST /equipo/notas")).toHaveLength(1);
  });

  it("si no se pueden leer, lo dice y deja reintentar", async () => {
    saveSettings({});
    new FakeServer().on("GET /equipo/notas", new Failure(500, "disco lleno")).install();
    panel();
    expect(await screen.findByRole("button", { name: /Reintentar/ })).toBeTruthy();
    expect(screen.queryByText("Cargando…")).toBeNull();
  });
});

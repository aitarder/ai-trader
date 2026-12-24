import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Root } from "../src/Root";
import { demoRequest } from "../src/lib/demo";
import type { Status } from "../src/lib/types";
import type { Health } from "../src/lib/typesFuncional";
import { Failure, FakeServer, advance, fakeDesktop, fakeNotifications, later, saveSettings } from "./helpers";

// La app entera, como la abre main.tsx. El servidor contesta con los datos de la demostración salvo lo que cambie cada test.

const PIN = { activo: true, minutos_inactividad: 5, espera_segundos: 0, fallos: 0, longitud: { min: 4, max: 12 } };
const NO_PIN = { ...PIN, activo: false, minutos_inactividad: null };
const REMOTE = "http://100.64.0.1:8765";
const refused = () => {
  throw new TypeError("Failed to fetch");
};

let server: FakeServer;
let status: Status;
let health: Health;
beforeEach(async () => {
  status = await demoRequest<Status>("GET", "/estado", undefined);
  health = await demoRequest<Health>("GET", "/salud", undefined);
  vi.useFakeTimers();
  saveSettings({});
  server = new FakeServer().withDemoData().install();
  server
    .on("GET /estado", () => status)
    .on("GET /salud", () => health)
    .on("GET /seguridad/pin", NO_PIN)
    .on("GET /conexiones/estado", { completo: true, faltan: [] });
});

const tray = (event: string) => act(async () => void window.dispatchEvent(new CustomEvent(event)));
const openSection = (label: string) => fireEvent.click(within(screen.getByRole("navigation", { name: "Secciones" })).getByText(label));

describe("al abrir, con PIN", () => {
  it("no enseña la cuenta mientras no se sepa si hay PIN, aunque esa pregunta falle", async () => {
    server.on("GET /seguridad/pin", refused);
    render(<Root />);
    await advance(3_000);
    expect(document.querySelector(".tile-value")).toBeNull(); // ni la cuenta ni las posiciones
    server.on("GET /seguridad/pin", PIN);
    await advance(6_000);
    expect(screen.getByText("App bloqueada")).toBeTruthy();
  });

  it("si el motor arranca después que la app, pide el PIN antes de enseñar nada", async () => {
    server.down = true;
    server.on("GET /seguridad/pin", PIN);
    localStorage.setItem("ai-trader.chat.motor.v1", JSON.stringify([{ rol: "usuario", texto: "¿Cuánto he perdido?", at: "" }]));
    render(<Root />);
    await advance(1_000);
    expect(screen.getAllByText("Sin conexión").length).toBeGreaterThan(0);
    openSection("Preguntar al agente");
    await advance(1_000);
    expect(screen.queryByText("¿Cuánto he perdido?")).toBeNull();
    server.down = false;
    for (let i = 0; i < 120 && !screen.queryByText("App bloqueada"); i++) {
      expect(document.querySelector(".tile-value, .chat-log")).toBeNull();
      await advance(100);
    }
    expect(screen.getByText("App bloqueada")).toBeTruthy();
  });

  it("sin PIN, o con un servidor que no lo tiene, abre sin más", async () => {
    server.on("GET /seguridad/pin", new Failure(404, "Not Found"));
    render(<Root />);
    await advance(1_000);
    expect(document.querySelector(".tile-value")).toBeTruthy();
  });
});

it("cambiar la conexión en Ajustes no quita la pantalla: el resultado de la prueba se queda", async () => {
  render(<Root />);
  await advance(1_000);
  openSection("Ajustes");
  await advance(1_000);
  fireEvent.change(document.querySelector("#api-token")!, { target: { value: "otro-token" } });
  fireEvent.click(screen.getByRole("button", { name: "Guardar y probar" }));
  await advance(3_000);
  expect(screen.getByText("Conectado. El motor responde.")).toBeTruthy();
});

describe("avisos del sistema", () => {
  let sent: string[];
  beforeEach(() => {
    sent = fakeNotifications();
    saveSettings({ notifications: true });
  });
  const killed = (): Status => ({ ...status, motor: { ...status.motor!, kill_switch: { active: true, reason: "prueba" } } });
  const about = (what: RegExp) => sent.filter((s) => what.test(s));

  it("al abrir no avisa de lo que ya estaba así", async () => {
    server.down = true; // la app abre antes que su servidor
    status = killed();
    status.motor!.last_step.fills = 2;
    health = { ...health, ultima_bloqueada: { at: "2026-12-23T15:00:00+00:00", simbolo: "AAPL", motivos: ["tope"] } };
    saveSettings({ notifications: true, alerts: { blocked: { on: true } } as never });
    render(<Root />);
    await advance(20_000);
    server.down = false;
    await advance(60_000);
    expect(about(/sin conexión|Kill-switch|Operación ejecutada|bloqueó/)).toEqual([]);
  });

  it("avisa cuando se para, cuando entra una operación y cuando el riesgo bloquea otra", async () => {
    saveSettings({ notifications: true, alerts: { blocked: { on: true } } as never });
    render(<Root />);
    await advance(35_000);
    expect(about(/Kill-switch|Operación|bloqueó/)).toEqual([]);
    health = { ...health, ultima_bloqueada: { at: "2026-12-24T15:00:00+00:00", simbolo: "MSFT", motivos: ["tope"] } };
    const motor = killed().motor!;
    status = { ...status, motor: { ...motor, as_of: "2026-12-24T15:05:00+00:00", positions: [], last_step: { fills: 1, decisions: 0 } } };
    await advance(35_000);
    expect(about(/Kill-switch activado: prueba/)).toHaveLength(1);
    expect(about(/Operación ejecutada/)).toHaveLength(1);
    expect(about(/Riesgo bloqueó una decisión: MSFT/)).toHaveLength(1);
  });

  it("un tropiezo suelto no es «sin conexión»; medio minuto sin contestar, sí, y una sola vez", async () => {
    render(<Root />);
    await advance(10_000);
    server.down = true;
    await advance(6_000);
    server.down = false;
    await advance(60_000);
    expect(about(/sin conexión/)).toEqual([]);
    server.down = true;
    await advance(120_000);
    expect(about(/sin conexión/)).toHaveLength(1);
  });
});

describe("icono de la bandeja", () => {
  let rust: string[];
  beforeEach(() => {
    rust = fakeDesktop();
    vi.stubGlobal("confirm", () => false); // así contesta window.confirm en la app de Mac, sin enseñar nada
  });

  it("«Salir» desde un ordenador conectado al bot de otro no para ese bot", async () => {
    saveSettings({ apiUrl: REMOTE });
    render(<Root />);
    await advance(1_000);
    await tray("ai-trader-salir");
    expect(screen.getByText(/sigue funcionando en su ordenador/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Salir" }));
    await advance(1_000);
    expect(server.sent("POST /bot-local/motor/parar")).toEqual([]);
    expect(rust).toContain("salir");
  });

  it("«Salir» en el ordenador del bot lo para primero, y espera a que acabe", async () => {
    const stopped = later<unknown>();
    server.on("POST /bot-local/motor/parar", () => stopped.promise);
    render(<Root />);
    await advance(1_000);
    await tray("ai-trader-salir");
    fireEvent.click(screen.getByRole("button", { name: "Parar el bot y salir" }));
    await advance(25_000);
    expect(server.sent("POST /bot-local/motor/parar")).toHaveLength(1);
    expect(rust).not.toContain("salir");
    expect(screen.getByText(/Parando el bot/)).toBeTruthy();
    stopped.resolve({});
    await advance(100);
    expect(rust).toContain("salir");
  });

  it("si se cancela, no pasa nada", async () => {
    render(<Root />);
    await advance(1_000);
    await tray("ai-trader-salir");
    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    await advance(1_000);
    expect(server.sent("POST /bot-local/motor/parar")).toEqual([]);
    expect(rust).not.toContain("salir");
  });

  it("«Parar todo» funciona también con la app bloqueada con el PIN", async () => {
    server.on("GET /seguridad/pin", PIN);
    render(<Root />);
    await advance(1_000);
    expect(screen.getByText("App bloqueada")).toBeTruthy();
    await tray("ai-trader-parar-todo");
    fireEvent.click(screen.getByRole("button", { name: "Parar todo" }));
    await advance(100);
    expect(server.sent("POST /kill-switch")).toHaveLength(1);
  });

  it("«Estado del bot» lleva al Panel", async () => {
    render(<Root />);
    await advance(1_000);
    openSection("Riesgo");
    await tray("ai-trader-estado");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Panel");
  });
});

it("con el asistente abierto, el menú lleva a donde dice", async () => {
  server.on("GET /conexiones/estado", { completo: false, faltan: ["ibkr"] });
  render(<Root />);
  await advance(1_000);
  expect(screen.getByText("Te damos la bienvenida")).toBeTruthy();
  openSection("Riesgo");
  await advance(1_000);
  expect(screen.queryByText("Te damos la bienvenida")).toBeNull();
  expect(screen.getByText("Cuánto podría perder")).toBeTruthy();
});

it("si una pantalla falla al dibujarse, el resto de la app sigue (también «Parar todo»)", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  server.on("GET /mercado", { actualizado: null, activos: [{ simbolo: "AAPL" }] }); // le faltan datos
  render(<Root />);
  await advance(1_000);
  openSection("Mercado en vivo");
  await advance(1_000);
  expect(screen.getByText("Esta pantalla ha tenido un fallo")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Parar todo/ })).toBeTruthy();
  openSection("Riesgo");
  await advance(1_000);
  expect(screen.queryByText("Esta pantalla ha tenido un fallo")).toBeNull();
});

describe("estado de la conexión", () => {
  const threeDaysAgo = () => new Date(Date.now() - 3 * 86_400_000).toISOString();

  it("en fin de semana o festivo, días sin pasos es lo normal", async () => {
    status.motor!.as_of = threeDaysAgo();
    health.motor.estado = "esperando_mercado";
    render(<Root />);
    await advance(1_000);
    const foot = document.querySelector(".sidebar-foot")!;
    expect(foot.querySelector(".dot.ok")).toBeTruthy();
    expect(foot.textContent).toContain("Motor conectado");
  });

  it("con la bolsa abierta y sin pasos, dice que está parado", async () => {
    status.motor!.as_of = new Date(Date.now() - 3_600_000).toISOString();
    health.motor.estado = "parado";
    render(<Root />);
    await advance(1_000);
    const foot = document.querySelector(".sidebar-foot")!;
    expect(foot.querySelector(".dot.warn")).toBeTruthy();
    expect(foot.textContent).toContain("Motor parado");
  });
});

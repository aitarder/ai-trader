import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Resource } from "../src/lib/api";
import { demoRequest } from "../src/lib/demo";
import { count } from "../src/lib/format";
import { parseNumber, showNumber } from "../src/lib/numbers";
import type { Status } from "../src/lib/types";
import type { LearningSummary } from "../src/lib/typesAprendizaje";
import { Ajustes } from "../src/views/Ajustes";
import { Aprendizaje } from "../src/views/Aprendizaje";
import { Backtests } from "../src/views/Backtests";
import { ConfigBot } from "../src/views/ConfigBot";
import { MonteCarlo } from "../src/views/MonteCarlo";
import { FakeServer, Failure, renderWithApp, saveSettings, type Call } from "./helpers";

// Casillas de números: lo que se escribe es lo que se guarda.

describe("leer un número escrito a mano", () => {
  it.each([
    ["1,5", 1.5],
    ["1.5", 1.5],
    ["0,75 %", 0.75],
    ["1.500", 1.5],
    ["1.500,25", 1500.25],
    ["1,500.25", 1500.25],
    ["1.000.000", 1_000_000],
    ["12.", 12],
    [",5", 0.5],
    ["-3,2", -3.2],
    ["", null],
    ["-", null],
    ["abc", null],
    ["1e5", null],
    ["1..5", null],
    ["1.2.3", null],
  ])("«%s» → %s", (text, expected) => expect(parseNumber(text)).toBe(expected));

  it.each([
    ["10.000", 10_000],
    ["10,000", 10_000],
    ["10 000 $", 10_000],
    ["9.730,55", 9730.55],
    ["1000,5", 1000.5],
    ["0,500", 0.5],
    ["100000", 100_000],
  ])("dinero: «%s» → %s", (text, expected) => expect(parseNumber(text, true)).toBe(expected));

  it("lo que enseña una casilla se vuelve a leer igual", () => {
    for (const n of [0.005, 1.25, 1500, 12_345.67, 1_000_000]) {
      expect(parseNumber(showNumber(n))).toBe(n);
      expect(parseNumber(showNumber(n, true), true)).toBe(n);
    }
  });
});

const box = (label: string | RegExp) => screen.findByLabelText<HTMLInputElement>(label);
async function write(field: HTMLInputElement, text: string): Promise<void> {
  await userEvent.clear(field);
  await userEvent.type(field, text);
}

describe("contar", () => {
  it("una operación no son «1 operaciones»", () => {
    expect([0, 1, 2, 1234].map((n) => count(n, "operación", "operaciones"))).toEqual([
      "0 operaciones",
      "1 operación",
      "2 operaciones",
      "1.234 operaciones",
    ]);
  });

  it("Aprendizaje: falta una operación, reentreno cada día", async () => {
    saveSettings({});
    const demo = await demoRequest<LearningSummary>("GET", "/aprendizaje", undefined);
    const next = { ...demo.proximo_reentreno, cada_dias: 1, cada_operaciones: 10, faltan_operaciones: 1 };
    new FakeServer().withDemoData().on("GET /aprendizaje", { ...demo, proximo_reentreno: next }).install();
    renderWithApp(<Aprendizaje />);
    expect(await screen.findByText("Falta 1 operación cerrada")).toBeTruthy();
    expect(screen.getByText(/^El modelo se reentrena cada día o cada 10 operaciones nuevas/)).toBeTruthy();
  });
});

describe("Configuración del bot", () => {
  const field = (id: string, tipo: string, etiqueta: string, valor: number | boolean, riesgo = false) => ({
    id, tipo, etiqueta, ayuda: "", valor, defecto: valor, minimo: null, maximo: null, riesgo,
  });
  const data = {
    secciones: [
      {
        id: "s",
        titulo: "Sección",
        ayuda: "",
        campos: [
          field("max", "int", "Máximo de activos", 45),
          field("vol", "float", "Factor de volumen", 3),
          field("riesgo", "pct", "Riesgo por operación", 0.005, true),
          field("escaner", "bool", "Escáner", false),
        ],
      },
    ],
    estrategias: [],
    avisos: { recibir: {}, categorias: [{ id: "salud", texto: "Salud del bot" }], tema_puesto: false },
    claves: {},
    dinero_real_configurado: false,
    pendiente_reinicio: true,
    puede_reiniciar: true,
  };
  const server = () => new FakeServer().on("GET /config-bot", data).install();
  const save = () => userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));

  it("se puede escribir un decimal, con coma o con punto, y vaciar la casilla para escribir otro número", async () => {
    saveSettings({});
    const api = server().on("PUT /config-bot", { avisos: [], mensaje: "Guardado.", guardados: [] });
    renderWithApp(<ConfigBot />);
    await write(await box(/Factor de volumen/), "1,5");
    expect((await box(/Factor de volumen/)).value).toBe("1,5");
    await write(await box(/Riesgo por operación/), "0.75");
    await write(await box(/Máximo de activos/), "60");
    await save();
    await screen.findByText("Guardado.");
    expect(api.sent("PUT /config-bot")[0]!.body).toMatchObject({ cambios: { vol: 1.5, riesgo: 0.0075, max: 60 } });
  });

  it("dejarla vacía o volver a lo que había no cuenta como cambio", async () => {
    saveSettings({});
    server();
    renderWithApp(<ConfigBot />);
    const field = await box(/Máximo de activos/);
    await write(field, "46");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Guardar cambios" }).disabled).toBe(false);
    await userEvent.clear(field);
    expect(field.value).toBe("");
    await userEvent.tab();
    expect(field.value).toBe("45");
    await userEvent.click(screen.getByRole("switch", { name: "Escáner" }));
    await userEvent.click(screen.getByRole("switch", { name: "Escáner" }));
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Guardar cambios" }).disabled).toBe(true);
  });

  it("un fallo se ve sin subir al principio de la página, y cierra la confirmación que lo tapaba", async () => {
    saveSettings({});
    server().on("PUT /config-bot", (call: Call) =>
      (call.body as { confirmar_riesgo: boolean }).confirmar_riesgo
        ? new Failure(422, "«Riesgo por operación»: entre 0,1 % y 5 %.")
        : new Failure(409, "Confirma los cambios de riesgo."),
    );
    renderWithApp(<ConfigBot />);
    await write(await box(/Riesgo por operación/), "50");
    await save();
    const dialog = within(await screen.findByRole("dialog"));
    dialog.getByText("Riesgo por operación: 0,5 % → 50 %");
    await userEvent.click(dialog.getByRole("button", { name: "Sí, aplicar" }));
    await waitFor(() => expect(screen.getAllByText(/entre 0,1 % y 5 %/)).toHaveLength(2)); // arriba y en el aviso
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("«Reiniciar ahora» dice lo que ha pasado de verdad", async () => {
    saveSettings({});
    const api = server().on("POST /config-bot/reiniciar", { reiniciado: false, mensaje: "No se pudo reiniciar el motor." });
    renderWithApp(<ConfigBot />);
    await userEvent.click(await screen.findByRole("button", { name: "Reiniciar ahora" }));
    await screen.findByText("No se pudo reiniciar el motor.");
    api.on("POST /config-bot/reiniciar", { reiniciado: true, mensaje: "Motor reiniciado." });
    api.on("GET /config-bot", { ...data, pendiente_reinicio: false });
    await userEvent.click(screen.getByRole("button", { name: "Reiniciar ahora" }));
    await screen.findByText("Motor reiniciado.");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Reiniciar ahora" })).toBeNull());
  });
});

describe("Ajustes", () => {
  const status = { data: { motor: { allocated_capital: 10_000 } }, error: null, loading: false, refresh: () => undefined };

  function open(): FakeServer {
    saveSettings({});
    const api = new FakeServer().on("PUT /capital", { enviado: true }).install();
    renderWithApp(<Ajustes status={status as unknown as Resource<Status>} />);
    return api;
  }

  it("capital: «12.500» son doce mil quinientos, y borrar la casilla la deja vacía", async () => {
    const api = open();
    const capital = await box("USD");
    expect(capital.value).toBe("10.000");
    await userEvent.clear(capital);
    expect(capital.value).toBe("");
    await userEvent.type(capital, "12.500");
    screen.getByText(/Pasará a: 12\.500/);
    await userEvent.click(screen.getByRole("button", { name: "Aplicar" }));
    await waitFor(() => expect(api.sent("PUT /capital").map((c) => c.body)).toEqual([{ valor: 12_500 }]));
  });

  it("capital: con algo que no vale no se manda ni el número que se escribió antes", async () => {
    const api = open();
    const capital = await box("USD");
    await write(capital, "5.000");
    await write(capital, "0{Enter}");
    await write(capital, "mil{Enter}");
    expect(api.sent("PUT /capital")).toEqual([]);
  });

  it("alertas: un número de dos cifras se escribe cifra a cifra; fuera de los límites, se ajusta al salir", async () => {
    open();
    const field = await box("Minutos sin pasos");
    const stored = () => (JSON.parse(localStorage.getItem("ai-trader.ajustes.v1")!) as { alerts: { silent: { minutes: number } } }).alerts.silent.minutes;
    await write(field, "45");
    expect(field.value).toBe("45");
    expect(stored()).toBe(45);
    await write(field, "2");
    await userEvent.tab();
    expect(field.value).toBe("5");
    expect(stored()).toBe(5);
    await userEvent.type(field, "{ArrowUp}");
    expect(stored()).toBe(10);
  });
});

describe("otras casillas", () => {
  it("backtest: el capital «25.000» son veinticinco mil; vacío, el de la configuración", async () => {
    saveSettings({});
    const api = new FakeServer().withDemoData().install();
    renderWithApp(<Backtests />);
    const launch = () => userEvent.click(screen.getByRole("button", { name: /Lanzar backtest/ }));
    await write(await box("Capital (USD)"), "25.000");
    await launch();
    await waitFor(() => expect(api.sent("POST /backtests")).toHaveLength(1));
    expect(api.sent("POST /backtests")[0]!.body).toMatchObject({ capital: 25_000 });
  });

  it("Monte Carlo: el stop admite coma", async () => {
    saveSettings({});
    const api = new FakeServer().withDemoData().install();
    renderWithApp(<MonteCarlo />);
    await write(await box(/Stop \(% del precio\)/), "2,5");
    await waitFor(() => expect(api.calls.some((c) => c.path.includes("stop=0.025&"))).toBe(true));
  });
});

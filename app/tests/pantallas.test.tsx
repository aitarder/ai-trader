import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiRequest, type Resource } from "../src/lib/api";
import { demoRequest } from "../src/lib/demo";
import type { BacktestJob, Position, Stats, Status } from "../src/lib/types";
import type { Comparison, EngineState, WeeklyReport } from "../src/lib/typesFuncional";
import type { Competicion as CompeticionData } from "../src/lib/typesCompeticion";
import type { Marcador, Escaner as EscanerData, Riesgo as RiesgoData } from "../src/lib/typesPantallas";
import { PasosBot } from "../src/components/PasosBot";
import { Backtests } from "../src/views/Backtests";
import { BotLocal } from "../src/views/BotLocal";
import { Comparar } from "../src/views/Comparar";
import { Competicion } from "../src/views/Competicion";
import { Equipo } from "../src/views/Equipo";
import { Escaner } from "../src/views/Escaner";
import { Estadisticas } from "../src/views/Estadisticas";
import { InformeSemanal } from "../src/views/InformeSemanal";
import { Panel } from "../src/views/Panel";
import { PaperReal } from "../src/views/PaperReal";
import { Posiciones } from "../src/views/Posiciones";
import { Riesgo } from "../src/views/Riesgo";
import { Salud } from "../src/views/Salud";
import { Seguridad } from "../src/views/Seguridad";
import { Failure, FakeServer, advance, engine, later, renderWithApp, saveSettings } from "./helpers";

// El resto de pantallas: que no digan lo que no es (cargando, sin conexión y vacío son tres cosas distintas).

let api: FakeServer;
let status: Status;
beforeEach(async () => {
  saveSettings({});
  api = new FakeServer().withDemoData().install();
  status = await demoRequest<Status>("GET", "/estado", undefined);
});
const loaded = <T,>(data: T): Resource<T> => ({ data, error: null, loading: false, refresh: () => undefined });
const card = (title: string) => within(screen.getByText(title).closest(".card") as HTMLElement);
const panel = (state: EngineState | null = "vivo") => renderWithApp(<Panel status={loaded(status)} engine={state} goTo={() => undefined} />);

describe("Panel", () => {
  it("con la app abierta varios días, el periodo cuenta desde hoy", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-24T12:00:00Z") });
    panel();
    await advance(1_000);
    await act(async () => screen.getByRole("button", { name: "1S" }).click());
    expect(api.sent("GET /curva").at(-1)!.path).toContain("desde=2026-12-17");
    vi.setSystemTime(new Date("2026-12-28T12:00:00Z"));
    await advance(61_000);
    expect(api.sent("GET /curva").at(-1)!.path).toContain("desde=2026-12-21");
  });

  it("mientras carga no dice que no hay datos, y si falla lo dice", async () => {
    const curve = later<unknown>();
    api.on("GET /curva", () => curve.promise).on("GET /diario", new Failure(500, "Diario ocupado."));
    panel();
    expect(await card("Actividad reciente").findByText("Diario ocupado.")).toBeTruthy();
    expect(screen.queryByText("Sin actividad todavía")).toBeNull();
    expect(card("Evolución de la cuenta").getByText("Cargando…")).toBeTruthy();
    curve.resolve({ total: 0, puntos: [] });
    expect(await screen.findByText("Sin datos en este periodo")).toBeTruthy();
  });

  it("en la tabla se distinguen los pasos de un mismo día", async () => {
    const point = (at: string) => ({ at, equity: 10_000, cash: 1_000, capital_asignado: 10_000, drawdown: 0 });
    api.on("GET /curva", { total: 2, puntos: [point("2026-12-24T14:35:00Z"), point("2026-12-24T14:40:00Z")] });
    panel();
    await userEvent.click(screen.getByTitle("Ver tabla"));
    expect(await screen.findByText("24 dic 2026, 14:35")).toBeTruthy();
    expect(screen.getByText("24 dic 2026, 14:40")).toBeTruthy();
  });

  it("con el motor parado o la bolsa cerrada, la cuenta no está «En directo»", () => {
    const labels: [EngineState | null, string][] = [["vivo", "En directo"], [null, "En directo"], ["esperando_mercado", "Bolsa cerrada"], ["parado", "Motor parado"]];
    for (const [state, label] of labels) {
      const { unmount } = panel(state);
      expect(document.querySelector(".live-tag")!.textContent).toMatch(new RegExp(`^${label}`));
      unmount();
    }
  });

  it("sin conexión, dice dónde busca el bot y qué hacer sin abrir una terminal", async () => {
    saveSettings({ apiUrl: "http://100.64.0.1:8765" });
    const offline = { data: null, error: new ApiError("sin_conexion", "No se puede conectar con el motor."), loading: false, refresh: () => undefined };
    renderWithApp(<Panel status={offline} engine={null} goTo={() => undefined} />);
    expect(screen.getByText("http://100.64.0.1:8765")).toBeTruthy();
    expect(document.body.textContent).not.toContain("python");
  });
});

describe("Marcador hacia el dinero real", () => {
  it("dice cuántas operaciones lleva, cómo va y qué falta", async () => {
    panel();
    const box = within((await screen.findByText("De momento va igual que la historia")).closest(".card") as HTMLElement);
    expect(box.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("34");
    expect(box.getByText("de 60 operaciones cerradas")).toBeTruthy();
    expect(box.getByText("Por cada 100 $ arriesgados").closest("tr")!.textContent).toMatch(/\+14 \$.*\+11 \$.*Igual/);
    expect(box.getByText(/A este ritmo, faltan unos 4 meses/)).toBeTruthy();
  });

  it("sin operaciones no inventa resultados, y pasado el objetivo la barra no se sale", async () => {
    const data: Marcador = await demoRequest("GET", "/marcador", undefined);
    const none = { demo: null, esperado: 0.4, resultado: "pronto" as const };
    api.on("GET /marcador", { ...data, operaciones: 0, anteriores: 0, dias_restantes: null, medidas: { r_medio: none, acierto: none, neto_pct: none } });
    const { unmount } = panel();
    expect((await screen.findByText("Operaciones que ganan")).closest("tr")!.textContent).toMatch(/—.*40.*Pronto/);
    expect(screen.queryByText(/En total:/)).toBeNull();
    unmount();
    api.on("GET /marcador", { ...data, operaciones: 75 });
    panel();
    expect((await screen.findByRole("progressbar", { name: "Operaciones cerradas" })).getAttribute("aria-valuenow")).toBe("60");
  });
});

it("Posiciones: un precio al otro lado del stop no es margen, es que ya lo ha tocado", () => {
  const base = status.motor!.positions[0]!;
  const at = (symbol: string, quantity: number, last_price: number, stop: number): Position => ({ ...base, symbol, quantity, avg_price: 100, last_price, stop });
  const motor = { ...status.motor!, positions: [at("AAA", 10, 95, 98), at("BBB", -10, 105, 102), at("CCC", 10, 100, 98), at("DDD", -10, 100, 102)] };
  renderWithApp(<Posiciones status={loaded({ ...status, motor })} />);
  const last = (symbol: string) => screen.getByText(symbol).closest("tr")!.lastElementChild!.textContent;
  expect(["AAA", "BBB", "CCC", "DDD"].map(last)).toEqual(["Ya lo ha tocado", "Ya lo ha tocado", "2,0 %", "2,0 %"].map((t) => t.replace(" %", "\u00a0%")));
});

it("Escáner: tu NVDA no se queda fuera «por falta de líneas», y el tipo de activo va en español", async () => {
  const data: EscanerData = await demoRequest("GET", "/escaner", undefined);
  const left = "NVDA (escáner): ajeno al sistema (IBKR_IGNORAR)";
  api.on("GET /escaner", { ...data, activos: [{ simbolo: "AMD", clase: "stock", motivo: "posición abierta" }], fuera: [left] });
  renderWithApp(<Escaner />);
  expect(await screen.findByText(left)).toBeTruthy();
  expect(screen.queryByText(/falta de líneas/)).toBeNull();
  expect(screen.getByText("AMD").closest("tr")!.textContent).toContain("Acción");
});

it("Riesgo: la barra de cada límite dice cuánto se ha usado", async () => {
  const data: RiesgoData = await demoRequest("GET", "/riesgo", undefined);
  const limit = (nombre: string, usado: number | null) => ({ nombre, usado, limite: 0.2, explicacion: "" });
  api.on("GET /riesgo", { ...data, limites: [limit("Nada", 0), limit("Casi todo", 0.19), limit("No se sabe", null)] });
  renderWithApp(<Riesgo />);
  await screen.findByText("Casi todo");
  expect(screen.getAllByRole("meter").map((m) => m.getAttribute("aria-valuenow"))).toEqual(["0", "95"]);
});

it("Estadísticas: el resultado neto va con los costes de las operaciones cerradas, no con los de las abiertas", async () => {
  const data: Stats = await demoRequest("GET", "/estadisticas", undefined);
  api.on("GET /estadisticas", { ...data, resumen: { ...data.resumen, resultado_neto: -42.75, costes: 2, costes_totales: 8.97 } });
  renderWithApp(<Estadisticas />);
  expect((await screen.findByText(/^Tras .* de costes$/)).textContent).toMatch(/^Tras 2,00/);
});

it("Informe semanal: que el modelo no se ha reentrenado se dice una vez", async () => {
  const data: WeeklyReport = await demoRequest("GET", "/informe-semanal", undefined);
  const none = "El modelo no se reentrenó esta semana.";
  api.on("GET /informe-semanal", { ...data, texto: `Semana sin operaciones.\n${none}`, aprendizaje: { versiones: [], texto: none } });
  renderWithApp(<InformeSemanal />);
  expect(await screen.findAllByText(/no se reentrenó/)).toHaveLength(1);
});

describe("Salud", () => {
  it("el ordenador que no es el bot no enseña un «motor parado» que no es una avería", async () => {
    api.on("GET /bot-local/estado", engine("parado", false));
    renderWithApp(<Salud status={status} />);
    await screen.findByText("Kill-switch");
    await waitFor(() => expect(api.sent("GET /bot-local/estado")).toHaveLength(1));
    expect(screen.queryByText(/ordenador/i)).toBeNull();
  });

  it("dice el estado en palabras y no se atribuye el bot de otro ordenador", async () => {
    api.on("GET /bot-local/estado", engine("necesita_persona", true));
    renderWithApp(<Salud status={status} />);
    expect(await screen.findByText("Motor: necesita que lo mires")).toBeTruthy();
    expect(screen.getByText("Ordenador del bot")).toBeTruthy();
    expect(screen.queryByText("Este ordenador es el bot")).toBeNull();
  });
});

const TAILSCALE = {
  instalado: true, sesion: true, estado: "Running", mi_ip: "100.64.0.1", nombre: "bot", direccion: "http://100.64.0.1:8765",
  url_descarga: "", pasos: [], ayuda: null, panel_equipo: true, escuchando_equipo: false,
};
const GATEWAY = {
  instalado: false, version: null, ibc_listo: false, configurado: false, usuario_guardado: false, password_guardada: false, puerto: 4002,
  puerto_abierto: false, estado: "parado", url_descarga: "", pasos: [], aviso_2fa: "",
};

describe("Este ordenador es el bot", () => {
  it("si el móvil no puede entrar, dice por qué", async () => {
    api
      .on("GET /bot-local/estado", engine("en_marcha", true, { equipo: { problema: "Tailscale no tiene dirección todavía." } }))
      .on("GET /bot-local/tailscale", TAILSCALE);
    renderWithApp(<BotLocal />);
    expect(await screen.findByText(/Tailscale no tiene dirección todavía\./)).toBeTruthy();
    expect(screen.getByText("en marcha")).toBeTruthy();
  });

  it("no repite «parado», y si hay un motivo lo dice", async () => {
    const stopped = (detalle: string) => ({ ...engine("parado", true).motor, detalle });
    api.on("GET /bot-local/estado", engine("parado", true, { motor: stopped("Parado.") }));
    const { unmount } = renderWithApp(<BotLocal />);
    expect((await screen.findByText("parado", { selector: "strong" })).parentElement!.textContent).toBe("Estado: parado");
    unmount();
    api.on("GET /bot-local/estado", engine("parado", true, { motor: stopped("Falta la cuenta de IBKR.") }));
    renderWithApp(<BotLocal />);
    expect((await screen.findByText("parado", { selector: "strong" })).parentElement!.textContent).toBe("Estado: parado Falta la cuenta de IBKR.");
  });

  it("no deja cambiar el modo bot hasta saber cómo está: lo apagado se encendía y al revés", async () => {
    const state = later<unknown>();
    api.on("GET /bot-local/estado", () => state.promise).on("PUT /bot-local/config", {});
    renderWithApp(<BotLocal />);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: /modo bot/ }).disabled).toBe(true);
    state.resolve(engine("en_marcha", true));
    await userEvent.click(await screen.findByRole("button", { name: "Desactivar el modo bot" }));
    expect(api.sent("PUT /bot-local/config")[0]!.body).toEqual({ activo: false });
  });

  it("conectada a otro ordenador no dice que el bot es este, y si no contesta lo dice", async () => {
    saveSettings({ apiUrl: "http://100.64.0.1:8765" });
    api.on("GET /bot-local/estado", new Failure(500, "Ahora no."));
    renderWithApp(<BotLocal />);
    expect(await screen.findByText("Ahora no.")).toBeTruthy();
    expect(screen.getByText("El ordenador del bot")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Arrancar" })).toBeNull();
  });

  it("al acabar de instalar el Gateway lo prepara, aunque la contraseña se guardara mientras tanto", async () => {
    vi.useFakeTimers();
    let gateway = GATEWAY;
    let phase = "descargando";
    const install = () => ({ fase: phase, progreso: 50, mensaje: "", ventana: "", error: null, comando_manual: null, instalado: phase === "listo" });
    api
      .on("GET /bot-local/estado", engine("en_marcha", true))
      .on("GET /bot-local/gateway", () => gateway)
      .on("POST /bot-local/gateway/instalar", install)
      .on("GET /bot-local/gateway/instalar/estado", install)
      .on("POST /bot-local/gateway/preparar", {});
    renderWithApp(<BotLocal />);
    await advance(1_000);
    await act(async () => screen.getAllByRole("button", { name: "Instalar IB Gateway" }).at(-1)!.click());
    await advance(1_000);
    gateway = { ...GATEWAY, usuario_guardado: true, password_guardada: true };
    await advance(6_000);
    phase = "listo";
    await advance(2_000);
    expect(api.sent("POST /bot-local/gateway/preparar")).toHaveLength(1);
  });

  it("si al arrancar el bot falla el Gateway, arranca el motor y dice qué ha pasado", async () => {
    api
      .on("GET /bot-local/estado", engine("parado", false))
      .on("GET /bot-local/gateway", GATEWAY)
      .on("PUT /bot-local/config", {})
      .on("POST /bot-local/gateway/arrancar", new Failure(422, "Falta preparar IBC."))
      .on("POST /bot-local/motor/arrancar", {});
    renderWithApp(<PasosBot />);
    await userEvent.click(await screen.findByRole("button", { name: /Arrancar el bot y comprobar/ }));
    await userEvent.click(screen.getByRole("button", { name: "Arrancar el bot" }));
    expect(await screen.findByText("Falta preparar IBC.")).toBeTruthy();
    expect(api.sent("POST /bot-local/motor/arrancar")).toHaveLength(1);
  });
});

describe("Seguridad", () => {
  const pin = { activo: true, minutos_inactividad: 30, espera_segundos: 0, fallos: 0, longitud: { min: 4, max: 12 } };
  beforeEach(() => void api.on("GET /seguridad/pin", pin).on("PUT /seguridad/pin", pin).on("PUT /seguridad/pin/inactividad", pin));

  it("cambiar el PIN no toca los minutos de bloqueo que había", async () => {
    renderWithApp(<Seguridad />);
    await userEvent.type(await screen.findByLabelText("PIN actual"), "1234");
    await userEvent.type(screen.getByLabelText("PIN nuevo"), "5678");
    await userEvent.click(screen.getByRole("button", { name: "Cambiar PIN" }));
    await waitFor(() => expect(api.sent("PUT /seguridad/pin")[0]!.body).toEqual({ actual: "1234", nuevo: "5678", minutos_inactividad: 30 }));
  });

  it("los minutos se pueden cambiar sin elegir otro PIN", async () => {
    renderWithApp(<Seguridad />);
    await userEvent.type(await screen.findByLabelText("PIN actual"), "1234");
    const minutes = screen.getByLabelText("Bloquear tras (minutos)");
    await userEvent.clear(minutes);
    await userEvent.type(minutes, "15");
    await userEvent.click(screen.getByRole("button", { name: "Guardar minutos" }));
    await waitFor(() => expect(api.sent("PUT /seguridad/pin/inactividad")[0]!.body).toEqual({ actual: "1234", minutos_inactividad: 15 }));
  });

  it("un fallo del servidor no hace desaparecer el candado sin decir nada", async () => {
    api.on("GET /seguridad/pin", new Failure(500, "Archivo ocupado."));
    renderWithApp(<Seguridad />);
    expect(await screen.findByText("Archivo ocupado.")).toBeTruthy();
  });
});

describe("Equipo", () => {
  it("un fallo pasajero no dice que haya que actualizar el servidor", async () => {
    api.on("GET /equipo/yo", new Failure(500, "Disco lleno."));
    renderWithApp(<Equipo />);
    expect(await screen.findByText("Disco lleno.")).toBeTruthy();
    expect(screen.queryByText(/no tiene el modo equipo/)).toBeNull();
    api.on("GET /equipo/yo", new Failure(404, "Not Found"));
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText(/no tiene el modo equipo/)).toBeTruthy();
  });

  it("la actividad se lee en palabras, no en claves del programa", async () => {
    const row = (accion: string, detalle: object = {}) => ({ id: accion, at: "2026-12-24T10:00:00Z", usuario: "carlos", accion, detalle });
    api.on("GET /equipo/actividad", { total: 3, actividad: [row("motor_parar"), row("gateway_reiniciar"), row("config_estrategia", { estrategia: "trend_v1", activa: false })] });
    renderWithApp(<Equipo />);
    expect(await screen.findByText("paró el motor")).toBeTruthy();
    expect(screen.getByText("reinició IB Gateway")).toBeTruthy();
    expect(screen.getByText("trend_v1: apagada")).toBeTruthy();
  });
});

const job = (estado: BacktestJob["estado"], informe = ""): BacktestJob => ({ id: "abc", estado, empezado: "2026-12-24T10:00:00Z", argumentos: [], carpeta: "runs/abc", informe, error: "" });

describe("Competición", () => {
  it("enseña quién va primero, avisa de que es pronto y pone al lado las referencias", async () => {
    renderWithApp(<Competicion />);
    const rows = within((await screen.findByText("Quién va ganando")).closest(".card") as HTMLElement).getAllByRole("row");
    expect(rows).toHaveLength(5);
    expect(rows[1]!.textContent).toContain("1. El bot de hoy");
    expect(screen.getByText("Aún es pronto")).toBeTruthy();
    expect(screen.getByText(/va primero «El bot de hoy»/)).toBeTruthy();
    expect(screen.getByText("Comprar el S&P 500 y esperar")).toBeTruthy();
  });

  it("antes de la primera sesión y apagada no son lo mismo", async () => {
    const data = await demoRequest<CompeticionData>("GET", "/competicion", undefined);
    api.on("GET /competicion", { ...data, clasificacion: null });
    const { unmount } = renderWithApp(<Competicion />);
    expect(await screen.findByText("Empieza en la próxima sesión de bolsa")).toBeTruthy();
    expect(screen.getByText("El bot de antes")).toBeTruthy();
    unmount();
    api.on("GET /competicion", { ...data, clasificacion: null, encendida: false, problema: "La última simulación no terminó." });
    renderWithApp(<Competicion />);
    expect(await screen.findByText("Apagada en este ordenador")).toBeTruthy();
    expect(screen.getByText("La última simulación no terminó.")).toBeTruthy();
  });
});

describe("Backtests", () => {
  it("«Probar» sigue preguntando aunque una respuesta falle", async () => {
    vi.useFakeTimers();
    api.on("POST /backtests", job("en_marcha")).on("GET /backtests/abc", new Failure(500, "Ocupado."));
    renderWithApp(<PaperReal />);
    await act(async () => screen.getByRole("button", { name: "Probar" }).click());
    await advance(3_000);
    expect(screen.getByText("Ocupado.")).toBeTruthy();
    api.on("GET /backtests/abc", job("terminado", "Habría ganado un 1 %."));
    await advance(3_000);
    expect(screen.getByText("Habría ganado un 1 %.")).toBeTruthy();
    expect(screen.queryByText("Ocupado.")).toBeNull();
  });

  it("«Probar» no se queda en marcha si el servidor se reinicia y ya no lo recuerda", async () => {
    vi.useFakeTimers();
    api.on("POST /backtests", job("en_marcha")).on("GET /backtests/abc", new Failure(404, "No existe ese backtest."));
    renderWithApp(<PaperReal />);
    await act(async () => screen.getByRole("button", { name: "Probar" }).click());
    await advance(3_000);
    expect(screen.getByText("No existe ese backtest.")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Probar" }).disabled).toBe(false);
  });

  it("un informe o un backtest guardado que no se puede leer lo dice, en vez de «Cargando…» para siempre", async () => {
    api
      .on("GET /informes", { informes: [{ nombre: "roto.md", fecha: "2026-12-24T10:00:00Z" }] })
      .on("GET /informes/roto.md", new Failure(500, "Informe dañado."))
      .on("GET /curva", new Failure(500, "Curva dañada."));
    renderWithApp(<Backtests />);
    expect(await screen.findByText("Informe dañado.")).toBeTruthy();
    expect(await screen.findByText("Curva dañada.")).toBeTruthy();
  });

  it("mientras carga no dice que no haya nada", async () => {
    const never = () => new Promise(() => undefined);
    api.on("GET /backtests", never).on("GET /backtests/guardados", never).on("GET /informes", never);
    renderWithApp(<Backtests />);
    await waitFor(() => expect(api.sent("GET /informes")).toHaveLength(1));
    for (const empty of ["Aún no has lanzado ninguno", "No hay backtests guardados", "Hacen falta al menos dos backtests guardados", "Aún no hay informes"]) {
      expect(screen.queryByText(empty)).toBeNull();
    }
  });
});

describe("Comparar", () => {
  const saved = ["uno", "dos", "tres"].map((nombre) => ({ nombre, fecha: "2026-12-24T10:00:00Z" }));
  const run = (nombre: string, operaciones: number, profit_factor: number | "inf") => ({ nombre, curva: [], metricas: { operaciones, profit_factor } });

  it("quitar uno de los dos lo quita, y se puede poner otro en su sitio", async () => {
    api.on("GET /backtests/guardados", { backtests: saved });
    renderWithApp(<Comparar />);
    const on = () => ["uno", "dos", "tres"].filter((n) => screen.getByRole("button", { name: n }).getAttribute("aria-pressed") === "true");
    await userEvent.click(await screen.findByRole("button", { name: "uno" }));
    expect(on()).toEqual(["dos"]);
    expect(screen.getByText("Elige al menos dos para compararlos")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "tres" }));
    expect(on()).toEqual(["dos", "tres"]);
  });

  it("sin pérdidas (∞) es el mejor profit factor, y tener más operaciones no es ganar", async () => {
    api.on("GET /backtests/guardados", { backtests: saved }).on("GET /backtests/comparar", { backtests: [run("uno", 5, "inf"), run("dos", 90, 1.5)] } as unknown as Comparison);
    renderWithApp(<Comparar />);
    expect((await screen.findByText("∞")).title).toBe("El mejor de los comparados");
    expect(screen.getByText("90").title).toBe("");
  });
});

it("en la demostración, lo que necesita el bot de verdad lo dice en palabras", async () => {
  const demo = { ...JSON.parse(localStorage.getItem("ai-trader.ajustes.v1")!), demo: true };
  await expect(apiRequest(demo, "/config-bot")).rejects.toThrow(/^Esto no está en la demostración/);
  localStorage.setItem("ai-trader.ajustes.v1", JSON.stringify(demo));
  renderWithApp(<BotLocal />);
  expect(await screen.findByText(/^Esto no está en la demostración/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Reintentar" }));
});

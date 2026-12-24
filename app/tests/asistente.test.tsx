import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Ajustes } from "../src/views/Ajustes";
import { Asistente } from "../src/views/Asistente";
import type { Status } from "../src/lib/types";
import type { Resource } from "../src/lib/api";
import { version } from "../package.json";
import { FakeServer, Failure, engine, renderWithApp, saveSettings, type Call } from "./helpers";

// El asistente de conexión y las tarjetas de conexión de Ajustes: guardar lo que se toca y solo eso.

const AQUI = "http://127.0.0.1:8765";
const EQUIPO = "http://100.64.0.1:8765";
const GUARDADO = {
  ibkr_host: "127.0.0.1",
  ibkr_puerto: 4002,
  ibkr_cuenta: "DU123",
  ia: "ollama",
  ollama_url: "http://localhost:11434",
  bot_donde: "local",
};

function server(): FakeServer {
  let saved: Record<string, unknown> = { ...GUARDADO };
  return new FakeServer()
    .on("GET /conexiones", () => saved)
    .on("PUT /conexiones", (call: Call) => (saved = { ...saved, ...(call.body as object) }))
    .on("GET /estado", { motor: null })
    .install();
}

const next = (name = "Siguiente") => userEvent.click(screen.getByRole("button", { name }));
const value = (field: HTMLElement) => (field as HTMLInputElement).value;
const saved = () => JSON.parse(localStorage.getItem("ai-trader.ajustes.v1") ?? "{}") as Record<string, unknown>;

async function openWizard(): Promise<void> {
  renderWithApp(<Asistente onClose={() => undefined} />);
  await next("Empezar");
}

describe("volver a abrir el asistente", () => {
  it("enseña lo guardado y no cambia ni el puerto ni la cuenta al pasar de largo", async () => {
    saveSettings({});
    const api = server();
    await openWizard();
    await next();
    expect(value(await screen.findByLabelText("Puerto"))).toBe("4002");
    expect(value(screen.getByLabelText("Cuenta paper"))).toBe("DU123");
    await next(); // IBKR
    await next(); // IA
    await next("Terminar");
    screen.getByText(/^IA: Ollama/);
    expect(api.sent("PUT /conexiones").map((c) => c.body)).toEqual([{ bot_donde: "local" }]);
  });

  it("cambiar un dato guarda ese y nada más; un puerto vacío no se guarda", async () => {
    saveSettings({});
    const api = server();
    await openWizard();
    await next();
    const port = await screen.findByLabelText("Puerto");
    await userEvent.clear(port);
    await next();
    expect(screen.getByRole("alert").textContent).toContain("Escribe el puerto");
    await userEvent.type(port, "7497");
    await next();
    await waitFor(() => expect(api.sent("PUT /conexiones")).toHaveLength(2));
    expect(api.sent("PUT /conexiones")[1]!.body).toEqual({ ibkr_puerto: 7497 });
  });

  it("si no puede leer lo guardado, no enseña valores inventados", async () => {
    saveSettings({});
    const api = server().on("GET /conexiones", new Failure(500, "disco lleno"));
    await openWizard();
    await next();
    await screen.findByText(/disco lleno/);
    expect(screen.queryByLabelText("Puerto")).toBeNull();
    api.on("GET /conexiones", GUARDADO);
    await userEvent.click(screen.getByRole("button", { name: /Reintentar/ }));
    expect(value(await screen.findByLabelText("Puerto"))).toBe("4002");
  });
});

describe("el bot corre en el ordenador del equipo", () => {
  it("unirse con el código no escribe nada en el servidor del equipo", async () => {
    saveSettings({ token: "t-aqui" });
    const api = server().on("POST /equipo/unirse", { token: "t-equipo", usuario: "sebas" });
    await openWizard();
    await userEvent.click(screen.getByRole("button", { name: "El del equipo" }));
    await userEvent.type(screen.getByLabelText("Dirección del servidor del equipo"), "100.64.0.1:8765/");
    await userEvent.type(screen.getByLabelText("Tu nombre"), "sebas");
    await userEvent.type(screen.getByLabelText("Código de invitación"), "abc");
    await userEvent.click(screen.getByRole("button", { name: "Unirme con el código" }));
    await screen.findByText("Unido como sebas.");
    await next();
    expect(saved()).toMatchObject({ apiUrl: EQUIPO, token: "t-equipo", user: "sebas" });
    const puts = api.sent("PUT /conexiones");
    expect(puts.filter((c) => c.origin === EQUIPO)).toEqual([]);
    // En este ordenador sí se apunta dónde corre el bot, con su propio acceso, para no volver a preguntarlo.
    expect(puts.at(-1)).toMatchObject({ body: { bot_donde: "equipo" } });
  });

  it("sin dirección lo dice, en vez de darse por conectado a este mismo ordenador", async () => {
    saveSettings({});
    const api = server();
    await openWizard();
    await userEvent.click(screen.getByRole("button", { name: "El del equipo" }));
    await next();
    expect(screen.getByRole("alert").textContent).toContain("Escribe la dirección del servidor del equipo");
    expect(api.sent("PUT /conexiones")).toEqual([]);
  });

  it("sin un token que le valga al servidor no sigue: la app saltaría a la pantalla de acceso", async () => {
    saveSettings({});
    server().on("GET /estado", (call: Call) => (call.token === "t-equipo" ? { motor: null } : new Failure(401, "falta el token")));
    await openWizard();
    await userEvent.click(screen.getByRole("button", { name: "El del equipo" }));
    await userEvent.type(screen.getByLabelText("Dirección del servidor del equipo"), "100.64.0.1:8765");
    await next();
    expect((await screen.findByRole("alert")).textContent).toContain("pide tu token");
    expect(saved().apiUrl).toBe(AQUI);
    await userEvent.type(screen.getByLabelText("…o pega tu token"), "t-equipo");
    await next();
    await screen.findByText("Bot: en el ordenador del equipo");
    expect(saved()).toMatchObject({ apiUrl: EQUIPO, token: "t-equipo" });
  });

  it("con el servidor del equipo apagado deja terminar", async () => {
    saveSettings({});
    server().down = true;
    await openWizard();
    await userEvent.click(screen.getByRole("button", { name: "El del equipo" }));
    await userEvent.type(screen.getByLabelText("Dirección del servidor del equipo"), "100.64.0.1:8765");
    await next();
    await screen.findByText("Bot: en el ordenador del equipo");
    expect(saved().apiUrl).toBe(EQUIPO);
  });

  it("conectada al del equipo, «Este ordenador» vuelve a este antes de tocar nada", async () => {
    saveSettings({ apiUrl: EQUIPO, token: "t-equipo" });
    const api = server();
    await openWizard();
    expect(value(screen.getByLabelText("Dirección del servidor del equipo"))).toBe(EQUIPO);
    await userEvent.click(screen.getByRole("button", { name: "Este ordenador" }));
    screen.getByText(EQUIPO); // dice a cuál está conectada
    await next();
    expect(value(await screen.findByLabelText("Puerto"))).toBe("4002");
    expect(saved().apiUrl).not.toBe(EQUIPO);
    expect(api.sent("PUT /conexiones").every((c) => c.origin !== EQUIPO)).toBe(true);
    expect(api.calls.some((c) => c.origin === EQUIPO && c.path.startsWith("/bot-local"))).toBe(false);
  });
});

describe("Ajustes", () => {
  const status = { data: null, error: null, loading: false, refresh: () => undefined } as Resource<Status>;
  const card = (title: string) => within(screen.getByText(title).closest("section, .card") as HTMLElement);

  it("un token cambiado en otro sitio no se pierde al guardar esta tarjeta", async () => {
    saveSettings({ token: "viejo" });
    server();
    renderWithApp(<Ajustes status={status} />);
    const team = card("Servidor del equipo");
    await userEvent.clear(team.getByLabelText("Tu token"));
    await userEvent.type(team.getByLabelText("Tu token"), "nuevo");
    await userEvent.click(team.getByRole("button", { name: "Guardar y probar conexión" }));
    await waitFor(() => expect(saved().token).toBe("nuevo"));
    await userEvent.click(card("Conexión con el motor").getByRole("button", { name: /probar/i }));
    await act(async () => undefined);
    expect(saved().token).toBe("nuevo");
  });

  it("la dirección se guarda como hace falta para usarla", async () => {
    saveSettings({});
    const api = server();
    renderWithApp(<Ajustes status={status} />);
    const motor = card("Conexión con el motor");
    await userEvent.clear(motor.getByLabelText("Dirección"));
    await userEvent.type(motor.getByLabelText("Dirección"), " 100.64.0.1:8765/ ");
    await userEvent.click(motor.getByRole("button", { name: "Guardar y probar" }));
    await motor.findByText(/^Conectado/);
    expect(api.sent("GET /estado").at(-1)!.origin).toBe(EQUIPO);
    expect(saved().apiUrl).toBe(EQUIPO);
  });

  it("buscar el bot en Tailscale usa el acceso de este ordenador, y nunca el de otro", async () => {
    const api = server().on("GET /tailscale", { tailscale: true, mi_ip: null, servidores: [], ayuda: "Nada encendido." });
    saveSettings({ token: "t-aqui" });
    const { unmount } = renderWithApp(<Ajustes status={status} />);
    await userEvent.click(screen.getByRole("button", { name: /Buscar el bot en Tailscale/ }));
    await screen.findByText("Nada encendido.");
    expect(api.sent("GET /tailscale").at(-1)).toMatchObject({ origin: AQUI, token: "t-aqui" });
    unmount();
    saveSettings({ apiUrl: EQUIPO, token: "t-equipo" });
    renderWithApp(<Ajustes status={status} />);
    await userEvent.click(screen.getByRole("button", { name: /Buscar el bot en Tailscale/ }));
    await screen.findByText("Nada encendido.");
    expect(api.sent("GET /tailscale").at(-1)!.origin).not.toBe(EQUIPO);
    expect(api.sent("GET /tailscale").at(-1)!.token).toBeNull();
  });

  it("«Conectar mi móvil»: el acceso recién creado se guarda aunque lo siguiente falle", async () => {
    saveSettings({});
    server()
      .on("GET /bot-local/estado", engine("en_marcha", true))
      .on("GET /bot-local/tailscale", { instalado: true, sesion: true, pasos: [], panel_equipo: false, escuchando_equipo: false })
      .on("GET /equipo/estado", { hay_equipo: false })
      .on("POST /equipo/crear", { token: "t-nuevo", usuario: "ordenador" })
      .on("POST /equipo/invitaciones", () => {
        expect(saved().token).toBe("t-nuevo"); // ya guardado: el resto de la app no se queda fuera
        return new Failure(500, "sin sitio en el disco");
      });
    renderWithApp(<Ajustes status={status} />);
    await userEvent.click(await screen.findByRole("button", { name: /Conectar mi móvil/ }));
    await screen.findByText(/sin sitio en el disco/);
    expect(saved().token).toBe("t-nuevo");
  });

  it("dice la versión de verdad", () => {
    saveSettings({});
    server();
    renderWithApp(<Ajustes status={status} />);
    screen.getByText(new RegExp(`AI Trader ${version.replaceAll(".", "\\.")} ·`));
  });
});

vi.setConfig({ testTimeout: 15_000 });

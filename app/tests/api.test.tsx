import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, CLAUDE_TIMEOUT_MS, apiRequest, useResource } from "../src/lib/api";
import { DEFAULT_API_URL, SettingsProvider, type Settings } from "../src/lib/settings";
import { Failure, FakeServer, advance, later, renderWithApp, saveSettings } from "./helpers";

const SETTINGS = { apiUrl: "http://127.0.0.1:8765", token: "secreto", demo: false } as Settings;

async function failure(p: Promise<unknown>): Promise<ApiError> {
  const e = await p.then(
    () => null,
    (x: unknown) => x,
  );
  expect(e).toBeInstanceOf(ApiError);
  return e as ApiError;
}

describe("apiRequest", () => {
  let server: FakeServer;
  beforeEach(() => {
    server = new FakeServer().install();
  });

  it("un PIN mal puesto dice que falla el PIN, no el token", async () => {
    server.on("POST /seguridad/pin/verificar", new Failure(401, { detail: "PIN incorrecto (4 intentos antes de esperar)", fallos: 1 }));
    const e = await failure(apiRequest(SETTINGS, "/seguridad/pin/verificar", { method: "POST", body: { pin: "0000" } }));
    expect(e.message).toBe("PIN incorrecto (4 intentos antes de esperar)");
    expect(e.kind).toBe("peticion");
  });

  it("un token que no vale sigue diciéndolo", async () => {
    server.on("GET /estado", new Failure(401, "falta el token de la API"));
    const e = await failure(apiRequest(SETTINGS, "/estado"));
    expect(e.kind).toBe("token");
  });

  it("espera a Claude: una respuesta que tarda un minuto no es «no se puede conectar»", async () => {
    vi.useFakeTimers();
    const reply = later<unknown>();
    server.on("POST /chat", () => reply.promise);
    const asked = apiRequest(SETTINGS, "/chat", { method: "POST", body: {}, timeoutMs: CLAUDE_TIMEOUT_MS });
    await vi.advanceTimersByTimeAsync(60_000);
    reply.resolve({ respuesta: "Hola" });
    await expect(asked).resolves.toEqual({ respuesta: "Hola" });
  });

  it("si una orden no se contesta a tiempo, avisa de que puede haberse hecho", async () => {
    vi.useFakeTimers();
    server.on("POST /capital", () => later().promise);
    const asked = failure(apiRequest(SETTINGS, "/capital", { method: "POST", body: { valor: 1 } }));
    await vi.advanceTimersByTimeAsync(20_000);
    const e = await asked;
    expect(e.message).toMatch(/puede que sí lo haya hecho/i);
    expect(e.kind).not.toBe("sin_conexion");
  });

  it("con el motor apagado lo dice al momento", async () => {
    server.down = true;
    const e = await failure(apiRequest(SETTINGS, "/kill-switch", { method: "POST", body: {} }));
    expect(e.kind).toBe("sin_conexion");
  });

  it("si en esa dirección hay otra cosa, lo dice en cristiano", async () => {
    server.on("GET /estado", () => new Response("<!doctype html><title>Router</title>", { status: 200 }));
    const e = await failure(apiRequest(SETTINGS, "/estado"));
    expect(e.message).toMatch(/no contesta AI Trader/);
  });
});

function Probe({ path, every }: { path: string | null; every?: number }) {
  const r = useResource<{ v: string }>(path, every);
  return (
    <p>
      dato: {r.data?.v ?? "nada"} · error: {r.error?.message ?? "no"}
    </p>
  );
}

describe("useResource", () => {
  let server: FakeServer;
  beforeEach(() => {
    server = new FakeServer().install();
    saveSettings({});
  });

  it("un servidor más lento que el intervalo también acaba enseñando sus datos", async () => {
    vi.useFakeTimers();
    server.on("GET /estado", () => new Promise((ok) => setTimeout(() => ok({ v: "vivo" }), 6_000)));
    renderWithApp(<Probe path="/estado" every={5_000} />);
    await advance(7_000);
    expect(screen.getByText(/dato: vivo/)).toBeTruthy();
    expect(server.sent("GET /estado")).toHaveLength(1);
  });

  it("al cambiar de consulta, si la nueva falla no deja los datos de la anterior", async () => {
    server.on("GET /velas/AAPL", { v: "velas de AAPL" });
    server.on("GET /velas/XYZ", new Failure(404, "no hay velas de XYZ"));
    const page = (path: string) => (
      <SettingsProvider>
        <Probe path={path} />
      </SettingsProvider>
    );
    const view = render(page("/velas/AAPL"));
    await screen.findByText(/dato: velas de AAPL/);
    view.rerender(page("/velas/XYZ"));
    await screen.findByText(/dato: nada · error: no hay velas de XYZ/);
  });

  it("si falla una recarga de lo mismo, conserva lo que ya se veía", async () => {
    vi.useFakeTimers();
    server.on("GET /estado", { v: "vivo" });
    renderWithApp(<Probe path="/estado" every={5_000} />);
    await advance(0);
    server.down = true;
    await advance(5_000);
    expect(screen.getByText(/dato: vivo · error: No se puede conectar/)).toBeTruthy();
  });

  it("sin nada que leer no enseña lo último que leyó", async () => {
    server.on("GET /a", { v: "uno" });
    const page = (path: string | null) => (
      <SettingsProvider>
        <Probe path={path} />
      </SettingsProvider>
    );
    const view = render(page("/a"));
    await screen.findByText(/dato: uno/);
    await act(async () => view.rerender(page(null)));
    expect(screen.getByText(/dato: nada/)).toBeTruthy();
  });

  it("la dirección de fábrica es la de la API local", () => {
    expect(DEFAULT_API_URL).toMatch(/^http/);
  });
});

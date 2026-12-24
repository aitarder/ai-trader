import { fireEvent, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { demoRequest } from "../src/lib/demo";
import { fetchText } from "../src/lib/download";
import { BotLocal } from "../src/views/BotLocal";
import { Chat } from "../src/views/Chat";
import { InformeSemanal } from "../src/views/InformeSemanal";
import { Noticias } from "../src/views/Noticias";
import type { Settings } from "../src/lib/settings";
import { Failure, FakeServer, advance, engine, renderWithApp, saveSettings } from "./helpers";

// La app cortaba a los 8 segundos cualquier petición. Claude tarda más que eso casi siempre, y parar el motor puede
// tardar medio minuto: se hacía (y se cobraba), pero la pantalla decía «No se puede conectar con el motor».

const slow = (ms: number, answer: unknown) => () => new Promise((ok) => setTimeout(() => ok(answer), ms));
const REPLY = { respuesta: "Vamos bien.", modelo: "claude", coste_usd: 0.01, gastado_mes: 0.2, presupuesto_mes: 5 };

let server: FakeServer;
beforeEach(() => {
  vi.useFakeTimers();
  saveSettings({});
  server = new FakeServer().withDemoData().install();
});

describe("lo que tarda, se espera", () => {
  it("la respuesta del agente", async () => {
    server.on("POST /chat", slow(50_000, REPLY));
    renderWithApp(<Chat />);
    await advance(500);
    fireEvent.click(screen.getByRole("button", { name: "¿Cómo vamos este mes?" }));
    await advance(60_000);
    expect(screen.getByText("Vamos bien.")).toBeTruthy();
    expect(screen.queryByText(/No hay conexión/)).toBeNull();
  });

  it("la explicación del informe semanal", async () => {
    server.on("POST /informe-semanal/explicar", slow(50_000, REPLY));
    renderWithApp(<InformeSemanal />);
    await advance(500);
    fireEvent.click(screen.getByRole("button", { name: /Que el agente lo explique/ }));
    await advance(60_000);
    expect(screen.getByText("Vamos bien.")).toBeTruthy();
  });

  it("la explicación de una noticia", async () => {
    server.on("POST /noticias/explicar", slow(50_000, { explicacion: "Han vendido más de lo esperado." }));
    renderWithApp(<Noticias />);
    await advance(500);
    const card = document.querySelector<HTMLElement>(".news-main");
    fireEvent.click(card!);
    fireEvent.click(screen.getByRole("button", { name: /Explícamelo/ }));
    await advance(60_000);
    expect(screen.getByText("Han vendido más de lo esperado.")).toBeTruthy();
  });

  it("parar el motor, que puede estar a mitad de un paso", async () => {
    server.on("GET /bot-local/estado", engine("en_marcha", true)).on("POST /bot-local/motor/parar", slow(28_000, { estado: "parado" }));
    renderWithApp(<BotLocal />);
    await advance(500);
    fireEvent.click(screen.getByRole("button", { name: "Parar" }));
    await advance(30_000);
    expect(screen.getByText("Motor: parar enviado.")).toBeTruthy();
  });
});

describe("exportar a CSV", () => {
  const settings = { apiUrl: "http://127.0.0.1:8765", token: "", demo: false } as Settings;

  it("descarga el texto tal cual", async () => {
    server.on("GET /exportar/diario", () => new Response("a,b\n1,2\n"));
    await expect(fetchText(settings, "/exportar/diario")).resolves.toBe("a,b\n1,2\n");
  });

  it("si falla, dice lo que dice el servidor", async () => {
    server.on("GET /exportar/diario", new Failure(409, "Aún no hay diario."));
    await expect(fetchText(settings, "/exportar/diario")).rejects.toThrow("Aún no hay diario.");
    server.on("GET /exportar/diario", new Failure(401, "falta el token de la API"));
    await expect(fetchText(settings, "/exportar/diario")).rejects.toMatchObject({ kind: "token" });
  });
});

it("los datos de la demostración sirven de servidor de mentira", async () => {
  vi.useRealTimers();
  await expect(demoRequest("GET", "/estado", undefined)).resolves.toHaveProperty("motor");
});

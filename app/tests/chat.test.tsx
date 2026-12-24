import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { ChatMessage, ChatReply } from "../src/lib/types";
import { Chat } from "../src/views/Chat";
import { Failure, FakeServer, later, renderWithApp, saveSettings } from "./helpers";

// «Preguntar al agente»: lo que se manda a Claude y que una respuesta ya pagada no se pierda.

const reply = (respuesta: string): ChatReply => ({ respuesta, modelo: "claude", coste_usd: 0.01, gastado_mes: 1, presupuesto_mes: 10 });

function server(): FakeServer {
  saveSettings({});
  return new FakeServer().on("GET /chat", { disponible: true, motivo: null, modelo: "claude", gastado_mes: 1, presupuesto_mes: 10 }).install();
}

async function ask(question: string) {
  const box = await screen.findByPlaceholderText(/Escribe tu pregunta/);
  await userEvent.type(box, `${question}{Enter}`);
}

interface Sent {
  pregunta: string;
  historial: { rol: string; texto: string }[];
}

describe("Preguntar al agente", () => {
  it("con una conversación larga manda solo lo último, y recortado: el servidor rechaza más de 40 mensajes", async () => {
    const old: ChatMessage[] = Array.from({ length: 60 }, (_, i) => ({
      rol: i % 2 ? "agente" : "usuario",
      texto: i === 59 ? "x".repeat(9000) : `mensaje ${i}`,
      at: "2026-12-24T10:00:00Z",
      ...(i === 57 ? { error: true } : {}),
    }));
    localStorage.setItem("ai-trader.chat.motor.v1", JSON.stringify(old));
    const api = server().on("POST /chat", (c: { body: unknown }) => {
      const { historial } = c.body as Sent;
      return historial.length > 40 || historial.some((t) => t.texto.length > 8000) ? new Failure(422, [{ msg: "demasiado largo" }]) : reply("Vamos bien.");
    });
    renderWithApp(<Chat />);
    await ask("¿Cómo vamos?");
    expect(await screen.findByText("Vamos bien.")).toBeTruthy();
    const { pregunta, historial } = api.sent("POST /chat")[0]!.body as Sent;
    expect(pregunta).toBe("¿Cómo vamos?");
    expect(historial).toHaveLength(12);
    expect(historial[0]).toEqual({ rol: "agente", texto: "mensaje 47" }); // sin contar el que fue un error
    expect(historial.map((t) => t.texto)).not.toContain("mensaje 57");
    expect(historial.at(-1)!.texto).toHaveLength(2000);
  });

  it("la respuesta que llega con otra pantalla delante está ahí al volver", async () => {
    const slow = later<ChatReply>();
    server().on("POST /chat", () => slow.promise);
    const first = renderWithApp(<Chat />);
    await ask("¿Cómo vamos?");
    expect(await screen.findByLabelText("El agente está escribiendo")).toBeTruthy();
    first.unmount();
    const second = renderWithApp(<Chat />);
    expect(await screen.findByLabelText("El agente está escribiendo")).toBeTruthy(); // sigue pensando
    second.unmount();
    slow.resolve(reply("Ganando un 2 %."));
    await slow.promise;
    renderWithApp(<Chat />);
    expect(await screen.findByText("Ganando un 2 %.")).toBeTruthy();
    expect(screen.getByText("¿Cómo vamos?")).toBeTruthy();
    expect(screen.queryByLabelText("El agente está escribiendo")).toBeNull();
  });

  it("un fallo se dice en la conversación, se puede volver a preguntar y no va en el contexto", async () => {
    const api = server().on("POST /chat", new Failure(503, "Claude no contesta."));
    renderWithApp(<Chat />);
    await ask("¿Cómo vamos?");
    expect(await screen.findByText("Claude no contesta.")).toBeTruthy();
    api.on("POST /chat", reply("Bien."));
    await ask("¿Y ahora?");
    expect(await screen.findByText("Bien.")).toBeTruthy();
    expect((api.sent("POST /chat")[1]!.body as Sent).historial).toEqual([{ rol: "usuario", texto: "¿Cómo vamos?" }]);
    await userEvent.click(screen.getByRole("button", { name: "Borrar conversación" }));
    expect(screen.queryByText("Bien.")).toBeNull();
    expect(localStorage.getItem("ai-trader.chat.motor.v1")).toBe("[]");
  });

  it("si no se puede preguntar, dice por qué", async () => {
    server().on("GET /chat", new Failure(500, "El motor está ocupado."));
    renderWithApp(<Chat />);
    expect(await screen.findByText("El motor está ocupado.")).toBeTruthy();
  });
});

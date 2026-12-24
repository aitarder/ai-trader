import { act, render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { ToastProvider } from "../src/components/ui";
import { demoRequest } from "../src/lib/demo";
import { SettingsProvider, type Settings } from "../src/lib/settings";

// Servidor falso para los tests de la interfaz: responde a lo que se le diga y apunta todo lo que se le pide.

export interface Call {
  method: string;
  path: string;
  body: unknown;
  /** Servidor al que se ha llamado (http://127.0.0.1:8765, http://100.64.0.1:8765…). */
  origin: string;
  token: string | null;
}

/** Respuesta con error: ``{"detail": …}``, como la manda FastAPI. */
export class Failure {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {}
}

type Answer = (call: Call) => unknown;

export class FakeServer {
  readonly calls: Call[] = [];
  /** Con ``true`` no hay nadie escuchando (conexión rechazada). */
  down = false;
  private demo = false;
  private readonly routes: { method: string; path: string; answer: Answer }[] = [];

  /** ``path`` sin parámetros vale para cualquier consulta; la última que se registre manda. */
  on(route: string, answer: unknown): this {
    const [method, path] = route.split(" ") as [string, string];
    this.routes.unshift({ method, path, answer: typeof answer === "function" ? (answer as Answer) : () => answer });
    return this;
  }

  /** Lo que no se registre lo contestan los datos de la demostración: tienen la misma forma que los de la API. */
  withDemoData(): this {
    this.demo = true;
    return this;
  }

  /** Peticiones hechas a una ruta. */
  sent(route: string): Call[] {
    const [method, path] = route.split(" ") as [string, string];
    return this.calls.filter((c) => c.method === method && c.path.split("?")[0] === path);
  }

  install(): this {
    vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => this.handle(url, init));
    return this;
  }

  private async handle(url: string, init: RequestInit): Promise<Response> {
    const at = new URL(url);
    const auth = (init.headers as Record<string, string> | undefined)?.Authorization;
    const call: Call = {
      method: init.method ?? "GET",
      path: at.pathname + at.search,
      body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
      origin: at.origin,
      token: auth ? auth.replace("Bearer ", "") : null,
    };
    this.calls.push(call);
    const gone = () => new DOMException("Aborted", "AbortError");
    if (init.signal?.aborted) throw gone();
    if (this.down) throw new TypeError("Failed to fetch");
    const route = this.routes.find((r) => r.method === call.method && (r.path === call.path || r.path === at.pathname));
    const cut = new Promise<never>((_, reject) => init.signal?.addEventListener("abort", () => reject(gone())));
    const answer = await Promise.race([Promise.resolve(route ? route.answer(call) : this.unknown(call)), cut]);
    if (answer instanceof Failure) return Response.json({ detail: answer.detail }, { status: answer.status });
    if (answer instanceof Response) return answer;
    return Response.json(answer ?? null);
  }

  private async unknown(call: Call): Promise<unknown> {
    if (!this.demo) return new Failure(404, "Not Found");
    return demoRequest(call.method, call.path, call.body).catch(() => new Failure(404, "Not Found"));
  }
}

/** Promesa que se resuelve a mano: para tener una respuesta «en camino». */
export function later<T>(): { promise: Promise<T>; resolve: (v: T) => void } {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

/** Ajustes guardados en este aparato antes de abrir la app. */
export function saveSettings(patch: Partial<Settings>): void {
  localStorage.setItem("ai-trader.ajustes.v1", JSON.stringify({ apiUrl: "http://127.0.0.1:8765", ...patch }));
}

/** Pinta una pantalla con lo mismo que la rodea en la app (main.tsx). */
export function renderWithApp(ui: ReactElement): RenderResult {
  return render(
    <SettingsProvider>
      <ToastProvider>{ui}</ToastProvider>
    </SettingsProvider>,
  );
}

/** Deja correr ``ms`` del reloj simulado (``vi.useFakeTimers()``) y las respuestas que lleguen entre medias. */
export async function advance(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

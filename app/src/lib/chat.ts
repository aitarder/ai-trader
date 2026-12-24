import { useCallback, useSyncExternalStore } from "react";
import { CLAUDE_TIMEOUT_MS, useApiClient } from "./api";
import { useSettings } from "./settings";
import type { ChatMessage, ChatReply } from "./types";

// La conversación con el agente vive fuera de su pantalla: Claude puede tardar minutos y, si mientras tanto se mira
// otra, la respuesta (ya pagada) tiene que estar ahí al volver.

const KEPT = 60; // mensajes que se guardan en este dispositivo
const MAX_HISTORY = 12; // los que se mandan como contexto: el servidor no usa más y rechaza la pregunta si pasan de 40
const MAX_TEXT = 2000;

interface Conversation {
  messages: ChatMessage[];
  busy: boolean;
  spend: { gastado: number; presupuesto: number } | null;
}

const storeKey = (demo: boolean) => `ai-trader.chat.${demo ? "demo" : "motor"}.v1`;
const conversations = new Map<string, Conversation>();
const listeners = new Set<() => void>();

function load(key: string): Conversation {
  let messages: ChatMessage[] = [];
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    if (Array.isArray(saved)) messages = saved as ChatMessage[];
  } catch {
    // guardado a medias o sin permiso: se empieza de cero
  }
  return { messages, busy: false, spend: null };
}

function get(key: string): Conversation {
  const known = conversations.get(key) ?? load(key);
  conversations.set(key, known);
  return known;
}

function set(key: string, change: Partial<Conversation>): void {
  const next = { ...get(key), ...change };
  conversations.set(key, next);
  if (change.messages) {
    try {
      localStorage.setItem(key, JSON.stringify(next.messages.slice(-KEPT)));
    } catch {
      // sin sitio o sin permiso: la conversación sigue mientras la app esté abierta
    }
  }
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    // Sin nadie mirando basta con lo guardado; en memoria solo queda la que espera una respuesta.
    if (listeners.size === 0) conversations.forEach((c, key) => c.busy || conversations.delete(key));
  };
}

export function useConversation(): Conversation & { send: (text: string) => Promise<void>; clear: () => void } {
  const { settings } = useSettings();
  const api = useApiClient();
  const key = storeKey(settings.demo);
  const state = useSyncExternalStore(subscribe, () => get(key));

  const send = useCallback(
    async (text: string) => {
      const question = text.trim();
      if (!question || get(key).busy) return;
      const add = (m: Omit<ChatMessage, "at">) => [...get(key).messages, { ...m, at: new Date().toISOString() }];
      const historial = get(key)
        .messages.filter((m) => !m.error)
        .slice(-MAX_HISTORY)
        .map((m) => ({ rol: m.rol, texto: m.texto.slice(0, MAX_TEXT) }));
      set(key, { messages: add({ rol: "usuario", texto: question }), busy: true });
      try {
        const r = await api<ChatReply>("/chat", { method: "POST", body: { pregunta: question, historial }, timeoutMs: CLAUDE_TIMEOUT_MS });
        set(key, {
          messages: add({ rol: "agente", texto: r.respuesta }),
          busy: false,
          spend: r.presupuesto_mes > 0 ? { gastado: r.gastado_mes, presupuesto: r.presupuesto_mes } : get(key).spend,
        });
      } catch (e) {
        const texto = e instanceof Error ? e.message : String(e);
        set(key, { messages: add({ rol: "agente", texto, error: true }), busy: false });
      }
    },
    [api, key],
  );
  const clear = useCallback(() => set(key, { messages: [] }), [key]);
  return { ...state, send, clear };
}

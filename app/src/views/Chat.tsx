import { useEffect, useRef, useState, type ReactNode } from "react";
import { Icon } from "../components/Icon";
import { Card } from "../components/ui";
import { ApiError, CLAUDE_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";
import { money } from "../lib/format";
import { useSettings } from "../lib/settings";
import type { ChatAvailability, ChatMessage, ChatReply } from "../lib/types";

// Chat con el agente: preguntas libres sobre la cuenta, las operaciones y el diario. Contesta Claude (vía la API
// del motor, con su límite de gasto) usando solo los datos del motor. Solo explica: nunca opera.

const SUGGESTIONS = [
  "¿Cómo vamos este mes?",
  "¿Qué estrategia está acertando más y cuál menos?",
  "¿Por qué se bloqueó la última operación?",
  "¿Qué posiciones tengo abiertas y cuánto arriesgan?",
  "Explícame el drawdown actual",
  "¿Cuánto me están costando las comisiones y el spread?",
];

const storeKey = (demo: boolean) => `ai-trader.chat.${demo ? "demo" : "motor"}.v1`;

function loadHistory(demo: boolean): ChatMessage[] {
  try {
    const raw = localStorage.getItem(storeKey(demo));
    return raw ? (JSON.parse(raw) as ChatMessage[]) : [];
  } catch {
    return [];
  }
}

export function Chat() {
  const { settings } = useSettings();
  const api = useApiClient();
  const avail = useResource<ChatAvailability>("/chat", 60_000);
  const [messages, setMessages] = useState<ChatMessage[]>(() => loadHistory(settings.demo));
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [spend, setSpend] = useState<{ gastado: number; presupuesto: number } | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => setMessages(loadHistory(settings.demo)), [settings.demo]);
  useEffect(() => {
    localStorage.setItem(storeKey(settings.demo), JSON.stringify(messages.slice(-60)));
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, settings.demo]);

  const available = avail.data?.disponible ?? false;

  const send = async (text: string) => {
    const q = text.trim();
    if (!q || busy) return;
    const history = messages.filter((m) => !m.error).map((m) => ({ rol: m.rol, texto: m.texto }));
    setMessages((m) => [...m, { rol: "usuario", texto: q, at: new Date().toISOString() }]);
    setDraft("");
    setBusy(true);
    try {
      const r = await api<ChatReply>("/chat", { method: "POST", body: { pregunta: q, historial: history }, timeoutMs: CLAUDE_TIMEOUT_MS });
      setMessages((m) => [...m, { rol: "agente", texto: r.respuesta, at: new Date().toISOString() }]);
      if (r.presupuesto_mes > 0) setSpend({ gastado: r.gastado_mes, presupuesto: r.presupuesto_mes });
    } catch (e) {
      const msg =
        e instanceof ApiError
          ? e.kind === "sin_conexion"
            ? "No hay conexión con el motor."
            : e.message
          : String(e);
      setMessages((m) => [...m, { rol: "agente", texto: msg, at: new Date().toISOString(), error: true }]);
    } finally {
      setBusy(false);
      inputRef.current?.focus();
    }
  };

  const budget =
    spend ??
    (avail.data?.presupuesto_mes ? { gastado: avail.data.gastado_mes ?? 0, presupuesto: avail.data.presupuesto_mes } : null);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14, maxWidth: 860, width: "100%", margin: "0 auto" }}>
      {avail.data && !available ? (
        <div className="banner offline" style={{ borderRadius: "var(--radius)", border: 0 }} role="status">
          <Icon name="info" />
          <span>
            <strong>El agente no está disponible.</strong> {avail.data.motivo}
          </span>
        </div>
      ) : null}
      {avail.error && !avail.data ? (
        <div className="banner offline" style={{ borderRadius: "var(--radius)", border: 0 }} role="status">
          <span className="dot bad" />
          <span>
            <strong>Sin conexión con el motor.</strong> El chat necesita la API del motor.
          </span>
        </div>
      ) : null}

      <Card flush className="chat-card">
        <div className="chat-log" aria-live="polite">
          {messages.length === 0 ? (
            <div className="chat-empty">
              <div className="empty-icon">
                <Icon name="chat" size={18} />
              </div>
              <strong>Pregúntale lo que quieras al agente</strong>
              <p className="muted">
                Contesta con los datos del motor: la cuenta, las posiciones, las estadísticas, el diario y las
                estrategias. Explica, pero no opera ni cambia nada.
              </p>
              <div className="chips">
                {SUGGESTIONS.map((s) => (
                  <button key={s} className="chip" onClick={() => void send(s)} disabled={!available || busy}>
                    {s}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m, i) => (
              <div key={i} className={`msg ${m.rol}${m.error ? " error" : ""}`}>
                {m.rol === "agente" ? (
                  <div className="msg-avatar" aria-hidden="true">
                    <Icon name={m.error ? "info" : "chat"} size={14} />
                  </div>
                ) : null}
                <div className="msg-bubble">
                  <span className="sr-only">{m.rol === "usuario" ? "Tú:" : "Agente:"}</span>
                  {m.rol === "agente" && !m.error ? <Markdown text={m.texto} /> : m.texto}
                </div>
              </div>
            ))
          )}
          {busy ? (
            <div className="msg agente">
              <div className="msg-avatar" aria-hidden="true">
                <Icon name="chat" size={14} />
              </div>
              <div className="msg-bubble typing" aria-label="El agente está escribiendo">
                <span />
                <span />
                <span />
              </div>
            </div>
          ) : null}
          <div ref={endRef} />
        </div>

        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            void send(draft);
          }}
        >
          <textarea
            ref={inputRef}
            className="input"
            rows={1}
            value={draft}
            maxLength={2000}
            placeholder={available ? "Escribe tu pregunta…  (Intro envía · Mayús+Intro, nueva línea)" : "El agente no está disponible"}
            aria-label="Pregunta para el agente"
            disabled={!available}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send(draft);
              }
            }}
          />
          <button type="submit" className="btn primary" disabled={!available || busy || !draft.trim()}>
            Enviar
          </button>
        </form>
      </Card>

      <div className="muted" style={{ display: "flex", gap: 12, fontSize: 12, alignItems: "center" }}>
        <span>
          {settings.demo
            ? "Demostración: respuestas fijas, sin Claude."
            : `Responde ${avail.data?.modelo ? `el modelo ${avail.data.modelo}` : "el modelo configurado"} con los datos del motor.`}
          {budget ? ` Gastado este mes: ${money(budget.gastado)} de ${money(budget.presupuesto)}.` : ""}
        </span>
        {messages.length ? (
          <button className="btn small ghost" style={{ marginLeft: "auto" }} onClick={() => setMessages([])}>
            Borrar conversación
          </button>
        ) : null}
      </div>
    </div>
  );
}

/** Markdown mínimo y seguro (sin HTML): párrafos, listas con guion o número, **negrita**, *cursiva* y `código`. */
export function Markdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  const lines = text.replace(/\r/g, "").split("\n");
  let list: { ordered: boolean; items: string[] } | null = null;
  let para: string[] = [];
  const flushPara = () => {
    if (para.length) blocks.push(<p key={blocks.length}>{inline(para.join(" "))}</p>);
    para = [];
  };
  const flushList = () => {
    if (!list) return;
    const items = list.items.map((it, i) => <li key={i}>{inline(it)}</li>);
    blocks.push(list.ordered ? <ol key={blocks.length}>{items}</ol> : <ul key={blocks.length}>{items}</ul>);
    list = null;
  };
  for (const raw of lines) {
    const line = raw.trim();
    const bullet = /^[-*•]\s+(.*)$/.exec(line);
    const ordered = /^\d+[.)]\s+(.*)$/.exec(line);
    const heading = /^#{1,4}\s+(.*)$/.exec(line);
    if (!line) {
      flushPara();
      flushList();
    } else if (bullet || ordered) {
      flushPara();
      const isOrdered = Boolean(ordered);
      if (list && list.ordered !== isOrdered) flushList();
      list = list ?? { ordered: isOrdered, items: [] };
      list.items.push((bullet ?? ordered)?.[1] ?? "");
    } else if (heading) {
      flushPara();
      flushList();
      blocks.push(<p key={blocks.length}><strong>{inline(heading[1] ?? "")}</strong></p>);
    } else {
      flushList();
      para.push(line);
    }
  }
  flushPara();
  flushList();
  return <div className="md">{blocks}</div>;
}

function inline(s: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(s)) !== null) {
    if (m.index > last) out.push(s.slice(last, m.index));
    const tok = m[0];
    if (tok.startsWith("**")) out.push(<strong key={m.index}>{tok.slice(2, -2)}</strong>);
    else if (tok.startsWith("`")) out.push(<code key={m.index}>{tok.slice(1, -1)}</code>);
    else out.push(<em key={m.index}>{tok.slice(1, -1)}</em>);
    last = m.index + tok.length;
  }
  if (last < s.length) out.push(s.slice(last));
  return out;
}

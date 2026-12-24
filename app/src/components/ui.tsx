import { createPortal } from "react-dom";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import type { ApiError } from "../lib/api";
import { frameName } from "../lib/format";
import { Icon, type IconName } from "./Icon";

// Piezas comunes de la interfaz. Todo el texto con colores de texto; el color de estado va siempre con icono o
// palabra (nunca solo el color).

export function Card({
  title,
  subtitle,
  actions,
  children,
  flush = false,
  className = "",
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  flush?: boolean;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {title || actions ? (
        <header className="card-head">
          <div>
            {title ? <h2>{title}</h2> : null}
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
          {actions ? <div className="actions">{actions}</div> : null}
        </header>
      ) : null}
      <div className={flush ? "card-body flush" : "card-body"}>{children}</div>
    </section>
  );
}

/** Etiqueta «Velas de 15 min» de una operación; no pinta nada si no se sabe. */
export function VelasPill({ velas }: { velas?: string | null }) {
  if (!velas) return null;
  return (
    <span className="pill" title="Velas con las que el bot analiza este activo" style={{ whiteSpace: "nowrap" }}>
      {velas === "1d" ? "Velas diarias" : `Velas de ${frameName(velas)}`}
    </span>
  );
}

export function Empty({ icon = "info", title, children }: { icon?: IconName; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-icon">
        <Icon name={icon} size={18} />
      </div>
      <strong>{title}</strong>
      {children ? <p>{children}</p> : null}
    </div>
  );
}

/** Mensaje claro cuando una sección no puede cargar. */
export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  const title =
    error.kind === "sin_conexion"
      ? "El motor no responde"
      : error.kind === "token"
        ? "Falta el token correcto"
        : "No se ha podido cargar";
  const text =
    error.kind === "sin_conexion"
      ? "Arranca la API en el ordenador del motor con «python -m product_api» o revisa la dirección en Ajustes."
      : error.kind === "token"
        ? "Copia en Ajustes el mismo API_TOKEN que tiene el archivo .env del motor."
        : error.message;
  return (
    <Empty icon="plug" title={title}>
      {text}
      {onRetry ? (
        <>
          <br />
          <button className="btn small" style={{ marginTop: 12 }} onClick={onRetry}>
            <Icon name="refresh" size={13} /> Reintentar
          </button>
        </>
      ) : null}
    </Empty>
  );
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
  label: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Switch({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      className="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
    />
  );
}

/** Variación con signo, flecha y color (verde sube, rojo baja). */
export function Delta({ value, children }: { value: number; children: ReactNode }) {
  const dir = value > 0 ? "up" : value < 0 ? "down" : "";
  return (
    <span className={`delta ${dir}`}>
      {dir ? <Icon name={dir} size={12} /> : null}
      {children}
    </span>
  );
}

export function Dialog({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  // Solo al abrir y al cerrar: quien lo abre suele pasar otra función en cada repintado (la app se repinta cada 5 s),
  // y repetirlo devolvía el cursor al primer campo a mitad de escribir.
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const first = ref.current?.querySelector<HTMLElement>("input, textarea, button");
    first?.focus();
    const onKey = (e: globalThis.KeyboardEvent) => e.key === "Escape" && close.current();
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      prev?.focus();
    };
  }, []);
  // Al body con un portal: la barra superior y las tarjetas usan desenfoque/transform, que encerrarían el fondo fijo.
  return createPortal(
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-label={title} ref={ref}>
        <h2>{title}</h2>
        {children}
      </div>
    </div>,
    document.body,
  );
}

// --- preguntas de sí o no -------------------------------------------------------------------------------------

export interface Question {
  title: string;
  text: string;
  /** Lo que dice el botón que sí lo hace («Parar todo», «Quitar acceso»…). */
  yes: string;
  danger?: boolean;
}

const ConfirmContext = createContext<(q: Question) => Promise<boolean>>(() => Promise.resolve(false));

/** Pregunta con un cuadro de la propia app. ``window.confirm`` no vale: en la app de Mac no enseña nada y contesta
 *  que no, así que los botones que preguntaban no hacían nada. */
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [question, setQuestion] = useState<Question | null>(null);
  const pending = useRef<((yes: boolean) => void) | null>(null);
  const answer = useCallback((yes: boolean) => {
    pending.current?.(yes);
    pending.current = null;
    setQuestion(null);
  }, []);
  const ask = useCallback(
    (q: Question) =>
      new Promise<boolean>((resolve) => {
        pending.current?.(false); // otra pregunta encima: la anterior queda en «no»
        pending.current = resolve;
        setQuestion(q);
      }),
    [],
  );
  return (
    <ConfirmContext.Provider value={ask}>
      {children}
      {question ? (
        <Dialog key={question.title} title={question.title} onClose={() => answer(false)}>
          <p>{question.text}</p>
          <div className="dialog-actions">
            <button type="button" className="btn ghost" onClick={() => answer(false)}>
              Cancelar
            </button>
            <button type="button" className={`btn ${question.danger ? "danger" : "primary"}`} onClick={() => answer(true)}>
              {question.yes}
            </button>
          </div>
        </Dialog>
      ) : null}
    </ConfirmContext.Provider>
  );
}

/** ``const confirm = useConfirm(); if (await confirm({...})) …`` */
export function useConfirm() {
  return useContext(ConfirmContext);
}

// --- avisos breves -------------------------------------------------------------------------------------------

const ToastContext = createContext<(msg: string, ms?: number) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [msg, setMsg] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);
  // Sin ``ms``, lo que se tarda en leerlo: 3 segundos no dan para una frase larga.
  const show = useCallback((m: string, ms = Math.max(3200, m.length * 65)) => {
    setMsg(m);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setMsg(null), ms);
  }, []);
  return (
    <ToastContext.Provider value={show}>
      {children}
      {msg ? (
        <div className="toast" role="status">
          {msg}
        </div>
      ) : null}
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}

// --- números que se animan -----------------------------------------------------------------------------------

/** Número que pasa suavemente del valor anterior al nuevo (y parpadea en verde o rojo según suba o baje).
 *  Con «reducir movimiento» del sistema salta directo al valor. Solo cambia la vista, nunca el dato. */
export function AnimatedNumber({
  value,
  format,
  className = "",
  duration = 700,
}: {
  value: number;
  format: (v: number) => string;
  className?: string;
  duration?: number;
}) {
  const [shown, setShown] = useState(value);
  const [flash, setFlash] = useState<"" | "flash-up" | "flash-down">("");
  const from = useRef(value);
  useEffect(() => {
    const start = from.current;
    if (start === value) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    setFlash(value > start ? "flash-up" : "flash-down");
    const clear = window.setTimeout(() => setFlash(""), 900);
    if (reduce) {
      from.current = value;
      setShown(value);
      return () => window.clearTimeout(clear);
    }
    const t0 = performance.now();
    let raf = 0;
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / duration);
      const eased = 1 - Math.pow(1 - k, 3);
      const v = start + (value - start) * eased;
      from.current = v;
      setShown(v);
      if (k < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(raf);
      window.clearTimeout(clear);
    };
  }, [value, duration]);
  return (
    <span className={`${className} ${flash}`.trim()} aria-label={format(value)}>
      {format(shown)}
    </span>
  );
}

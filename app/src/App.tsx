import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { BrandMark, Icon, type IconName } from "./components/Icon";
import { KillSwitchControl, KillBanner } from "./components/KillSwitch";
import { activeAlerts, newBlocked } from "./lib/alerts";
import { PING_TIMEOUT_MS, useResource } from "./lib/api";
import { ago } from "./lib/format";
import { useConnected, useHeartbeat, useTeamMe } from "./lib/equipo";
import { Avatar } from "./components/Presence";
import { notify } from "./lib/notify";
import { isLocalApi, useSettings, type Settings } from "./lib/settings";
import { readStored } from "./lib/storage";
import type { Status } from "./lib/types";
import type { Health } from "./lib/typesFuncional";
import { Acceso } from "./views/Acceso";
import { Ajustes } from "./views/Ajustes";
import { PIN_CHANGED_EVENT, PinScreen, useIdleLock } from "./components/PinLock";
import type { PinStatus } from "./lib/typesSeguridad";
import { ASISTENTE_OMITIDO_KEY, Asistente, type EstadoConexiones } from "./views/Asistente";
import { Aprendizaje } from "./views/Aprendizaje";
import { Backtests } from "./views/Backtests";
import { Chat } from "./views/Chat";
import { Diario } from "./views/Diario";
import { ConfigBot } from "./views/ConfigBot";
import { Equipo } from "./views/Equipo";
import { MobileNav } from "./components/MobileNav";
import { Card, ErrorState } from "./components/ui";
import { Escaner } from "./views/Escaner";
import { Estadisticas } from "./views/Estadisticas";
import { Estrategias } from "./views/Estrategias";
import { Mercado } from "./views/Mercado";
import { Noticias } from "./views/Noticias";
import { MonteCarlo } from "./views/MonteCarlo";
import { Panel } from "./views/Panel";
import { Competicion } from "./views/Competicion";
import { PaperReal } from "./views/PaperReal";
import { Posiciones } from "./views/Posiciones";
import { PorQue } from "./views/PorQue";
import { Riesgo } from "./views/Riesgo";

// Los gráficos de velas cargan su librería solo al abrirlos.
const Graficos = lazy(() => import("./views/Graficos").then((m) => ({ default: m.Graficos })));

type Section =
  | "panel"
  | "posiciones"
  | "mercado"
  | "noticias"
  | "escaner"
  | "riesgo"
  | "paperreal"
  | "competicion"
  | "estadisticas"
  | "diario"
  | "porque"
  | "graficos"
  | "montecarlo"
  | "estrategias"
  | "aprendizaje"
  | "backtests"
  | "agente"
  | "ajustes"
  | "configbot"
  | "equipo";

type Group = "Cuenta" | "Análisis" | "Agente" | "Sistema";

const SECTIONS: { id: Section; group: Group; label: string; icon: IconName; title: string; subtitle: string }[] = [
  { id: "panel", group: "Cuenta", label: "Panel", icon: "panel", title: "Panel", subtitle: "Cómo va la cuenta ahora mismo" },
  { id: "posiciones", group: "Cuenta", label: "Posiciones", icon: "posiciones", title: "Posiciones", subtitle: "Lo que hay abierto y sus stops" },
  { id: "riesgo", group: "Cuenta", label: "Riesgo", icon: "stop", title: "Riesgo", subtitle: "Cuánto podría perder en un mal día y cómo va cada límite" },
  { id: "paperreal", group: "Cuenta", label: "Paper y real", icon: "table", title: "Paper frente a real", subtitle: "Los resultados de cada cuenta uno al lado del otro, y «Probar» en el pasado" },
  { id: "estadisticas", group: "Cuenta", label: "Estadísticas", icon: "estadisticas", title: "Estadísticas", subtitle: "Aciertos, ganancias y pérdidas del agente, netos de costes" },
  { id: "diario", group: "Cuenta", label: "Diario", icon: "diario", title: "Diario", subtitle: "Cada decisión, ejecución y aviso, con su motivo" },
  { id: "porque", group: "Cuenta", label: "Por qué", icon: "info", title: "Por qué compra, vende o mantiene", subtitle: "Cada decisión del bot explicada con palabras sencillas" },
  { id: "mercado", group: "Análisis", label: "Mercado en vivo", icon: "chart", title: "Mercado en vivo", subtitle: "Precio, voto de cada estrategia, decisión y motivo" },
  { id: "noticias", group: "Análisis", label: "Noticias", icon: "noticias", title: "Noticias", subtitle: "Todas las fuentes gratis juntas, sin duplicados y explicadas en sencillo" },
  { id: "escaner", group: "Análisis", label: "Escáner", icon: "refresh", title: "Escáner", subtitle: "Los activos que sigue hoy el motor y por qué" },
  { id: "graficos", group: "Análisis", label: "Gráficos", icon: "velas", title: "Gráficos", subtitle: "Velas con entradas, salidas, stops e indicadores de cada estrategia" },
  { id: "montecarlo", group: "Análisis", label: "Monte Carlo", icon: "montecarlo", title: "Monte Carlo", subtitle: "Qué puede pasar: miles de futuros simulados con las operaciones y precios reales" },
  { id: "estrategias", group: "Análisis", label: "Estrategias", icon: "estrategias", title: "Estrategias", subtitle: "Quién vota y cuánto pesa su voto" },
  { id: "aprendizaje", group: "Análisis", label: "Aprendizaje", icon: "aprendizaje", title: "Aprendizaje", subtitle: "Cómo aprende el bot: versiones del modelo, pesos, pruebas y propuestas" },
  { id: "competicion", group: "Análisis", label: "Competición", icon: "competicion", title: "Competición de bots", subtitle: "Varias versiones del bot con dinero ficticio y los mismos precios: quién va ganando" },
  { id: "backtests", group: "Análisis", label: "Backtests", icon: "backtests", title: "Backtests", subtitle: "Probar el sistema con datos del pasado" },
  { id: "agente", group: "Agente", label: "Preguntar al agente", icon: "chat", title: "Preguntar al agente", subtitle: "Pregúntale lo que quieras sobre la cuenta, las operaciones o el diario" },
  { id: "ajustes", group: "Sistema", label: "Ajustes", icon: "ajustes", title: "Ajustes", subtitle: "Conexión, capital, modo y preferencias" },
  { id: "configbot", group: "Sistema", label: "Configuración del bot", icon: "ajustes", title: "Configuración del bot", subtitle: "Riesgo, escáner, avisos, estrategias y claves, sin tocar archivos" },
  { id: "equipo", group: "Sistema", label: "Equipo", icon: "equipo", title: "Equipo", subtitle: "Quién está conectado, qué ha hecho cada uno y las notas compartidas" },
];

const MODE_LABEL: Record<string, string> = {
  simulacion: "Simulación",
  semiautomatico: "Semiautomático",
  automatico: "Automático",
};

export function App() {
  const { settings } = useSettings();
  const [section, setSection] = useState<Section>("panel");
  const status = useResource<Status>("/estado", 5000, PING_TIMEOUT_MS);
  const s = status.data;
  const motor = s?.motor ?? null;
  const online = status.data !== null && status.error === null;
  useNotifications(status.data, status.error !== null, settings.notifications);
  // S7e: alertas configurables. La salud también dice si el motor está parado o es que la bolsa está cerrada.
  const health = useResource<Health>("/salud", 30_000);
  useAlertNotifications(status.data, health.data, settings.alerts, settings.notifications);

  const [asistente, setAsistente] = useState(false);
  // Con el asistente abierto, el menú también tiene que llevar a donde dice.
  const goTo = useCallback((s: Section) => {
    setAsistente(false);
    setSection(s);
  }, []);
  // Las demás pantallas y el icono de la bandeja (S41) piden ir a una sección con un evento de la ventana.
  useEffect(() => {
    const home = () => goTo("panel");
    const go = (e: Event) => {
      const target = SECTIONS.find((x) => x.id === (e as CustomEvent<unknown>).detail);
      if (target) goTo(target.id);
    };
    window.addEventListener("ai-trader-estado", home);
    window.addEventListener("ai-trader-ir", go);
    return () => {
      window.removeEventListener("ai-trader-estado", home);
      window.removeEventListener("ai-trader-ir", go);
    };
  }, [goTo]);

  // Atajos: ⌘/Ctrl + 1…9 y 0 cambian de sección.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (!/^[0-9]$/.test(e.key)) return;
      const i = e.key === "0" ? 9 : Number(e.key) - 1;
      const target = SECTIONS[i];
      if (target) {
        e.preventDefault();
        goTo(target.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [goTo]);

  // S26: asistente de conexión (se abre solo la primera vez, si falta algo y no se ha omitido; y desde Ajustes)
  const conexiones = useResource<EstadoConexiones>(settings.demo ? null : "/conexiones/estado");
  useEffect(() => {
    // Solo si falta lo imprescindible (dónde va el bot o IBKR). La clave de Claude es opcional: se pone en Ajustes
    // y no debe reabrir el asistente entero tras cada actualización.
    const faltaBase = conexiones.data?.faltan.some((f) => f !== "ia") ?? false;
    // Desde el móvil o el ordenador de un compañero no se abre solo: es la configuración del ordenador del bot.
    if (isLocalApi(settings.apiUrl) && conexiones.data && faltaBase && readStored(ASISTENTE_OMITIDO_KEY) === null) {
      setAsistente(true);
    }
  }, [conexiones.data, settings.apiUrl]);

  // S27: bloqueo con PIN (solo si el servidor tiene un PIN guardado; sin él, la app va como siempre)
  const [pinKnown, setPinKnown] = useState(false); // ¿ha dicho ya el servidor si hay PIN?
  const pin = useResource<PinStatus>("/seguridad/pin", pinKnown ? 60_000 : 5_000, PING_TIMEOUT_MS);
  const [locked, setLocked] = useState(false);
  const pinChecked = useRef(false);
  const pinOn = pin.data?.activo === true;
  useEffect(() => {
    if (pin.data && !pinChecked.current) {
      pinChecked.current = true;
      if (pin.data.activo) setLocked(true); // al abrir la app
    }
    // Un servidor antiguo, o que pide otro token, contesta con un error: tampoco hay PIN que esperar.
    if (pin.data || (pin.error && pin.error.kind !== "sin_conexion")) setPinKnown(true);
  }, [pin.data, pin.error]);
  // El servidor acaba de contestar por otro lado: preguntar ya por el PIN, sin esperar a la siguiente vuelta.
  const answered = status.data !== null;
  useEffect(() => {
    if (answered && !pinKnown) pin.refresh();
  }, [answered, pinKnown]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const on = () => pin.refresh();
    window.addEventListener(PIN_CHANGED_EVENT, on);
    return () => window.removeEventListener(PIN_CHANGED_EVENT, on);
  }, [pin.refresh]); // eslint-disable-line react-hooks/exhaustive-deps
  useIdleLock(pinOn && !locked, pin.data?.minutos_inactividad ?? 5, () => setLocked(true));

  const current = SECTIONS.find((x) => x.id === section) ?? SECTIONS[0]!;
  // S23: modo equipo (si el servidor no lo tiene, nada de esto se dibuja ni se envía)
  const teamMe = useTeamMe();
  const teamOn = teamMe.data?.modo_equipo === true;
  useHeartbeat(teamOn, current.label);
  const connected = useConnected(teamOn);
  const openPositions = motor?.positions.length ?? 0;

  // S23b: el servidor pide token y esta app no tiene ninguno → pantalla de acceso (crear equipo / unirse con código)
  if (!settings.demo && status.error?.kind === "token" && !settings.token.trim()) {
    return <Acceso onDone={status.refresh} />;
  }

  // S27: hasta saber si hay PIN no se enseña nada (evita ver la app un instante); un servidor sin PIN responde y sigue.
  // Solo al abrir: cambiar de servidor o de token desde dentro no puede quitar la pantalla en la que se está.
  if (!pinKnown && (pin.error === null || answered)) return null;
  if (locked && pinOn) return <PinScreen status={pin.data} onUnlock={() => setLocked(false)} />;

  const connection = (
    <ConnectionStatus online={online} demo={settings.demo} asOf={motor?.as_of ?? null} hasMotor={motor !== null}
      errorKind={status.error?.kind ?? null} engine={health.data?.motor.estado ?? null} />
  );

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <BrandMark />
          <span className="brand-name">AI Trader</span>
        </div>
        <nav aria-label="Secciones">
          {SECTIONS.map((x, i) => (
            <div key={x.id} style={{ display: "contents" }}>
              {i > 0 && SECTIONS[i - 1]!.group !== x.group ? <div className="nav-label">{x.group}</div> : null}
              <NavItem item={x} active={section === x.id} onSelect={goTo}
                badge={x.id === "posiciones" && openPositions > 0 ? openPositions : undefined} />
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          {connection}
        </div>
      </aside>

      <MobileNav
        items={SECTIONS}
        current={section}
        onSelect={(id) => goTo(id as Section)}
        openPositions={openPositions}
        status={connection}
      />
      <main className="main">
        <header className="topbar">
          <div className="topbar-title" key={section}>
            <h1>{current.title}</h1>
            <p>{current.subtitle}</p>
          </div>
          <div className="topbar-actions">
            {teamOn && teamMe.data ? (
              <button
                className="btn small ghost team-faces"
                onClick={() => goTo("equipo")}
                title="Quién está conectado: abrir Equipo"
                aria-label={`Conectado como ${teamMe.data.usuario}. Abrir Equipo`}
              >
                {(connected.data?.conectados ?? []).map((c) => (
                  <Avatar key={c.usuario} name={c.usuario} online size={22} />
                ))}
                <span>Conectado como <strong>{teamMe.data.usuario}</strong></span>
              </button>
            ) : null}
            {s ? (
              <span className={`pill ${s.modo_aplicado ? "accent" : "warn"}`} title={s.modo_aplicado ? "Modo activo" : "Guardado, aún no se aplica: el motor opera en simulación"}>
                {MODE_LABEL[s.modo] ?? s.modo}
                {motor?.mode === "paper" ? " · paper" : ""}
              </span>
            ) : null}
            <KillSwitchControl status={s} onChanged={status.refresh} />
          </div>
        </header>

        {settings.demo ? (
          <div className="banner demo" role="status">
            <Icon name="info" />
            <span>
              <strong>Modo demostración.</strong> Todos los datos son ficticios; nada llega al motor ni al broker.
            </span>
            <span className="spacer" />
            <button className="btn small ghost" onClick={() => goTo("ajustes")}>Cambiar en Ajustes</button>
          </div>
        ) : null}
        {motor?.kill_switch.active ? <KillBanner status={s!} onChanged={status.refresh} /> : null}
        {!settings.demo && status.error && section !== "ajustes" ? (
          <div className="banner offline" role="status">
            <span className="dot bad" />
            <span>
              <strong>Sin conexión con el motor.</strong>{" "}
              {status.error.kind === "token" ? "El token no coincide." : "Se reintenta solo cada 5 segundos."}
            </span>
            <span className="spacer" />
            <button className="btn small ghost" onClick={() => goTo("ajustes")}>Revisar conexión</button>
          </div>
        ) : null}

        <div className="content">
          <div className="content-inner" key={asistente ? "asistente" : section}>
            <ErrorBoundary>
            {asistente ? (
              <Asistente onClose={() => { setAsistente(false); conexiones.refresh(); status.refresh(); }} />
            ) : !pinKnown && section !== "ajustes" && section !== "panel" && pin.error ? (
              // Sin motor aún no se sabe si hay PIN: nada de lo guardado en este ordenador (el chat, por ejemplo).
              <Card><ErrorState error={pin.error} onRetry={() => { pin.refresh(); status.refresh(); }} /></Card>
            ) : (
              <>
            {section === "panel" && <Panel status={status} engine={health.data?.motor.estado ?? null} goTo={goTo} />}
            {section === "posiciones" && <Posiciones status={status} />}
            {section === "riesgo" && <Riesgo />}
            {section === "paperreal" && <PaperReal />}
            {section === "competicion" && <Competicion />}
            {section === "mercado" && <Mercado />}
            {section === "noticias" && <Noticias />}
            {section === "escaner" && <Escaner />}
            {section === "estadisticas" && <Estadisticas />}
            {section === "diario" && <Diario />}
            {section === "porque" && <PorQue />}
            {section === "graficos" && (
              <Suspense fallback={null}>
                <Graficos />
              </Suspense>
            )}
            {section === "montecarlo" && <MonteCarlo />}
            {section === "estrategias" && <Estrategias />}
            {section === "aprendizaje" && <Aprendizaje />}
            {section === "backtests" && <Backtests />}
            {section === "agente" && <Chat />}
            {section === "ajustes" && <Ajustes status={status} onAsistente={() => setAsistente(true)} onLock={() => setLocked(true)} />}
            {section === "configbot" && <ConfigBot />}
            {section === "equipo" && <Equipo />}
              </>
            )}
            </ErrorBoundary>
          </div>
        </div>
      </main>
    </div>
  );
}

function NavItem({
  item,
  active,
  onSelect,
  badge,
}: {
  item: (typeof SECTIONS)[number];
  active: boolean;
  onSelect: (s: Section) => void;
  badge?: number;
}) {
  const position = SECTIONS.findIndex((x) => x.id === item.id) + 1;
  const index = position > 10 ? null : position % 10; // los atajos llegan hasta la décima sección
  const mac = navigator.platform.toLowerCase().includes("mac");
  const ref = useRef<HTMLButtonElement>(null);
  // En el móvil la navegación es una fila que se desliza: que la sección abierta quede siempre a la vista.
  useEffect(() => {
    if (active) ref.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [active]);
  return (
    <button
      ref={ref}
      className="nav-item"
      aria-current={active ? "page" : undefined}
      onClick={() => onSelect(item.id)}
      title={index === null ? item.label : `${item.label} (${mac ? "⌘" : "Ctrl+"}${index})`}
    >
      <Icon name={item.icon} />
      {item.label}
      {badge !== undefined ? <span className="nav-badge">{badge}</span> : null}
    </button>
  );
}

function ConnectionStatus({
  online,
  demo,
  asOf,
  hasMotor,
  errorKind,
  engine,
}: {
  online: boolean;
  demo: boolean;
  asOf: string | null;
  hasMotor: boolean;
  errorKind: string | null;
  /** Lo que dice la Salud, que conoce el horario de la bolsa y sus festivos; ``null`` si aún no se sabe. */
  engine: Health["motor"]["estado"] | null;
}) {
  const [, force] = useState(0);
  useEffect(() => {
    const t = window.setInterval(() => force((x) => x + 1), 10_000);
    return () => window.clearInterval(t);
  }, []);
  let dot = "bad";
  let title = "Sin conexión";
  let sub = errorKind === "token" ? "Token incorrecto" : "La API no responde";
  if (online && demo) {
    dot = "warn";
    title = "Demostración";
    sub = "Datos ficticios";
  } else if (online && !hasMotor) {
    dot = "warn";
    title = "API conectada";
    sub = "El motor aún no ha dado ningún paso";
  } else if (online && asOf) {
    // Solo da pasos con la bolsa abierta: en fin de semana o festivo, días sin ninguno es lo normal.
    dot = engine === "parado" ? "warn" : "ok";
    title = engine === "parado" ? "Motor parado" : "Motor conectado";
    sub = `Último paso ${ago(asOf)}`;
  } else if (!online && errorKind === null) {
    dot = "";
    title = "Conectando…";
    sub = "";
  }
  return (
    <div className="conn" aria-live="polite">
      <span className={`dot ${dot}`} />
      <div>
        {title}
        {sub ? <small>{sub}</small> : null}
      </div>
    </div>
  );
}

/** Un tropiezo suelto no es perder la conexión. */
const LOST_AFTER_MS = 30_000;

/** Avisos nativos: kill-switch, operaciones nuevas y pérdida de conexión (solo cambios, nunca al arrancar). */
function useNotifications(status: Status | null, failing: boolean, enabled: boolean) {
  const connected = status !== null; // al abrir la app, o al cambiar de servidor, aún no la ha tenido
  useEffect(() => {
    if (!enabled || !connected || !failing) return;
    const timer = window.setTimeout(
      () => void notify("AI Trader · sin conexión", "La app ha perdido la conexión con el motor."),
      LOST_AFTER_MS,
    );
    return () => window.clearTimeout(timer);
  }, [enabled, connected, failing]);

  const prev = useRef<{ kill: boolean; positions: string; asOf: string } | null>(null);
  useEffect(() => {
    if (!status) prev.current = null; // nada con lo que comparar: lo que ya estaba así no es nuevo
    const motor = status?.motor;
    if (!motor) return;
    const snap = {
      kill: motor.kill_switch.active,
      positions: motor.positions.map((p) => `${p.symbol}:${p.quantity}`).sort().join("|"),
      asOf: motor.as_of,
    };
    const before = prev.current;
    prev.current = snap;
    if (!enabled || !before) return;
    if (snap.kill && !before.kill) {
      void notify("Kill-switch activado", motor.kill_switch.reason ?? "El motor ha parado las entradas.");
    } else if (!snap.kill && before.kill) {
      void notify("Kill-switch desactivado", "El motor vuelve a operar.");
    }
    if (snap.asOf !== before.asOf && snap.positions !== before.positions && motor.last_step.fills > 0) {
      void notify("Operación ejecutada", `${motor.last_step.fills} ejecución(es) en el último paso. Detalle en el Diario.`);
    }
  }, [status, enabled]);
}

/** Alertas configurables (S7e): una notificación al cumplirse la condición; vuelve a avisar cuando deja de cumplirse
 *  y se repite. Solo avisan, no cambian nada del motor. */
function useAlertNotifications(
  status: Status | null,
  health: Health | null,
  cfg: Settings["alerts"],
  enabled: boolean,
) {
  const fired = useRef<Set<string>>(new Set());
  const seenBlocked = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (!health) seenBlocked.current = null;
    else if (!seenBlocked.current) {
      // La que ya estaba al abrir la app no es nueva: se avisaba otra vez en cada arranque.
      const old = newBlocked({ ...cfg, blocked: { on: true } }, health, new Set());
      seenBlocked.current = new Set(old ? [old.key] : []);
    }
    if (!enabled || (!status && !health)) return;
    const active = activeAlerts(cfg, status, health);
    const keys = new Set(active.map((a) => a.key));
    for (const k of [...fired.current]) if (!keys.has(k)) fired.current.delete(k);
    for (const a of active) {
      if (fired.current.has(a.key)) continue;
      fired.current.add(a.key);
      void notify(`AI Trader · ${a.title}`, a.body);
    }
    const blocked = seenBlocked.current && newBlocked(cfg, health, seenBlocked.current);
    if (blocked) {
      seenBlocked.current?.add(blocked.key);
      void notify(`AI Trader · ${blocked.title}`, blocked.body);
    }
  }, [status, health, cfg, enabled]);
}

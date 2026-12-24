import { Suspense, lazy, useEffect, useRef, useState } from "react";
import { BrandMark, Icon, type IconName } from "./components/Icon";
import { KillSwitchControl, KillBanner } from "./components/KillSwitch";
import { activeAlerts, newBlocked } from "./lib/alerts";
import { PING_TIMEOUT_MS, useResource } from "./lib/api";
import { ago } from "./lib/format";
import { useConnected, useHeartbeat, useTeamMe } from "./lib/equipo";
import { Avatar } from "./components/Presence";
import { notify } from "./lib/notify";
import { useSettings, type Settings } from "./lib/settings";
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
import { TrayBridge } from "./components/TrayBridge";
import { Escaner } from "./views/Escaner";
import { Estadisticas } from "./views/Estadisticas";
import { Estrategias } from "./views/Estrategias";
import { Mercado } from "./views/Mercado";
import { Noticias } from "./views/Noticias";
import { MonteCarlo } from "./views/MonteCarlo";
import { Panel } from "./views/Panel";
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
  // S7e: alertas configurables (solo si hay notificaciones; el Panel enseña las activas aunque no)
  const health = useResource<Health>(settings.notifications ? "/salud" : null, 30_000);
  useAlertNotifications(status.data, health.data, settings.alerts, settings.notifications);

  // Atajos: ⌘/Ctrl + 1…9 y 0 cambian de sección.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (!/^[0-9]$/.test(e.key)) return;
      const i = e.key === "0" ? 9 : Number(e.key) - 1;
      const target = SECTIONS[i];
      if (target) {
        e.preventDefault();
        setSection(target.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // S26: asistente de conexión (se abre solo la primera vez, si falta algo y no se ha omitido; y desde Ajustes)
  const [asistente, setAsistente] = useState(false);
  const conexiones = useResource<EstadoConexiones>(settings.demo ? null : "/conexiones/estado");
  useEffect(() => {
    // Solo si falta lo imprescindible (dónde va el bot o IBKR). La clave de Claude es opcional: se pone en Ajustes
    // y no debe reabrir el asistente entero tras cada actualización.
    const faltaBase = conexiones.data?.faltan.some((f) => f !== "ia") ?? false;
    // Desde el móvil o el ordenador de un compañero no se abre solo: es la configuración del ordenador del bot.
    const aquiMismo = /^https?:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/.test(settings.apiUrl);
    if (aquiMismo && conexiones.data && faltaBase && localStorage.getItem(ASISTENTE_OMITIDO_KEY) === null) {
      setAsistente(true);
    }
  }, [conexiones.data, settings.apiUrl]);

  // S27: bloqueo con PIN (solo si el servidor tiene un PIN guardado; sin él, la app va como siempre)
  const pin = useResource<PinStatus>("/seguridad/pin", 60_000);
  const [locked, setLocked] = useState(false);
  const pinChecked = useRef(false);
  const pinOn = pin.data?.activo === true;
  useEffect(() => {
    if (pin.data && !pinChecked.current) {
      pinChecked.current = true;
      if (pin.data.activo) setLocked(true); // al abrir la app
    }
  }, [pin.data]);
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

  // S27: hasta saber si hay PIN no se enseña nada (evita ver la app un instante); un servidor sin PIN responde y sigue
  if (pin.data === null && pin.error === null) return null;
  if (locked && pinOn) return <PinScreen status={pin.data} onUnlock={() => setLocked(false)} />;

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
              <NavItem item={x} active={section === x.id} onSelect={setSection}
                badge={x.id === "posiciones" && openPositions > 0 ? openPositions : undefined} />
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          <ConnectionStatus online={online} demo={settings.demo} asOf={motor?.as_of ?? null}
            hasMotor={motor !== null} errorKind={status.error?.kind ?? null} />
        </div>
      </aside>

      <MobileNav
        items={SECTIONS}
        current={section}
        onSelect={(id) => setSection(id as Section)}
        openPositions={openPositions}
        status={
          <ConnectionStatus online={online} demo={settings.demo} asOf={motor?.as_of ?? null}
            hasMotor={motor !== null} errorKind={status.error?.kind ?? null} />
        }
      />
      <TrayBridge goTo={(s) => setSection(s as Section)} />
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
                onClick={() => setSection("equipo")}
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
            <button className="btn small ghost" onClick={() => setSection("ajustes")}>Cambiar en Ajustes</button>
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
            <button className="btn small ghost" onClick={() => setSection("ajustes")}>Revisar conexión</button>
          </div>
        ) : null}

        <div className="content">
          <div className="content-inner" key={asistente ? "asistente" : section}>
            {asistente ? (
              <Asistente onClose={() => { setAsistente(false); conexiones.refresh(); status.refresh(); }} />
            ) : (
              <>
            {section === "panel" && <Panel status={status} goTo={setSection} />}
            {section === "posiciones" && <Posiciones status={status} />}
            {section === "riesgo" && <Riesgo />}
            {section === "paperreal" && <PaperReal />}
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
}: {
  online: boolean;
  demo: boolean;
  asOf: string | null;
  hasMotor: boolean;
  errorKind: string | null;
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
    // El motor solo da pasos con el mercado abierto: más de un día sin pasos merece mirarlo.
    const stale = Date.now() - new Date(asOf).getTime() > 86_400_000;
    dot = stale ? "warn" : "ok";
    title = "Motor conectado";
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

/** Avisos nativos: kill-switch, operaciones nuevas y pérdida de conexión (solo cambios, nunca al arrancar). */
function useNotifications(status: Status | null, failing: boolean, enabled: boolean) {
  const prev = useRef<{ kill: boolean; positions: string; failing: boolean; asOf: string } | null>(null);
  useEffect(() => {
    const motor = status?.motor;
    const snap = {
      kill: motor?.kill_switch.active ?? false,
      positions: (motor?.positions ?? []).map((p) => `${p.symbol}:${p.quantity}`).sort().join("|"),
      failing,
      asOf: motor?.as_of ?? "",
    };
    const before = prev.current;
    prev.current = failing && before ? { ...before, failing } : snap;
    if (!enabled || !before) return;
    if (failing && !before.failing) {
      void notify("AI Trader · sin conexión", "La app ha perdido la conexión con el motor.");
      return;
    }
    if (failing || !motor) return;
    if (snap.kill && !before.kill) {
      void notify("Kill-switch activado", motor.kill_switch.reason ?? "El motor ha parado las entradas.");
    } else if (!snap.kill && before.kill) {
      void notify("Kill-switch desactivado", "El motor vuelve a operar.");
    }
    if (snap.asOf !== before.asOf && snap.positions !== before.positions && motor.last_step.fills > 0) {
      void notify("Operación ejecutada", `${motor.last_step.fills} ejecución(es) en el último paso. Detalle en el Diario.`);
    }
  }, [status, failing, enabled]);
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
  const seenBlocked = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!enabled || (!status && !health)) return;
    const active = activeAlerts(cfg, status, health);
    const keys = new Set(active.map((a) => a.key));
    for (const k of [...fired.current]) if (!keys.has(k)) fired.current.delete(k);
    for (const a of active) {
      if (fired.current.has(a.key)) continue;
      fired.current.add(a.key);
      void notify(`AI Trader · ${a.title}`, a.body);
    }
    const blocked = newBlocked(cfg, health, seenBlocked.current);
    if (blocked) {
      seenBlocked.current.add(blocked.key);
      void notify(`AI Trader · ${blocked.title}`, blocked.body);
    }
  }, [status, health, cfg, enabled]);
}

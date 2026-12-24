import { BuscarBot } from "../components/BuscarBot";
import { DineroReal } from "./DineroReal";
import { ListoParaReal } from "./ListoParaReal";
import { useEffect, useState } from "react";
import { version } from "../../package.json";
import { Icon } from "../components/Icon";
import { NumberInput } from "../components/NumberInput";
import { Card, Segmented, Switch, useToast } from "../components/ui";
import { ApiError, PING_TIMEOUT_MS, apiRequest, useApiClient, useResource, type Resource } from "../lib/api";
import { money } from "../lib/format";
import { notificationsAllowed, notify } from "../lib/notify";
import { DEFAULT_API_URL, cleanApiUrl, useSettings, type Theme } from "../lib/settings";
import type { Mode, Status } from "../lib/types";
import { useTeamMe } from "../lib/equipo";
import type { TeamMe } from "../lib/typesEquipo";
import { Alertas } from "./Alertas";
import { BotLocal } from "./BotLocal";
import { Seguridad } from "./Seguridad";

const MODES: { value: Mode; label: string; text: string }[] = [
  { value: "simulacion", label: "Simulación", text: "Opera en la cuenta paper de IBKR. Es lo único que el motor aplica hoy." },
  { value: "semiautomatico", label: "Semiautomático", text: "Pedirá tu visto bueno antes de cada operación. Se guarda, pero aún no se aplica." },
  { value: "automatico", label: "Automático", text: "Operará sin pedir confirmación. Se guarda, pero aún no se aplica." },
];

export function Ajustes({ status, onAsistente, onLock }: { status: Resource<Status>; onAsistente?: () => void; onLock?: () => void }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20, maxWidth: 820 }}>
      {onAsistente ? (
        <Card title="Asistente de conexión" subtitle="Configura el bot, IBKR paper, la IA y los datos paso a paso, con «Probar conexión»">
          <button className="btn primary" onClick={onAsistente}>Asistente de conexión</button>
        </Card>
      ) : null}
      <BotLocal />
      <Connection status={status} />
      <TeamServer status={status} />
      <Seguridad onLock={onLock} />
      <Capital status={status} />
      <ModeCard status={status} />
      <DineroReal />
      <ListoParaReal />
      <Preferences />
      <Alertas />
      <p className="muted" style={{ fontSize: 12, textAlign: "center" }}>
        AI Trader {version} · La app nunca habla con el broker: solo lee el motor y le deja órdenes de control.
      </p>
    </div>
  );
}

/**
 * Dirección y token que se escriben en «Conexión con el motor» y en «Servidor del equipo». Son los mismos de la app: si
 * cambian en otro sitio (la otra tarjeta, «Conectar mi móvil»), aquí también. Con los de antes en pantalla, guardar
 * borraba el acceso recién creado.
 */
function useServerFields() {
  const { settings } = useSettings();
  const [url, setUrl] = useState(settings.apiUrl);
  const [token, setToken] = useState(settings.token);
  useEffect(() => setUrl(settings.apiUrl), [settings.apiUrl]);
  useEffect(() => setToken(settings.token), [settings.token]);
  return { url, setUrl, token, setToken, target: { apiUrl: cleanApiUrl(url) || DEFAULT_API_URL, token: token.trim() } };
}

function Connection({ status }: { status: Resource<Status> }) {
  const { settings, update } = useSettings();
  const { url, setUrl, token, setToken, target } = useServerFields();
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const dirty = target.apiUrl !== settings.apiUrl || target.token !== settings.token;

  const probe = async () => {
    setBusy(true);
    setTest(null);
    try {
      const s = await apiRequest<Status>({ ...settings, ...target, demo: false }, "/estado", { timeoutMs: PING_TIMEOUT_MS });
      setTest({ ok: true, text: s.motor ? "Conectado. El motor responde." : "Conectado. La API responde; el motor aún no ha dado ningún paso." });
      return true;
    } catch (e) {
      setTest({ ok: false, text: e instanceof ApiError ? e.message : String(e) });
      return false;
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Conexión con el motor" subtitle="Dirección del ordenador del bot. Si es este mismo, déjala como está">
      <form
        style={{ display: "flex", flexDirection: "column", gap: 14 }}
        onSubmit={async (e) => {
          e.preventDefault();
          await probe();
          update(target);
          status.refresh();
        }}
      >
        <div className="form-row">
          <div className="field" style={{ flex: 2, minWidth: 220 }}>
            <label htmlFor="api-url">Dirección</label>
            <input id="api-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} spellCheck={false} />
          </div>
          <div className="field" style={{ flex: 1, minWidth: 180 }}>
            <label htmlFor="api-token">Token (opcional)</label>
            <input id="api-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder="API_TOKEN del .env" autoComplete="off" />
          </div>
        </div>
        <div className="form-row" style={{ alignItems: "center" }}>
          <button type="submit" className="btn primary" disabled={busy}>
            {dirty ? "Guardar y probar" : "Probar conexión"}
          </button>
          {url !== DEFAULT_API_URL ? (
            <button type="button" className="btn ghost" onClick={() => setUrl(DEFAULT_API_URL)}>Usar la de por defecto</button>
          ) : null}
          {test ? (
            <span className={`pill ${test.ok ? "good" : "bad"}`}>
              <Icon name={test.ok ? "check" : "x"} size={12} /> {test.text}
            </span>
          ) : null}
        </div>
      </form>
      <div className="settings-row" style={{ margin: "18px -20px -20px", borderTop: "1px solid var(--hairline)" }}>
        <div className="text">
          <strong>Modo demostración</strong>
          <span>Datos ficticios para enseñar la app sin motor. Nada se manda a ningún sitio.</span>
        </div>
        <Switch label="Modo demostración" checked={settings.demo} onChange={(demo) => update({ demo })} />
      </div>
    </Card>
  );
}

function Capital({ status }: { status: Resource<Status> }) {
  const api = useApiClient();
  const toast = useToast();
  const current = status.data?.motor?.allocated_capital ?? null;
  const [edit, setEdit] = useState<number | null>(null); // lo escrito, si vale; si no, sigue el del motor
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changed = edit !== null && edit !== current;

  return (
    <Card title="Capital asignado" subtitle="Todos los tamaños se calculan sobre esta cifra, nunca sobre el saldo total de la cuenta">
      <form
        className="form-row"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!changed) return;
          setBusy(true);
          setError(null);
          try {
            await api("/capital", { method: "PUT", body: { valor: edit } });
            toast(`Capital de ${money(edit, "USD", 0)} enviado: el motor lo aplica en segundos`);
            status.refresh();
          } catch (err) {
            setError(err instanceof ApiError ? err.message : String(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <div className="field" style={{ width: 220 }}>
          <label htmlFor="capital">USD</label>
          <NumberInput id="capital" className="input" thousands min={1} value={edit ?? current} onChange={setEdit} disabled={current === null} />
        </div>
        <button type="submit" className="btn primary" disabled={!changed || busy}>Aplicar</button>
        <span className="muted" style={{ fontSize: 12.5, alignSelf: "center" }}>
          {current === null
            ? "Disponible cuando el motor esté conectado."
            : `Ahora: ${money(current, "USD", 0)}${changed ? ` · Pasará a: ${money(edit, "USD", 0)}` : ""}`}
        </span>
      </form>
      {error ? <div style={{ color: "var(--bad-ink)", fontSize: 12.5, marginTop: 8 }}>{error}</div> : null}
    </Card>
  );
}

function ModeCard({ status }: { status: Resource<Status> }) {
  const api = useApiClient();
  const toast = useToast();
  const mode = status.data?.modo ?? null;
  const [error, setError] = useState<string | null>(null);
  const text = MODES.find((m) => m.value === mode)?.text;

  return (
    <Card title="Modo de operación" subtitle="Hoy el motor opera solo en simulación (cuenta paper); los otros modos se preparan aquí">
      {mode === null ? (
        <span className="muted">Disponible cuando la API esté conectada.</span>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, alignItems: "flex-start" }}>
          <Segmented
            label="Modo"
            value={mode}
            options={MODES}
            onChange={async (m) => {
              setError(null);
              try {
                await api("/modo", { method: "PUT", body: { modo: m } });
                toast(m === "simulacion" ? "Modo simulación" : "Guardado. El motor sigue en simulación hasta que este modo exista.");
                status.refresh();
              } catch (err) {
                setError(err instanceof ApiError ? err.message : String(err));
              }
            }}
          />
          {text ? (
            <span className={`pill ${status.data?.modo_aplicado ? "accent" : "warn"}`} style={{ height: "auto", padding: "4px 10px", whiteSpace: "normal" }}>
              {text}
            </span>
          ) : null}
          {error ? <div style={{ color: "var(--bad-ink)", fontSize: 12.5 }}>{error}</div> : null}
        </div>
      )}
    </Card>
  );
}

function Preferences() {
  const { settings, update } = useSettings();
  const toast = useToast();
  return (
    <Card title="Preferencias" flush>
      <div className="settings-row">
        <div className="text">
          <strong>Notificaciones</strong>
          <span>Avisa si salta el kill-switch, si hay una operación nueva o si se pierde la conexión.</span>
        </div>
        <button
          className="btn small ghost"
          onClick={async () => {
            if (await notificationsAllowed(true)) void notify("AI Trader", "Las notificaciones funcionan.");
            else toast("El sistema no permite notificaciones a la app: actívalas en los ajustes del ordenador.");
          }}
        >
          <Icon name="bell" size={13} /> Probar
        </button>
        <Switch
          label="Notificaciones"
          checked={settings.notifications}
          onChange={async (on) => {
            update({ notifications: on });
            if (on && !(await notificationsAllowed(true))) toast("Permite las notificaciones en los ajustes del ordenador.");
          }}
        />
      </div>
      <MobileNotifications />
      <div className="settings-row">
        <div className="text">
          <strong>Apariencia</strong>
          <span>Claro, oscuro o el que use el ordenador.</span>
        </div>
        <Segmented<Theme>
          label="Apariencia"
          value={settings.theme}
          onChange={(theme) => update({ theme })}
          options={[
            { value: "sistema", label: "Sistema" },
            { value: "claro", label: "Claro" },
            { value: "oscuro", label: "Oscuro" },
          ]}
        />
      </div>
    </Card>
  );
}

/**
 * S23, «Servidor del equipo»: la dirección y el token de arriba sirven para TODAS las llamadas de la app. Aquí se
 * pone el nombre de cada uno, se prueba la conexión y se ve quién es el servidor que responde.
 */
function TeamServer({ status }: { status: Resource<Status> }) {
  const { settings, update } = useSettings();
  const me = useTeamMe();
  const { url, setUrl, token, setToken, target } = useServerFields();
  const [user, setUser] = useState(settings.user);
  useEffect(() => setUser(settings.user), [settings.user]);
  const [test, setTest] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const probe = async () => {
    setBusy(true);
    setTest(null);
    const trial = { ...settings, ...target, demo: false };
    try {
      await apiRequest<Status>(trial, "/estado", { timeoutMs: PING_TIMEOUT_MS });
    } catch (e) {
      setTest({ ok: false, text: e instanceof ApiError ? e.message : String(e) });
      setBusy(false);
      return;
    }
    try {
      const who = await apiRequest<TeamMe>(trial, "/equipo/yo");
      const wanted = user.trim().toLowerCase();
      if (!who.modo_equipo) {
        setTest({ ok: true, text: "Conectado. El servidor aún no tiene usuarios del equipo (TEAM_USERS)." });
      } else if (wanted && wanted !== who.usuario) {
        setTest({ ok: false, text: `Conectado, pero este token es de «${who.usuario}», no de «${wanted}». Revisa el token.` });
      } else {
        setTest({ ok: true, text: `Conectado como ${who.usuario}. Equipo: ${who.equipo.join(", ")}.` });
      }
    } catch {
      setTest({ ok: true, text: "Conectado. Este servidor es de una versión sin modo equipo." });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card
      title="Servidor del equipo"
      subtitle="Para trabajar Carlos y Sebastián sobre el mismo motor: la dirección de Tailscale del servidor, tu usuario y tu token"
    >
      <form
        style={{ display: "flex", flexDirection: "column", gap: 14 }}
        onSubmit={async (e) => {
          e.preventDefault();
          await probe();
          update({ ...target, user: user.trim().toLowerCase() });
          status.refresh();
          me.refresh();
        }}
      >
        <div className="form-row">
          <div className="field" style={{ flex: 2, minWidth: 220 }}>
            <label htmlFor="team-url">URL del servidor</label>
            <input id="team-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} spellCheck={false} placeholder="http://100.101.102.103:8765" />
          </div>
          <div className="field" style={{ flex: 1, minWidth: 130 }}>
            <label htmlFor="team-user">Usuario</label>
            <input id="team-user" className="input" value={user} onChange={(e) => setUser(e.target.value)} placeholder="carlos" autoComplete="off" />
          </div>
          <div className="field" style={{ flex: 1, minWidth: 180 }}>
            <label htmlFor="team-token">Tu token</label>
            <input id="team-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
          </div>
        </div>
        <BuscarBot onPick={setUrl} />
        <div className="form-row" style={{ alignItems: "center" }}>
          <button type="submit" className="btn primary" disabled={busy}>Guardar y probar conexión</button>
          {test ? (
            <span className={`pill ${test.ok ? "good" : "bad"}`} style={{ height: "auto", padding: "4px 10px", whiteSpace: "normal" }}>
              <Icon name={test.ok ? "check" : "x"} size={12} /> {test.text}
            </span>
          ) : me.data ? (
            <span className="muted" style={{ fontSize: 12.5 }}>
              {me.data.modo_equipo ? `Ahora: conectado como ${me.data.usuario}.` : "El servidor no tiene usuarios del equipo."}
            </span>
          ) : null}
        </div>
        <span className="muted" style={{ fontSize: 12.5 }}>
          Es la misma dirección y el mismo token de «Conexión con el motor»: guardarlos aquí los cambia allí. Guía paso a paso: servidor/GUIA_EQUIPO.md.
        </span>
      </form>
    </Card>
  );
}

/** S28: avisos al móvil con ntfy, configurados en el .env del servidor (NTFY_TEMA). */
function MobileNotifications() {
  const api = useApiClient();
  const toast = useToast();
  const st = useResource<{ movil: boolean; tema: string | null; ultimo_error: string | null; ayuda: string | null }>("/notificaciones");
  return (
    <div className="settings-row">
      <div className="text">
        <strong>Avisos en el móvil</strong>
        <span>
          {st.data?.movil
            ? `Encendidos: suscríbete al tema «${st.data.tema}» en la app ntfy del móvil.${st.data.ultimo_error ? ` Último error: ${st.data.ultimo_error}` : ""}`
            : st.data?.ayuda ?? "Operaciones, alertas y errores en el móvil, aunque la app esté cerrada."}
        </span>
      </div>
      <button
        className="btn small ghost"
        disabled={!st.data?.movil}
        onClick={async () => {
          try {
            await api("/notificaciones/prueba", { method: "POST" });
            toast("Aviso de prueba enviado al móvil.");
          } catch (e) {
            toast(e instanceof Error ? e.message : String(e));
          }
        }}
      >
        <Icon name="bell" size={13} /> Probar
      </button>
    </div>
  );
}

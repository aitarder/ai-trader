import { useState, type FormEvent } from "react";
import { NumberInput } from "../components/NumberInput";
import { PIN_CHANGED_EVENT } from "../components/PinLock";
import { Card, Empty, ErrorState, useConfirm, useToast } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { ago, dateTime } from "../lib/format";
import type { Integrity, PinStatus, SecurityEvent, TeamKey } from "../lib/typesSeguridad";

// Seguridad (S27): PIN de la app, llaves del equipo revocables, registro de eventos e integridad de los archivos.
// Todo es opcional: sin PIN no se bloquea nada, y un servidor antiguo (sin /seguridad) simplemente no muestra esto.

const ACTIONS: Record<string, string> = {
  pin_creado: "PIN creado",
  pin_cambiado: "PIN cambiado",
  pin_quitado: "PIN quitado",
  pin_fallido: "PIN incorrecto",
  pin_bloqueado: "Intento durante la espera",
  llave_revocada: "Llave revocada",
  llave_renovada: "Llave renovada",
  integridad_modificada: "Archivos modificados",
  integridad_sin_manifiesto: "Sin manifiesto de integridad",
  integridad_ok: "Integridad comprobada",
};

export function Seguridad({ onLock }: { onLock?: () => void }) {
  const pin = useResource<PinStatus>("/seguridad/pin", 30_000);
  if (pin.error?.status === 404) return null; // servidor sin S27: nada que enseñar
  if (pin.error && !pin.data) return <Card title="Bloqueo con PIN"><ErrorState error={pin.error} onRetry={pin.refresh} /></Card>;
  return (
    <>
      <PinCard status={pin.data} refresh={pin.refresh} onLock={onLock} />
      <KeysCard />
      <EventsCard />
    </>
  );
}

function PinCard({ status, refresh, onLock }: { status: PinStatus | null; refresh: () => void; onLock?: () => void }) {
  const api = useApiClient();
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [typed, setTyped] = useState<number | null>(); // sin tocar la casilla, los minutos que ya hay
  const minutes = typed === undefined ? (status?.minutos_inactividad ?? 5) : typed;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const active = status?.activo === true;
  const digits = (v: string) => v.replace(/\D/g, "");

  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setCurrent("");
      setNext("");
      setTyped(undefined);
      toast(done);
      refresh();
      window.dispatchEvent(new Event(PIN_CHANGED_EVENT));
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
      refresh();
    } finally {
      setBusy(false);
    }
  };

  const create = (e: FormEvent) => {
    e.preventDefault();
    void run(() => api("/seguridad/pin", { method: "POST", body: { pin: next, minutos_inactividad: minutes } }), "PIN activado");
  };
  const onlyMinutes = active && next === "" && typeof typed === "number"; // los minutos se cambian sin elegir otro PIN
  const change = (e: FormEvent) => {
    e.preventDefault();
    if (onlyMinutes) {
      void run(() => api("/seguridad/pin/inactividad", { method: "PUT", body: { actual: current, minutos_inactividad: typed } }), "Minutos guardados");
      return;
    }
    void run(() => api("/seguridad/pin", { method: "PUT", body: { actual: current, nuevo: next, minutos_inactividad: minutes } }), "PIN cambiado");
  };
  const remove = () => void run(() => api("/seguridad/pin/quitar", { method: "POST", body: { pin: current } }), "PIN quitado");

  return (
    <Card
      title="Bloqueo con PIN"
      subtitle="La app se bloquea al abrirla y tras un rato sin usarla. Es el candado de la pantalla; la API sigue protegida por el token"
      actions={<span className={`pill ${active ? "good" : ""}`}>{active ? "Activo" : "Sin PIN"}</span>}
    >
      <form onSubmit={active ? change : create} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div className="form-row">
          {active ? (
            <div className="field" style={{ flex: 1, minWidth: 150 }}>
              <label htmlFor="pin-actual">PIN actual</label>
              <input id="pin-actual" className="input" type="password" inputMode="numeric" autoComplete="off" value={current} onChange={(e) => setCurrent(digits(e.target.value))} />
            </div>
          ) : null}
          <div className="field" style={{ flex: 1, minWidth: 150 }}>
            <label htmlFor="pin-nuevo">{active ? "PIN nuevo" : "Elige un PIN (4 a 12 números)"}</label>
            <input id="pin-nuevo" className="input" type="password" inputMode="numeric" autoComplete="off" value={next} onChange={(e) => setNext(digits(e.target.value))} maxLength={12} />
          </div>
          <div className="field" style={{ width: 180 }}>
            <label htmlFor="pin-min">Bloquear tras (minutos)</label>
            <NumberInput id="pin-min" className="input" min={1} max={240} step={1} required value={minutes} onChange={setTyped} />
          </div>
        </div>
        <div className="form-row" style={{ alignItems: "center" }}>
          <button type="submit" className="btn primary" disabled={busy || (next.length < 4 && !onlyMinutes) || (active && current.length === 0)}>
            {!active ? "Activar PIN" : onlyMinutes ? "Guardar minutos" : "Cambiar PIN"}
          </button>
          {active ? (
            <>
              <button type="button" className="btn ghost" disabled={busy || current.length === 0} onClick={remove}>Quitar PIN (pide el actual)</button>
              {onLock ? <button type="button" className="btn ghost" onClick={onLock}>Bloquear ahora</button> : null}
            </>
          ) : null}
          {error ? <span role="alert" style={{ color: "var(--bad-ink)", fontSize: 13 }}>{error}</span> : null}
        </div>
        <span className="muted" style={{ fontSize: 12.5 }}>
          Tras 5 fallos seguidos hay que esperar 30 s, y la espera se duplica con cada fallo más (hasta 1 hora). Si olvidas el PIN, borra
          la carpeta «seguridad» de los datos de la app con la app cerrada.
        </span>
      </form>
    </Card>
  );
}

function KeysCard() {
  const api = useApiClient();
  const toast = useToast();
  const confirm = useConfirm();
  const keys = useResource<{ yo: string; llaves: TeamKey[] }>("/equipo/llaves", 30_000);
  const [fresh, setFresh] = useState<{ usuario: string; token: string } | null>(null);
  if (!keys.data) return null; // sin equipo o servidor antiguo
  const act = async (fn: () => Promise<unknown>, msg: string) => {
    try {
      await fn();
      toast(msg);
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e));
    }
    keys.refresh();
  };
  const revoke = async (user: string) => {
    const yes = await confirm({ title: `¿Revocar la llave de ${user}?`, text: "Dejará de entrar al instante.", yes: "Revocar", danger: true });
    if (yes) await act(() => api(`/equipo/llaves/${encodeURIComponent(user)}`, { method: "DELETE" }), `Llave de ${user} revocada`);
  };
  return (
    <Card title="Llaves del equipo" subtitle="Cada miembro entra con su propia llave (token). Revocar una la anula al instante; el miembro y su historial se conservan">
      <table className="table">
        <thead>
          <tr>
            <th>Usuario</th>
            <th>Creada</th>
            <th>Último uso</th>
            <th>Estado</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {keys.data.llaves.map((k) => (
            <tr key={k.usuario}>
              <td className="symbol">{k.usuario}{k.usuario === keys.data?.yo ? " (tú)" : ""}</td>
              <td>{k.creada ? dateTime(k.creada) : "—"}</td>
              <td>{k.ultimo_uso ? <>{ago(k.ultimo_uso)}{k.desde ? <span className="muted"> · {k.desde}</span> : null}</> : <span className="muted">—</span>}</td>
              <td><span className={`pill ${k.estado === "activa" ? "good" : "bad"}`}>{k.estado === "activa" ? "Activa" : "Revocada"}</span></td>
              <td style={{ textAlign: "right" }}>
                {!k.gestionable ? (
                  <span className="muted" style={{ fontSize: 12 }}>Se cambia en el .env</span>
                ) : k.usuario === keys.data?.yo ? null : k.estado === "activa" ? (
                  <button className="btn small ghost" onClick={() => void revoke(k.usuario)}>Revocar</button>
                ) : (
                  <button className="btn small ghost" onClick={() => void act(async () => setFresh(await api<{ usuario: string; token: string }>(`/equipo/llaves/${encodeURIComponent(k.usuario)}/renovar`, { method: "POST" })), `Llave nueva para ${k.usuario}`)}>Dar llave nueva</button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {fresh ? (
        <p style={{ marginTop: 12, fontSize: 13 }}>
          Llave nueva de <strong>{fresh.usuario}</strong> (solo se ve ahora; pásasela por un canal privado): <code className="mono">{fresh.token}</code>
        </p>
      ) : null}
    </Card>
  );
}

function EventsCard() {
  const ev = useResource<{ total: number; eventos: SecurityEvent[] }>("/seguridad/eventos?limite=20", 30_000);
  if (!ev.data) return null;
  return (
    <Card title="Eventos de seguridad" subtitle="PIN fallidos, llaves revocadas y avisos de integridad (también en la actividad del equipo)">
      {ev.data.eventos.length === 0 ? (
        <Empty title="Sin eventos" />
      ) : (
        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13 }}>
          {ev.data.eventos.map((e) => (
            <li key={e.id}>
              <strong>{ACTIONS[e.accion] ?? e.accion}</strong> <span className="muted">· {e.usuario} · {dateTime(e.at)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** Aviso de integridad para la pantalla Salud. No dibuja nada si el servidor es antiguo. */
export function IntegridadAviso() {
  const res = useResource<Integrity>("/seguridad/integridad", 300_000);
  const i = res.data;
  if (!i) return null;
  const tone = i.estado === "ok" ? "good" : i.estado === "modificado" ? "bad" : "warn";
  const label = { ok: "Archivos íntegros", modificado: "Archivos modificados", sin_manifiesto: "Sin manifiesto", manifiesto_invalido: "Manifiesto ilegible" }[i.estado];
  return (
    <div style={{ gridColumn: "1 / -1" }}>
      <dt>Integridad de la app</dt>
      <dd>
        <span className={`pill ${tone}`}>{label}</span>
        <span className="muted" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4 }}>{i.texto}</span>
        {i.modificados.concat(i.faltan).length > 0 ? (
          <span className="mono" style={{ display: "block", fontSize: 12, fontWeight: 400, marginTop: 4, color: "var(--bad-ink)" }}>
            {i.modificados.concat(i.faltan).slice(0, 5).join(", ")}
          </span>
        ) : null}
      </dd>
    </div>
  );
}

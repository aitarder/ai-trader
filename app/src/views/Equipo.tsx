import { useState } from "react";
import { Icon } from "../components/Icon";
import { NotesPanel } from "../components/Nota";
import { Avatar } from "../components/Presence";
import { Card, Empty, ErrorState, Segmented, useConfirm, useToast } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { useConnected, useTeamMe } from "../lib/equipo";
import { ago, dateTime } from "../lib/format";
import {
  ACTION_LABEL,
  NOTE_KIND_LABEL,
  activityDetail,
  showCode,
  type Activity,
  type Invite,
  type Member,
  type NoteKind,
} from "../lib/typesEquipo";
import { CreateForm } from "./Acceso";

type Tab = "actividad" | "notas" | "invitar" | "miembros";

/** Pantalla «Equipo»: quién está conectado, qué ha hecho cada uno y las notas compartidas. */
export function Equipo() {
  const me = useTeamMe();
  const connected = useConnected(me.data !== null);
  const [tab, setTab] = useState<Tab>(() => {
    const t = sessionStorage.getItem("equipo-tab"); // S41: «Invitar» desde Ajustes → Bot
    sessionStorage.removeItem("equipo-tab");
    return t === "invitar" ? "invitar" : "actividad";
  });

  if (me.error && !me.data) {
    return (
      <Card>
        {me.error.status === 404 ? (
          <Empty icon="equipo" title="Este servidor no tiene el modo equipo">
            Actualiza el motor a la última versión y vuelve a abrir esta pantalla. Los pasos están en servidor/GUIA_EQUIPO.md.
          </Empty>
        ) : (
          <ErrorState error={me.error} onRetry={me.refresh} />
        )}
      </Card>
    );
  }
  if (!me.data) return <Card><Empty title="Cargando…" /></Card>;

  return (
    <>
      {!me.data.modo_equipo ? (
        <p className="muted" style={{ fontSize: 12.5, display: "flex", gap: 8, alignItems: "flex-start" }}>
          <Icon name="info" size={14} />
          El servidor no tiene usuarios del equipo configurados: eres «{me.data.usuario}» y no se apunta la actividad. Mira
          servidor/GUIA_EQUIPO.md para crear los tokens de Carlos y Sebastián.
        </p>
      ) : null}
      <Card
        title="Conectados ahora"
        subtitle={`Tú eres ${me.data.usuario}. Se considera conectado a quien ha dado señales en los últimos 90 segundos.`}
        actions={<button className="btn small ghost" onClick={connected.refresh} title="Actualizar"><Icon name="refresh" size={13} /></button>}
      >
        {connected.error && !connected.data ? (
          <ErrorState error={connected.error} onRetry={connected.refresh} />
        ) : (connected.data?.conectados ?? []).length === 0 ? (
          <span className="muted">Nadie conectado ahora mismo.</span>
        ) : (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 16 }}>
            {(connected.data?.conectados ?? []).map((c) => (
              <div key={c.usuario} style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <Avatar name={c.usuario} online />
                <div>
                  <strong>{c.usuario}</strong>
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    {c.pantalla ? `Mirando ${c.pantalla}` : "Pantalla no indicada"} · {ago(c.visto)}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
      <div className="toolbar">
        <Segmented<Tab>
          label="Sección"
          value={tab}
          onChange={setTab}
          options={[
            { value: "actividad", label: "Actividad" },
            { value: "notas", label: "Notas" },
            { value: "invitar", label: "Invitar" },
            { value: "miembros", label: "Miembros" },
          ]}
        />
      </div>
      {tab === "actividad" ? <ActivityList team={me.data.equipo} /> : null}
      {tab === "notas" ? <Notes /> : null}
      {tab === "invitar" ? <Invites teamOn={me.data.modo_equipo} onCreated={me.refresh} /> : null}
      {tab === "miembros" ? <Members teamOn={me.data.modo_equipo} /> : null}
    </>
  );
}

/** «Paró IB Gateway» → «paró IB Gateway», para detrás del nombre. */
const inSentence = (label: string) => label.charAt(0).toLowerCase() + label.slice(1);

function ActivityList({ team }: { team: string[] }) {
  const [user, setUser] = useState("");
  const [action, setAction] = useState("");
  const [since, setSince] = useState("");
  const params = new URLSearchParams({ limite: "200" });
  if (user) params.set("usuario", user);
  if (action) params.set("accion", action);
  if (since) params.set("desde", since);
  const res = useResource<{ total: number; actividad: Activity[] }>(`/equipo/actividad?${params.toString()}`, 20_000);
  const rows = res.data?.actividad ?? [];
  return (
    <Card
      title="Actividad reciente"
      subtitle="Quién cambió qué y cuándo (ajustes, motor, capital, kill-switch, backtests, validaciones, chats y notas)"
      flush
    >
      <div className="toolbar" style={{ padding: "12px 16px", flexWrap: "wrap" }}>
        <select className="input" style={{ height: 30, width: 150 }} aria-label="Usuario" value={user} onChange={(e) => setUser(e.target.value)}>
          <option value="">Todos</option>
          {team.map((u) => <option key={u} value={u}>{u}</option>)}
        </select>
        <select className="input" style={{ height: 30, width: 210 }} aria-label="Acción" value={action} onChange={(e) => setAction(e.target.value)}>
          <option value="">Cualquier acción</option>
          {Object.entries(ACTION_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
          Desde
          <input className="input" type="date" style={{ height: 30 }} value={since} onChange={(e) => setSince(e.target.value)} />
        </label>
        {user || action || since ? (
          <button className="btn small ghost" onClick={() => { setUser(""); setAction(""); setSince(""); }}>Quitar filtros</button>
        ) : null}
        <span className="muted" style={{ marginLeft: "auto", fontSize: 12.5 }}>
          {res.data ? `${rows.length} de ${res.data.total}` : ""}
        </span>
      </div>
      {res.error && !res.data ? (
        <ErrorState error={res.error} onRetry={res.refresh} />
      ) : !res.data ? (
        <Empty title="Cargando…" />
      ) : rows.length === 0 ? (
        <Empty icon="diario" title="Sin actividad">
          Aquí aparecerá lo que haga cada persona del equipo (solo cuando el servidor tiene usuarios configurados).
        </Empty>
      ) : (
        <div className="list">
          {rows.map((a) => (
            <div key={a.id} style={{ display: "flex", gap: 12, alignItems: "center", padding: "10px 20px", borderTop: "1px solid var(--hairline)" }}>
              <Avatar name={a.usuario} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <strong>{a.usuario}</strong> <span>{inSentence(ACTION_LABEL[a.accion] ?? a.accion)}</span>
                {activityDetail(a) ? <div className="muted" style={{ fontSize: 12.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{activityDetail(a)}</div> : null}
              </div>
              <span className="muted" style={{ fontSize: 12.5 }}>{dateTime(a.at)}</span>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function Notes() {
  const [kind, setKind] = useState<NoteKind | "">("");
  const [archived, setArchived] = useState(false);
  return (
    <Card
      title="Notas del equipo"
      subtitle="La más reciente primero. Para ligar una nota a una decisión, un backtest, una estrategia o un activo, usa el botón «Nota» de esa pantalla."
      actions={
        <>
          <select className="input" style={{ height: 30, width: 190 }} aria-label="Tipo de nota" value={kind} onChange={(e) => setKind(e.target.value as NoteKind | "")}>
            <option value="">Todas</option>
            {(Object.keys(NOTE_KIND_LABEL) as NoteKind[]).map((k) => <option key={k} value={k}>{NOTE_KIND_LABEL[k]}</option>)}
          </select>
          <label className="muted" style={{ fontSize: 12.5, display: "inline-flex", alignItems: "center", gap: 6 }}>
            <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} /> Ver archivadas
          </label>
        </>
      }
    >
      <NotesPanel kind={null} refId={null} filterKind={kind} archived={archived} showLink />
    </Card>
  );
}

/** S23b: códigos de invitación de un solo uso (caducan a las 48 h). Si aún no hay equipo, aquí se crea. */
function Invites({ teamOn, onCreated }: { teamOn: boolean; onCreated: () => void }) {
  const api = useApiClient();
  const toast = useToast();
  const list = useResource<{ invitaciones: Invite[] }>(teamOn ? "/equipo/invitaciones" : null, 30_000);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rows = list.data?.invitaciones ?? [];

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      list.refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const copy = async (code: string) => {
    try {
      await navigator.clipboard.writeText(code);
      toast("Código copiado");
    } catch {
      toast(`Cópialo a mano: ${code}`);
    }
  };

  if (!teamOn) {
    return (
      <Card title="Crear el equipo" subtitle="Aún no hay equipo en este servidor. Tú serás el administrador y luego podrás invitar a los demás.">
        <CreateForm onDone={onCreated} />
      </Card>
    );
  }
  return (
    <Card
      title="Invitar"
      subtitle="Genera un código y pásaselo a quien quieras. Vale una sola vez y caduca a las 48 horas."
      actions={
        <button className="btn primary small" disabled={busy} onClick={() => act(() => api("/equipo/invitaciones", { method: "POST" }))}>
          Generar código
        </button>
      }
      flush
    >
      {error ? <p className="muted" role="alert" style={{ padding: "0 20px" }}>{error}</p> : null}
      {list.error && !list.data ? (
        <ErrorState error={list.error} onRetry={list.refresh} />
      ) : rows.length === 0 ? (
        <Empty icon="equipo" title="Sin invitaciones">Pulsa «Generar código» para invitar a alguien.</Empty>
      ) : (
        <div className="list">
          {rows.map((i) => (
            <div key={i.codigo} style={{ display: "flex", gap: 12, alignItems: "center", padding: "10px 20px", borderTop: "1px solid var(--hairline)" }}>
              <strong className="mono" style={{ fontSize: 16, letterSpacing: 1 }}>{showCode(i.codigo)}</strong>
              <div style={{ flex: 1, minWidth: 0 }} className="muted">
                {i.estado === "activa" ? `Caduca ${dateTime(i.caduca)}` : null}
                {i.estado === "usada" ? `Usada por ${i.usada_por ?? "alguien"}` : null}
                {i.estado === "caducada" ? "Caducada" : null}
                {i.estado === "revocada" ? "Revocada" : null}
                <span style={{ fontSize: 12.5 }}> · creada por {i.creada_por}</span>
              </div>
              {i.estado === "activa" ? (
                <>
                  <button className="btn small" onClick={() => copy(i.codigo)}>Copiar</button>
                  <button
                    className="btn small ghost"
                    disabled={busy}
                    onClick={() => act(() => api(`/equipo/invitaciones/${encodeURIComponent(i.codigo)}`, { method: "DELETE" }))}
                  >
                    Revocar
                  </button>
                </>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

/** S23b: quién tiene acceso. Quitar a alguien le corta el acceso al momento (no puedes quitarte a ti mismo). */
function Members({ teamOn }: { teamOn: boolean }) {
  const api = useApiClient();
  const confirm = useConfirm();
  const list = useResource<{ nombre_equipo: string | null; yo: string; miembros: Member[] }>(teamOn ? "/equipo/miembros" : null, 30_000);
  const [error, setError] = useState<string | null>(null);

  if (!teamOn) {
    return (
      <Card title="Miembros">
        <Empty icon="equipo" title="Aún no hay equipo">Créalo en la sección «Invitar».</Empty>
      </Card>
    );
  }
  const remove = async (name: string) => {
    const yes = await confirm({ title: `¿Quitar el acceso a ${name}?`, text: "Dejará de poder entrar con su token.", yes: "Quitar acceso", danger: true });
    if (!yes) return;
    setError(null);
    try {
      await api(`/equipo/miembros/${encodeURIComponent(name)}`, { method: "DELETE" });
      list.refresh();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const rows = list.data?.miembros ?? [];
  return (
    <Card title="Miembros" subtitle={list.data?.nombre_equipo ? `Equipo «${list.data.nombre_equipo}»` : undefined} flush>
      {error ? <p className="muted" role="alert" style={{ padding: "0 20px" }}>{error}</p> : null}
      {list.error && !list.data ? (
        <ErrorState error={list.error} onRetry={list.refresh} />
      ) : (
        <div className="list">
          {rows.map((m) => (
            <div key={m.usuario} style={{ display: "flex", gap: 12, alignItems: "center", padding: "10px 20px", borderTop: "1px solid var(--hairline)" }}>
              <Avatar name={m.usuario} />
              <div style={{ flex: 1 }}>
                <strong>{m.usuario}</strong>
                {m.usuario === list.data?.yo ? <span className="muted"> (tú)</span> : null}
                <div className="muted" style={{ fontSize: 12.5 }}>
                  {m.origen === "configuracion" ? "Definido en el .env del servidor" : m.desde ? `Se unió ${dateTime(m.desde)}` : "Creado desde la app"}
                </div>
              </div>
              {m.usuario !== list.data?.yo && m.origen === "app" ? (
                <button className="btn small ghost" onClick={() => remove(m.usuario)}>Quitar acceso</button>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

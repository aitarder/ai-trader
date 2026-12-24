import { useState, type FormEvent } from "react";
import { BrandMark, Icon } from "../components/Icon";
import { Card, Segmented } from "../components/ui";
import { ApiError, PING_TIMEOUT_MS, apiRequest, useResource } from "../lib/api";
import { useSettings } from "../lib/settings";
import type { TeamJoined, TeamState } from "../lib/typesEquipo";

type Tab = "crear" | "unirme" | "token";

/** iPhone o iPad con la página abierta en Safari y no desde el icono de la pantalla de inicio. */
function enSafariDelMovil(): boolean {
  const nav = navigator as Navigator & { standalone?: boolean };
  return /iPhone|iPad|iPod/.test(nav.userAgent) && nav.standalone !== true;
}

/** Pasa a minúsculas y quita lo que el servidor no admite en un nombre de usuario. */
function cleanUser(v: string): string {
  return v.trim().toLowerCase();
}

/**
 * Pantalla de acceso (S23b): se ve cuando el servidor pide token y esta app no tiene ninguno guardado.
 * «Crear equipo» (solo si aún no hay) y «Unirme con código» guardan el token donde lo guarda Ajustes.
 */
export function Acceso({ onDone }: { onDone: () => void }) {
  const state = useResource<TeamState>("/equipo/estado");
  const hay = state.data?.hay_equipo;
  const [picked, setPicked] = useState<Tab | null>(null);
  const tab: Tab = picked ?? (hay === false ? "crear" : "unirme");
  const options: { value: Tab; label: string }[] = [
    ...(hay === false ? [{ value: "crear" as Tab, label: "Crear equipo" }] : []),
    { value: "unirme", label: "Unirme con código" },
    { value: "token", label: "Tengo un token" },
  ];

  return (
    <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 24 }}>
      <div style={{ width: "100%", maxWidth: 460, display: "flex", flexDirection: "column", gap: 16 }}>
        <div className="brand" style={{ justifyContent: "center" }}>
          <BrandMark />
          AI Trader
        </div>
        {enSafariDelMovil() ? (
          <Card title="Antes de entrar, ponla en tu pantalla de inicio">
            <p>
              En Safari, pulsa <strong>Compartir</strong> y luego <strong>Añadir a pantalla de inicio</strong>. Abre AI Trader
              desde ese icono y escribe allí el código: solo vale una vez y el icono no comparte la sesión con Safari.
            </p>
          </Card>
        ) : null}
        <Card
          title={state.data?.nombre_equipo ? `Equipo «${state.data.nombre_equipo}»` : "Acceso al equipo"}
          subtitle="Este servidor pide acceso. Entra con un código de invitación o crea el equipo si eres el primero."
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Segmented<Tab> label="Cómo entrar" value={tab} onChange={setPicked} options={options} />
            {tab === "crear" && hay === false ? <CreateForm onDone={onDone} /> : null}
            {tab === "unirme" ? <JoinForm onDone={onDone} /> : null}
            {tab === "token" ? <TokenForm onDone={onDone} /> : null}
          </div>
        </Card>
      </div>
    </div>
  );
}

/** Crea el equipo (primer usuario = administrador) y entra. También se usa desde Equipo cuando aún no hay equipo. */
export function CreateForm({ onDone }: { onDone: () => void }) {
  const { settings, update } = useSettings();
  const [team, setTeam] = useState("");
  const [user, setUser] = useState(settings.user);
  const { busy, error, run } = useSubmit();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      const r = await apiRequest<TeamJoined>({ ...settings, demo: false }, "/equipo/crear", {
        method: "POST",
        body: { nombre_equipo: team.trim(), usuario: cleanUser(user) },
      });
      update({ token: r.token, user: r.usuario });
      onDone();
    });
  };
  return (
    <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="field">
        <label htmlFor="acc-team">Nombre del equipo</label>
        <input id="acc-team" className="input" value={team} onChange={(e) => setTeam(e.target.value)} placeholder="Carlos y Sebas" autoComplete="off" />
      </div>
      <div className="field">
        <label htmlFor="acc-user-c">Tu usuario</label>
        <input id="acc-user-c" className="input" value={user} onChange={(e) => setUser(e.target.value)} placeholder="carlos" autoComplete="off" />
        <span className="hint">Letras minúsculas, números, - y _.</span>
      </div>
      <Feedback error={error} />
      <div>
        <button type="submit" className="btn primary" disabled={busy || !team.trim() || !user.trim()}>Crear equipo y entrar</button>
      </div>
    </form>
  );
}

function JoinForm({ onDone }: { onDone: () => void }) {
  const { settings, update } = useSettings();
  const [code, setCode] = useState("");
  const [user, setUser] = useState(settings.user);
  const { busy, error, run } = useSubmit();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      const r = await apiRequest<TeamJoined>({ ...settings, demo: false }, "/equipo/unirse", {
        method: "POST",
        body: { codigo: code.trim(), usuario: cleanUser(user) },
      });
      update({ token: r.token, user: r.usuario });
      onDone();
    });
  };
  return (
    <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="field">
        <label htmlFor="acc-code">Código de invitación</label>
        <input id="acc-code" className="input mono" value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} placeholder="K7MQ-4XPD" autoComplete="off" spellCheck={false} />
        <span className="hint">Te lo pasa quien ya está en el equipo. Vale una vez y caduca a las 48 horas.</span>
      </div>
      <div className="field">
        <label htmlFor="acc-user-j">Tu usuario</label>
        <input id="acc-user-j" className="input" value={user} onChange={(e) => setUser(e.target.value)} placeholder="sebas" autoComplete="off" />
      </div>
      <Feedback error={error} />
      <div>
        <button type="submit" className="btn primary" disabled={busy || !code.trim() || !user.trim()}>Unirme y entrar</button>
      </div>
    </form>
  );
}

/** Para quien ya tiene un token (el de TEAM_USERS o el API_TOKEN del .env): el mismo que se pone en Ajustes. */
function TokenForm({ onDone }: { onDone: () => void }) {
  const { settings, update } = useSettings();
  const [token, setToken] = useState("");
  const { busy, error, run } = useSubmit();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      await apiRequest({ ...settings, token: token.trim(), demo: false }, "/estado", { timeoutMs: PING_TIMEOUT_MS });
      update({ token: token.trim() });
      onDone();
    });
  };
  return (
    <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="field">
        <label htmlFor="acc-token">Token</label>
        <input id="acc-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
        <span className="hint">El de tu usuario en el .env del servidor (TEAM_USERS) o el API_TOKEN.</span>
      </div>
      <Feedback error={error} />
      <div>
        <button type="submit" className="btn primary" disabled={busy || !token.trim()}>Entrar</button>
      </div>
    </form>
  );
}

function useSubmit() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, run };
}

function Feedback({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <span className="pill bad" role="alert" style={{ height: "auto", padding: "4px 10px", whiteSpace: "normal" }}>
      <Icon name="x" size={12} /> {error}
    </span>
  );
}

import { useEffect, useState } from "react";
import { InstalarBoton, PasosBot } from "../components/PasosBot";
import { Card, ErrorState, Switch } from "../components/ui";
import { ApiError, SLOW_TIMEOUT_MS, apiRequest, useApiClient, useResource } from "../lib/api";
import { processState } from "../lib/format";
import { isLocalApi, useSettings } from "../lib/settings";
import { showCode, type Invite, type TeamJoined, type TeamState } from "../lib/typesEquipo";
import { abrirEnlace, autoarranqueActivo, enApp, ponerAutoarranque } from "../lib/tauri";

// S39: «Este ordenador es el bot». Motor vigilado por el servidor de la app (arrancar, parar, reiniciar, estado,
// registro) e importar el bot montado a mano. S41: arranque al iniciar sesión, IB Gateway (IBC) y Tailscale.

interface Estado {
  activo: boolean;
  config: { activo: boolean; mantener_despierto: boolean };
  motor: { estado: string; detalle: string; pid: number | null; mantener_despierto: { activo: boolean; metodo: string | null } };
  equipo?: { problema: string | null };
}
interface Hallazgo {
  ruta: string;
}
interface Gateway {
  instalado: boolean;
  version: string | null;
  ibc_listo: boolean;
  configurado: boolean;
  usuario_guardado: boolean;
  password_guardada: boolean;
  puerto: number;
  puerto_abierto: boolean;
  estado: string;
  url_descarga: string;
  pasos: string[];
  aviso_2fa: string;
}
interface Tailscale {
  instalado: boolean;
  sesion: boolean;
  estado: string | null;
  mi_ip: string | null;
  nombre: string | null;
  direccion: string | null;
  url_descarga: string;
  pasos: string[];
  ayuda: string | null;
  panel_equipo: boolean;
  escuchando_equipo: boolean;
}

export function BotLocal() {
  const api = useApiClient();
  const { settings } = useSettings();
  const est = useResource<Estado>("/bot-local/estado", 5000);
  const log = useResource<{ lineas: string[] }>("/bot-local/motor/log?lineas=40", 10000);
  const found = useResource<{ encontrados: Hallazgo[] }>("/bot-local/importar");
  const [msg, setMsg] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setMsg(null);
    try {
      await fn();
      setMsg(ok);
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : String(e));
    }
    est.refresh();
    log.refresh();
  };
  const motor = (accion: string) => run(() => api(`/bot-local/motor/${accion}`, { method: "POST", timeoutMs: SLOW_TIMEOUT_MS }), `Motor: ${accion} enviado.`);
  const m = est.data?.motor;
  const state = m ? processState(m.estado) : "…";
  // Sin nada que añadir, el servidor manda «Parado.» como detalle de «parado»: no hace falta decirlo dos veces.
  const detail = m?.detalle && m.detalle.replace(/\.$/, "").toLowerCase() !== state ? m.detalle : null;
  const gw = useResource<Gateway>("/bot-local/gateway", 5000);
  const ts = useResource<Tailscale>("/bot-local/tailscale", 15000);
  const [auto, setAuto] = useState<boolean | null>(null);
  useEffect(() => {
    void autoarranqueActivo().then(setAuto);
  }, []);

  const title = isLocalApi(settings.apiUrl) ? "Este ordenador es el bot" : "El ordenador del bot";
  if (est.error && !est.data) return <Card title={title}><ErrorState error={est.error} onRetry={est.refresh} /></Card>;

  return (
    <Card title={title} subtitle="El motor corre dentro de la app: se vigila y se relanza solo, y el equipo no se duerme mientras opera">
      <p>
        Estado: <strong>{state}</strong>
        {detail ? <span className="muted"> {detail}</span> : null}
      </p>
      <p className="muted">
        Evitar suspensión: {m?.mantener_despierto.activo ? `sí (${m.mantener_despierto.metodo})` : "no"}
      </p>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
        <button className="btn primary" onClick={() => void motor("arrancar")}>Arrancar</button>
        <button className="btn" onClick={() => void motor("parar")}>Parar</button>
        <button className="btn" onClick={() => void motor("reiniciar")}>Reiniciar</button>
        <button
          className="btn"
          disabled={!est.data}
          onClick={() => void run(() => api("/bot-local/config", { method: "PUT", body: { activo: !est.data?.activo } }), "Guardado.")}
        >
          {est.data?.activo ? "Desactivar el modo bot" : "Activar el modo bot (arranca al abrir la app)"}
        </button>
      </div>
      {enApp() ? (
        <div style={{ marginTop: 12, display: "flex", gap: 10, alignItems: "center" }}>
          <Switch
            checked={auto === true}
            onChange={(v) =>
              void run(async () => {
                await ponerAutoarranque(v);
                setAuto(v);
              }, v ? "La app arrancará sola al iniciar sesión (escondida en la bandeja)." : "Arranque automático desactivado.")
            }
            label="Arrancar la app al iniciar sesión"
          />
          <span>Arrancar al iniciar sesión (se abre escondida en la bandeja; con el modo bot activo, arranca el motor)</span>
        </div>
      ) : null}
      {msg ? <p role="status">{msg}</p> : null}
      <section style={{ marginTop: 16 }}>
        <h4 style={{ margin: "0 0 6px" }}>Guía paso a paso</h4>
        <PasosBot />
      </section>
      <GatewaySeccion gw={gw.data} run={run} refresh={gw.refresh} />
      <TailscaleSeccion ts={ts.data} refresh={ts.refresh} />
      <MovilSeccion ts={ts.data} problema={est.data?.equipo?.problema ?? null} refresh={ts.refresh} />
      {log.data && log.data.lineas.length > 0 ? (
        <pre className="mono" style={{ maxHeight: 220, overflow: "auto", fontSize: 12, marginTop: 12 }}>{log.data.lineas.join("\n")}</pre>
      ) : null}
      {found.data && found.data.encontrados.length > 0 ? (
        <div style={{ marginTop: 12 }}>
          {found.data.encontrados.map((f) => (
            <button
              key={f.ruta}
              className="btn"
              onClick={() => void run(() => api("/bot-local/importar", { method: "POST", body: { carpeta: f.ruta }, timeoutMs: SLOW_TIMEOUT_MS }), `Traído desde ${f.ruta} (el origen no se toca).`)}
            >
              Traer mi bot de {f.ruta}
            </button>
          ))}
        </div>
      ) : null}
    </Card>
  );
}

type Run = (fn: () => Promise<unknown>, ok: string) => Promise<void>;

function GatewaySeccion({ gw, run, refresh }: { gw: Gateway | null; run: Run; refresh: () => void }) {
  const api = useApiClient();
  const [usuario, setUsuario] = useState("");
  const [password, setPassword] = useState("");
  if (!gw) return null;
  const falta = !gw.usuario_guardado || !gw.password_guardada;
  const accion = (a: string) => run(() => api(`/bot-local/gateway/${a}`, { method: "POST", timeoutMs: SLOW_TIMEOUT_MS }), `IB Gateway: ${a} enviado.`).then(refresh);
  return (
    <section style={{ marginTop: 16 }}>
      <h4 style={{ margin: "0 0 6px" }}>IB Gateway (paper)</h4>
      <p>
        Estado: <strong>{gw.instalado ? processState(gw.estado) : "no instalado"}</strong>{" "}
        <span className="muted">
          {gw.version ? `versión ${gw.version} · ` : ""}puerto {gw.puerto} {gw.puerto_abierto ? "abierto" : "cerrado"} · IBC {gw.ibc_listo ? "listo" : "sin descargar"}
          {gw.configurado ? " · configurado" : ""}
        </span>
      </p>
      {!gw.instalado ? (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <InstalarBoton
              programa="gateway"
              etiqueta="Instalar IB Gateway"
              onListo={() => {
                refresh();
                // Encadena «Preparar IBC» si ya hay usuario y contraseña guardados.
                if (gw.usuario_guardado && gw.password_guardada) {
                  void run(() => api("/bot-local/gateway/preparar", { method: "POST", body: {}, timeoutMs: SLOW_TIMEOUT_MS }), "IB Gateway instalado e IBC preparado.").then(refresh);
                }
              }}
            />
            <button className="btn" onClick={() => abrirEnlace(gw.url_descarga)}>Abrir la descarga de IBKR (a mano)</button>
          </div>
          <ol className="muted">
            {gw.pasos.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ol>
        </>
      ) : null}
      {gw.instalado && falta ? (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "8px 0" }}>
          <input className="input" aria-label="Usuario de IBKR paper" placeholder="Usuario IBKR paper" value={usuario} onChange={(e) => setUsuario(e.target.value)} autoComplete="off" />
          <input className="input" aria-label="Contraseña de IBKR" type="password" placeholder="Contraseña" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="off" />
        </div>
      ) : null}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button
          className="btn"
          disabled={!gw.instalado}
          onClick={() =>
            void run(
              () =>
                api("/bot-local/gateway/preparar", {
                  method: "POST",
                  body: { usuario: usuario || null, password: password || null },
                  timeoutMs: SLOW_TIMEOUT_MS,
                }),
              "IBC preparado.",
            ).then(() => {
              setPassword("");
              refresh();
            })
          }
        >
          Preparar IBC
        </button>
        <button className="btn primary" disabled={!gw.configurado} onClick={() => void accion("arrancar")}>Arrancar Gateway</button>
        <button className="btn" onClick={() => void accion("parar")}>Parar Gateway</button>
      </div>
      <p className="muted" style={{ fontSize: 12 }}>{gw.aviso_2fa}</p>
    </section>
  );
}

function TailscaleSeccion({ ts, refresh }: { ts: Tailscale | null; refresh: () => void }) {
  const [copiado, setCopiado] = useState(false);
  if (!ts) return null;
  const copiar = () => {
    if (!ts.direccion) return;
    void navigator.clipboard?.writeText(ts.direccion).then(() => setCopiado(true));
  };
  const invitar = () => {
    sessionStorage.setItem("equipo-tab", "invitar");
    window.dispatchEvent(new CustomEvent("ai-trader-ir", { detail: "equipo" }));
  };
  return (
    <section style={{ marginTop: 16 }}>
      <h4 style={{ margin: "0 0 6px" }}>Tailscale (para tus compañeros)</h4>
      <p>
        Estado: <strong>{!ts.instalado ? "no instalado" : ts.sesion ? "conectado" : (ts.estado ?? "sin sesión")}</strong>{" "}
        <span className="muted">{ts.ayuda}</span>
      </p>
      {!ts.instalado ? (
        <ol className="muted">
          {ts.pasos.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ol>
      ) : null}
      {ts.direccion ? (
        <p>
          Dirección del bot para compañeros: <code className="mono">{ts.direccion}</code>
        </p>
      ) : null}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {!ts.instalado ? <InstalarBoton programa="tailscale" etiqueta="Instalar Tailscale" onListo={refresh} /> : null}
        {!ts.instalado ? <button className="btn" onClick={() => abrirEnlace(ts.url_descarga)}>Abrir la descarga de Tailscale (a mano)</button> : null}
        <button className="btn" onClick={refresh}>Comprobar otra vez</button>
        {ts.direccion ? <button className="btn" onClick={copiar}>{copiado ? "Copiada" : "Copiar dirección"}</button> : null}
        <button className="btn" onClick={invitar}>Invitar a un compañero (Equipo → Invitar)</button>
      </div>
    </section>
  );
}

const CODIGO_KEY = "ai-trader.codigo-movil";

/**
 * «En tu móvil»: un botón deja lista la app para el iPhone (crea el acceso si no lo había, abre el panel solo a la red
 * de Tailscale y da un código de un solo uso) y enseña los pasos con la dirección ya puesta.
 */
function MovilSeccion({ ts, problema, refresh }: { ts: Tailscale | null; problema: string | null; refresh: () => void }) {
  const { settings, update } = useSettings();
  const [codigo, setCodigo] = useState<string | null>(() => sessionStorage.getItem(CODIGO_KEY));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!ts) return null;

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
      refresh();
    }
  };
  const conectar = () =>
    run(async () => {
      const equipo = await apiRequest<TeamState>(settings, "/equipo/estado");
      if (!equipo.hay_equipo) {
        // Sin usuarios no se abre nada a la red. El primero es este ordenador, que guarda su propio acceso.
        const yo = await apiRequest<TeamJoined>(settings, "/equipo/crear", {
          method: "POST",
          body: { nombre_equipo: "AI Trader", usuario: settings.user.trim().toLowerCase() || "ordenador" },
        });
        const acceso = { token: yo.token, user: yo.usuario };
        update(acceso); // lo primero: sin él, el resto de la app se queda fuera en cuanto existe el equipo
        await activar({ ...settings, ...acceso });
        return;
      }
      await activar(settings);
    });
  const activar = async (actual: typeof settings) => {
    const inv = await apiRequest<Invite>(actual, "/equipo/invitaciones", { method: "POST" });
    await apiRequest(actual, "/bot-local/config", { method: "PUT", body: { panel_equipo: true } });
    sessionStorage.setItem(CODIGO_KEY, inv.codigo);
    setCodigo(inv.codigo);
  };
  const apagar = () =>
    run(async () => {
      await apiRequest(settings, "/bot-local/config", { method: "PUT", body: { panel_equipo: false } });
      sessionStorage.removeItem(CODIGO_KEY);
      setCodigo(null);
    });

  return (
    <section style={{ marginTop: 16 }}>
      <h4 style={{ margin: "0 0 6px" }}>En tu móvil</h4>
      <p>
        {ts.escuchando_equipo ? (
          <><strong>Activado.</strong> <span className="muted">Se abre solo desde tus aparatos de Tailscale, estés donde estés.</span></>
        ) : ts.panel_equipo ? (
          <><strong>Activándose…</strong> <span className="muted">{problema} Se reintenta solo cada 30 segundos.</span></>
        ) : (
          <span className="muted">Usa AI Trader desde el iPhone, también fuera de casa. Nada queda abierto a internet.</span>
        )}
      </p>
      {codigo && ts.direccion ? (
        <ol style={{ paddingLeft: 20, lineHeight: 1.7 }}>
          <li>En el iPhone, instala <strong>Tailscale</strong>, entra con la misma cuenta que este ordenador y actívalo.</li>
          <li>Abre en Safari <code className="mono">{ts.direccion}</code></li>
          <li>Pulsa Compartir y «Añadir a pantalla de inicio», y abre AI Trader desde ese icono.</li>
          <li>Escribe el código <strong className="mono">{showCode(codigo)}</strong> y un nombre, por ejemplo «iphone».</li>
        </ol>
      ) : null}
      {codigo ? (
        <p className="muted">El código vale una vez y caduca en 48 horas. Si Windows pregunta por el cortafuegos, permite el acceso.</p>
      ) : null}
      {error ? <p role="alert" style={{ color: "var(--bad-ink)" }}>{error}</p> : null}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button className="btn primary" disabled={busy || !ts.sesion || settings.demo} onClick={() => void conectar()}>
          {ts.panel_equipo ? "Conectar otro móvil" : "Conectar mi móvil"}
        </button>
        {ts.panel_equipo ? <button className="btn" disabled={busy} onClick={() => void apagar()}>Desactivar</button> : null}
      </div>
      {!ts.sesion ? <p className="muted">Primero inicia sesión en Tailscale (arriba).</p> : null}
    </section>
  );
}

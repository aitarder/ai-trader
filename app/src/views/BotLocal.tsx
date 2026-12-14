import { useEffect, useState } from "react";
import { InstalarBoton, PasosBot } from "../components/PasosBot";
import { Card, Switch } from "../components/ui";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { abrirEnlace, autoarranqueActivo, enApp, ponerAutoarranque } from "../lib/tauri";

// S39: «Este ordenador es el bot». Motor vigilado por el servidor de la app (arrancar, parar, reiniciar, estado,
// registro) e importar el bot montado a mano. S41: arranque al iniciar sesión, IB Gateway (IBC) y Tailscale.

interface Estado {
  activo: boolean;
  config: { activo: boolean; mantener_despierto: boolean };
  motor: { estado: string; detalle: string; pid: number | null; mantener_despierto: { activo: boolean; metodo: string | null } };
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
}

export function BotLocal() {
  const api = useApiClient();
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
  const motor = (accion: string) => run(() => api(`/bot-local/motor/${accion}`, { method: "POST" }), `Motor: ${accion} enviado.`);
  const m = est.data?.motor;
  const gw = useResource<Gateway>("/bot-local/gateway", 5000);
  const ts = useResource<Tailscale>("/bot-local/tailscale", 15000);
  const [auto, setAuto] = useState<boolean | null>(null);
  useEffect(() => {
    void autoarranqueActivo().then(setAuto);
  }, []);

  return (
    <Card title="Este ordenador es el bot" subtitle="El motor corre dentro de la app: se vigila y se relanza solo, y el equipo no se duerme mientras opera">
      <p>
        Estado: <strong>{m ? m.estado : "…"}</strong> <span className="muted">{m?.detalle}</span>
      </p>
      <p className="muted">
        Evitar suspensión: {m?.mantener_despierto.activo ? `sí (${m.mantener_despierto.metodo})` : "no"}
      </p>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button className="btn primary" onClick={() => void motor("arrancar")}>Arrancar</button>
        <button className="btn" onClick={() => void motor("parar")}>Parar</button>
        <button className="btn" onClick={() => void motor("reiniciar")}>Reiniciar</button>
        <button
          className="btn"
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
      {log.data && log.data.lineas.length > 0 ? (
        <pre className="mono" style={{ maxHeight: 220, overflow: "auto", fontSize: 12, marginTop: 12 }}>{log.data.lineas.join("\n")}</pre>
      ) : null}
      {found.data && found.data.encontrados.length > 0 ? (
        <div style={{ marginTop: 12 }}>
          {found.data.encontrados.map((f) => (
            <button
              key={f.ruta}
              className="btn"
              onClick={() => void run(() => api("/bot-local/importar", { method: "POST", body: { carpeta: f.ruta } }), `Traído desde ${f.ruta} (el origen no se toca).`)}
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
  const accion = (a: string) => run(() => api(`/bot-local/gateway/${a}`, { method: "POST" }), `IB Gateway: ${a} enviado.`).then(refresh);
  return (
    <section style={{ marginTop: 16 }}>
      <h4 style={{ margin: "0 0 6px" }}>IB Gateway (paper)</h4>
      <p>
        Estado: <strong>{gw.instalado ? gw.estado : "no instalado"}</strong>{" "}
        <span className="muted">
          {gw.version ? `versión ${gw.version} · ` : ""}puerto {gw.puerto} {gw.puerto_abierto ? "abierto" : "cerrado"} · IBC {gw.ibc_listo ? "listo" : "sin descargar"}
          {gw.configurado ? " · configurado" : ""}
        </span>
      </p>
      {!gw.instalado ? (
        <>
          <InstalarBoton
            programa="gateway"
            etiqueta="Instalar IB Gateway"
            onListo={() => {
              refresh();
              // Encadena «Preparar IBC» si ya hay usuario y contraseña guardados.
              if (gw.usuario_guardado && gw.password_guardada) {
                void run(() => api("/bot-local/gateway/preparar", { method: "POST", body: {} }), "IB Gateway instalado e IBC preparado.").then(refresh);
              }
            }}
          />
          <button className="btn" onClick={() => abrirEnlace(gw.url_descarga)}>Abrir la descarga de IBKR (a mano)</button>
          <ol className="muted">
            {gw.pasos.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ol>
        </>
      ) : null}
      {gw.instalado && falta ? (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "8px 0" }}>
          <input aria-label="Usuario de IBKR paper" placeholder="Usuario IBKR paper" value={usuario} onChange={(e) => setUsuario(e.target.value)} autoComplete="off" />
          <input aria-label="Contraseña de IBKR" type="password" placeholder="Contraseña" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="off" />
        </div>
      ) : null}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button
          className="btn"
          disabled={!gw.instalado}
          onClick={() =>
            void run(
              () => api("/bot-local/gateway/preparar", { method: "POST", body: { usuario: usuario || null, password: password || null } }),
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

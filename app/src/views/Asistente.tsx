import { BuscarBot } from "../components/BuscarBot";
import { useEffect, useState } from "react";
import { PasosBot } from "../components/PasosBot";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, Segmented } from "../components/ui";
import { ApiError, PING_TIMEOUT_MS, apiRequest, useApiClient, useResource } from "../lib/api";
import { DEFAULT_API_URL, cleanApiUrl, isLocalApi, useSettings, type Settings } from "../lib/settings";
import { writeStored } from "../lib/storage";

// Asistente de conexión (S26): cuenta del equipo, dónde corre el bot, IBKR paper, IA y fuentes de datos.
// Las claves viajan una sola vez al servidor local (que las guarda en el llavero) y no se muestran ni se guardan aquí.

export const ASISTENTE_OMITIDO_KEY = "ai-trader.asistente.omitido";

export interface EstadoConexiones {
  completo: boolean;
  faltan: string[];
  secretos?: Record<string, boolean>;
}

interface Conexiones {
  ibkr_host: string;
  ibkr_puerto: number;
  ibkr_cuenta: string;
  ia: "claude" | "ollama";
  ollama_url: string;
  bot_donde: "" | "local" | "equipo";
}

/** Lo que se ha tocado y aún no se ha guardado. El puerto, tal como se escribe. */
type Cambios = Partial<Omit<Conexiones, "ibkr_puerto">> & { ibkr_puerto?: string };

type Prueba = { ok: boolean; mensaje: string };
type Paso = 0 | 1 | 2 | 3 | 4 | 5;
const TITULOS = ["Bienvenida", "Dónde corre el bot", "IBKR (paper)", "Inteligencia artificial", "Datos", "Listo"];

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : String(e);
}

export function Asistente({ onClose }: { onClose: () => void }) {
  const api = useApiClient();
  const { settings, update } = useSettings();
  const [paso, setPaso] = useState<Paso>(0);
  // Se parte de lo guardado y solo se manda lo que se toque: partiendo de los valores de fábrica, volver a abrir el
  // asistente cambiaba el puerto del Gateway (4002) por el de TWS y borraba la cuenta.
  const leido = useResource<Conexiones>("/conexiones");
  const [guardado, setGuardado] = useState<Conexiones | null>(null);
  useEffect(() => setGuardado(leido.data), [leido.data]);
  const [cambios, setCambios] = useState<Cambios>({});
  const con = guardado && { ...guardado, ibkr_puerto: String(guardado.ibkr_puerto), ...cambios };
  const [ibkrPass, setIbkrPass] = useState("");
  const [claveIa, setClaveIa] = useState("");
  const [finnhub, setFinnhub] = useState("");
  const [alpha, setAlpha] = useState("");
  const [pruebas, setPruebas] = useState<Record<string, Prueba>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const aqui = isLocalApi(settings.apiUrl); // ¿la app usa el servidor de este ordenador, o el de otro?
  const [tokenLocal] = useState(aqui ? settings.token : "");
  const local: Settings = { ...settings, demo: false, ...(aqui ? {} : { apiUrl: DEFAULT_API_URL, token: tokenLocal }) };
  const hayLocal = isLocalApi(local.apiUrl); // en el navegador del móvil no hay «este ordenador»
  const [donde, setDonde] = useState<"local" | "equipo">(aqui ? "local" : "equipo");
  const [url, setUrl] = useState(aqui ? "" : settings.apiUrl);
  const [token, setToken] = useState(aqui ? "" : settings.token);
  const [codigo, setCodigo] = useState("");
  const [usuario, setUsuario] = useState(settings.user);
  const [unido, setUnido] = useState<string | null>(null);

  const set = <K extends keyof Cambios>(k: K, v: Cambios[K]) => setCambios((c) => ({ ...c, [k]: v }));
  const volverAqui = () => update({ apiUrl: local.apiUrl, token: local.token, demo: false });

  const guardarSecreto = async (nombre: string, valor: string) => {
    if (!valor.trim()) return;
    const r = await api<{ guardado: boolean; donde: string; aviso?: string }>("/conexiones/secretos", {
      method: "PUT",
      body: { nombre, valor: valor.trim() },
    });
    if (r.aviso) setError(r.aviso);
  };

  /** Guarda lo escrito en el paso y llama a «probar». El resultado se enseña con tick verde o aviso. */
  const probar = async (que: string, antes: () => Promise<void>) => {
    setBusy(que);
    setError(null);
    try {
      await antes();
      const r = await api<Prueba>(`/conexiones/probar/${que}`, { method: "POST" });
      setPruebas((p) => ({ ...p, [que]: r }));
    } catch (e) {
      setPruebas((p) => ({ ...p, [que]: { ok: false, mensaje: errorText(e) } }));
    } finally {
      setBusy(null);
    }
  };

  const guardarCambios = async () => {
    if (Object.keys(cambios).length === 0) return;
    const { ibkr_puerto: puerto, ...resto } = cambios;
    if (puerto === "") throw new ApiError("peticion", "Escribe el puerto de IBKR: 4002 (IB Gateway) o 7497 (TWS).");
    const body = puerto === undefined ? resto : { ...resto, ibkr_puerto: Number(puerto) };
    setGuardado(await api<Conexiones>("/conexiones", { method: "PUT", body }));
    setCambios({});
  };

  const unirse = async () => {
    setBusy("unirse");
    setError(null);
    const servidor = cleanApiUrl(url);
    try {
      const r = await apiRequest<{ token: string; usuario: string }>(
        { ...settings, apiUrl: servidor, token: "", demo: false },
        "/equipo/unirse",
        { method: "POST", body: { codigo: codigo.trim(), usuario: usuario.trim() } },
      );
      update({ apiUrl: servidor, token: r.token, user: r.usuario, demo: false });
      setUrl(servidor);
      setToken(r.token);
      setUnido(r.usuario);
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 404
          ? "Este servidor aún no admite códigos de invitación. Pide a tu compañero su dirección y su token y pégalos abajo."
          : errorText(e),
      );
    } finally {
      setBusy(null);
    }
  };

  const siguiente = async () => {
    setError(null);
    if (paso === 1) {
      // «Dónde corre el bot» se apunta en este ordenador (para no volver a preguntarlo), nunca en el del equipo.
      const apuntar = () => apiRequest(local, "/conexiones", { method: "PUT", body: { bot_donde: donde } });
      if (donde === "equipo") {
        const servidor = cleanApiUrl(url);
        if (!servidor) {
          setError("Escribe la dirección del servidor del equipo o búscalo en Tailscale.");
          return;
        }
        // Sin un token que le valga, la app pasaría a la pantalla de acceso y este asistente volvería a empezar.
        setBusy("siguiente");
        const conToken = { ...settings, apiUrl: servidor, token: token.trim(), demo: false };
        const fuera = await apiRequest(conToken, "/estado", { timeoutMs: PING_TIMEOUT_MS }).then(
          () => false,
          (e) => e instanceof ApiError && e.kind === "token",
        );
        setBusy(null);
        if (fuera) {
          setError("Ese servidor pide tu token: pégalo aquí o únete con un código de invitación.");
          return;
        }
        if (hayLocal) void apuntar().catch(() => undefined); // si aquí no hay servidor en marcha, no hace falta
        update({ apiUrl: servidor, token: token.trim(), user: usuario.trim() || settings.user, demo: false });
        setPaso(5); // IBKR y la IA ya están configurados en el ordenador del equipo
        return;
      }
      try {
        await apuntar();
      } catch (e) {
        setError(errorText(e));
        return;
      }
      if (!aqui || settings.demo) volverAqui();
      leido.refresh(); // la guía de este paso ha podido cambiar el puerto
      setPaso(2);
      return;
    }
    if (paso === 2 || paso === 3) {
      try {
        await guardarCambios();
        if (paso === 2) await guardarSecreto("IBKR_PASSWORD", ibkrPass);
        if (paso === 3) await guardarSecreto("ANTHROPIC_API_KEY", claveIa);
      } catch (e) {
        setError(errorText(e));
        return;
      }
    }
    if (paso === 4) {
      try {
        await guardarSecreto("FINNHUB_API_KEY", finnhub);
        await guardarSecreto("ALPHAVANTAGE_API_KEY", alpha);
      } catch (e) {
        setError(errorText(e));
        return;
      }
    }
    setPaso((paso + 1) as Paso);
  };

  const cerrar = (omitir: boolean) => {
    if (omitir) writeStored(ASISTENTE_OMITIDO_KEY, "1");
    onClose();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, maxWidth: 720 }}>
      <ol className="muted" style={{ display: "flex", gap: 8, flexWrap: "wrap", listStyle: "none", padding: 0, margin: 0, fontSize: 12 }}>
        {TITULOS.map((t, i) => (
          <li key={t} style={{ fontWeight: i === paso ? 700 : 400 }} aria-current={i === paso ? "step" : undefined}>
            {i + 1}. {t}
            {i < TITULOS.length - 1 ? " ›" : ""}
          </li>
        ))}
      </ol>

      {paso === 0 && (
        <Card title="Te damos la bienvenida" subtitle="Vamos a conectar todo desde aquí, sin tocar archivos ni comandos">
          <p>
            En unos pasos dejarás configurado dónde corre el bot, tu cuenta paper de IBKR, la IA que explica las
            operaciones y las fuentes de datos gratuitas. Las claves se guardan cifradas en el llavero de tu sistema y
            nunca se muestran de vuelta. Todo se puede cambiar después en Ajustes.
          </p>
          <p className="muted">Solo operamos en paper (dinero ficticio): los puertos de cuenta real se rechazan.</p>
        </Card>
      )}

      {paso === 1 && (
        <Card title="¿Dónde corre el bot?" subtitle="Puedes cambiarlo cuando quieras">
          {hayLocal ? (
            <Segmented
              label="Dónde corre el bot"
              value={donde}
              onChange={(v) => setDonde(v)}
              options={[
                { value: "local", label: "Este ordenador" },
                { value: "equipo", label: "El del equipo" },
              ]}
            />
          ) : null}
          {donde === "local" && (!aqui || settings.demo) ? (
            <>
              <p className="muted">
                Ahora la app {settings.demo ? "está en modo demostración" : <>está conectada a <span className="mono">{settings.apiUrl}</span></>}.
                Para configurar el bot de este ordenador tiene que volver a él.
              </p>
              <button className="btn" onClick={volverAqui}>Usar este ordenador</button>
            </>
          ) : donde === "local" ? (
            <>
              <p className="muted">El bot y la API correrán aquí. Sigue estos pasos: la app detecta lo que ya tienes hecho.</p>
              <PasosBot />
            </>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 12 }}>
              <div className="field">
                <label htmlFor="as-url">Dirección del servidor del equipo</label>
                <input id="as-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} spellCheck={false} placeholder="http://100.x.y.z:8765" />
              </div>
              <BuscarBot onPick={setUrl} />
              <div className="form-row">
                <div className="field" style={{ flex: 1 }}>
                  <label htmlFor="as-user">Tu nombre</label>
                  <input id="as-user" className="input" value={usuario} onChange={(e) => setUsuario(e.target.value)} placeholder="carlos" />
                </div>
                <div className="field" style={{ flex: 1 }}>
                  <label htmlFor="as-code">Código de invitación</label>
                  <input id="as-code" className="input mono" value={codigo} onChange={(e) => setCodigo(e.target.value)} autoComplete="off" />
                </div>
              </div>
              <div className="form-row" style={{ alignItems: "center" }}>
                <button className="btn" disabled={busy !== null || !codigo.trim() || !usuario.trim() || !url.trim()} onClick={unirse}>
                  Unirme con el código
                </button>
                {unido ? <Tick prueba={{ ok: true, mensaje: `Unido como ${unido}.` }} /> : null}
              </div>
              <div className="field">
                <label htmlFor="as-token">…o pega tu token</label>
                <input id="as-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
              </div>
              <div className="form-row" style={{ alignItems: "center" }}>
                <button
                  className="btn"
                  disabled={busy !== null || !url.trim()}
                  onClick={() => {
                    setBusy("equipo");
                    apiRequest({ ...settings, apiUrl: cleanApiUrl(url), token: token.trim(), demo: false }, "/estado", { timeoutMs: PING_TIMEOUT_MS })
                      .then(() => setPruebas((p) => ({ ...p, equipo: { ok: true, mensaje: "El servidor del equipo responde." } })))
                      .catch((e) => setPruebas((p) => ({ ...p, equipo: { ok: false, mensaje: errorText(e) } })))
                      .finally(() => setBusy(null));
                  }}
                >
                  Probar conexión
                </button>
                <Tick prueba={pruebas.equipo} />
              </div>
            </div>
          )}
        </Card>
      )}

      {(paso === 2 || paso === 3) && !con ? (
        <Card>{leido.error ? <ErrorState error={leido.error} onRetry={leido.refresh} /> : <Empty title="Cargando…" />}</Card>
      ) : null}

      {paso === 2 && con && (
        <Card title="IBKR (cuenta paper)" subtitle="Abre TWS o IB Gateway en modo paper con la API activada">
          <div className="form-row">
            <div className="field" style={{ flex: 2 }}>
              <label htmlFor="as-host">Dirección</label>
              <input id="as-host" className="input mono" value={con.ibkr_host} onChange={(e) => set("ibkr_host", e.target.value)} />
            </div>
            <div className="field" style={{ flex: 1 }}>
              <label htmlFor="as-port">Puerto</label>
              <input id="as-port" className="input mono" inputMode="numeric" value={con.ibkr_puerto} onChange={(e) => set("ibkr_puerto", e.target.value.replace(/\D/g, ""))} />
              <span className="hint">7497 TWS paper · 4002 Gateway paper</span>
            </div>
            <div className="field" style={{ flex: 1 }}>
              <label htmlFor="as-acc">Cuenta paper</label>
              <input id="as-acc" className="input mono" value={con.ibkr_cuenta} onChange={(e) => set("ibkr_cuenta", e.target.value)} placeholder="DU1234567" />
            </div>
          </div>
          <div className="field" style={{ marginTop: 12 }}>
            <label htmlFor="as-ipass">Contraseña de IBKR (opcional, para el inicio de sesión automático)</label>
            <input id="as-ipass" className="input" type="password" value={ibkrPass} onChange={(e) => setIbkrPass(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="ibkr" busy={busy} prueba={pruebas.ibkr} onClick={() => probar("ibkr", async () => { await guardarCambios(); await guardarSecreto("IBKR_PASSWORD", ibkrPass); setIbkrPass(""); })} />
        </Card>
      )}

      {paso === 3 && con && (
        <Card title="Inteligencia artificial" subtitle="Explica y resume; nunca da órdenes de compra o venta">
          <Segmented
            label="Inteligencia artificial"
            value={con.ia}
            onChange={(v) => set("ia", v)}
            options={[
              { value: "claude", label: "Claude (Anthropic)" },
              { value: "ollama", label: "Ollama (en tu ordenador)" },
            ]}
          />
          {con.ia === "claude" ? (
            <>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="as-claude">Clave de Anthropic</label>
                <input id="as-claude" className="input" type="password" value={claveIa} onChange={(e) => setClaveIa(e.target.value)} autoComplete="off" placeholder="sk-ant-…" />
                <span className="hint">Si ya la guardaste antes, déjalo en blanco.</span>
              </div>
              <Probar que="claude" busy={busy} prueba={pruebas.claude} onClick={() => probar("claude", async () => { await guardarCambios(); await guardarSecreto("ANTHROPIC_API_KEY", claveIa); setClaveIa(""); })} />
            </>
          ) : (
            <>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="as-ollama">Dirección de Ollama</label>
                <input id="as-ollama" className="input mono" value={con.ollama_url} onChange={(e) => set("ollama_url", e.target.value)} />
              </div>
              <Probar que="ollama" busy={busy} prueba={pruebas.ollama} onClick={() => probar("ollama", guardarCambios)} />
            </>
          )}
        </Card>
      )}

      {paso === 4 && (
        <Card title="Datos gratuitos (opcionales)" subtitle="Noticias y calendario de resultados; puedes saltarte este paso">
          <div className="field">
            <label htmlFor="as-fin">Clave de Finnhub</label>
            <input id="as-fin" className="input" type="password" value={finnhub} onChange={(e) => setFinnhub(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="finnhub" busy={busy} prueba={pruebas.finnhub} onClick={() => probar("finnhub", () => guardarSecreto("FINNHUB_API_KEY", finnhub))} />
          <div className="field" style={{ marginTop: 16 }}>
            <label htmlFor="as-alpha">Clave de Alpha Vantage</label>
            <input id="as-alpha" className="input" type="password" value={alpha} onChange={(e) => setAlpha(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="alphavantage" busy={busy} prueba={pruebas.alphavantage} onClick={() => probar("alphavantage", () => guardarSecreto("ALPHAVANTAGE_API_KEY", alpha))} />
        </Card>
      )}

      {paso === 5 && (
        <Card title="Listo" subtitle="Todo queda guardado">
          <ul>
            <li>Bot: {donde === "local" ? "en este ordenador" : "en el ordenador del equipo"}</li>
            {donde === "local" ? <li>IBKR paper: {pruebas.ibkr?.ok ? "conectado" : "sin probar o sin respuesta"}</li> : null}
            {donde === "local" && con ? <li>IA: {con.ia === "claude" ? "Claude" : "Ollama"} {pruebas[con.ia]?.ok ? "(conectada)" : "(sin probar)"}</li> : null}
          </ul>
          <p className="muted">Puedes volver a abrir este asistente desde Ajustes. Reinicia la app para que el motor use los cambios.</p>
        </Card>
      )}

      {error ? <div className="banner offline" role="alert">{error}</div> : null}

      <div className="form-row" style={{ alignItems: "center" }}>
        {paso > 0 && paso < 5 ? (
          <button className="btn ghost" onClick={() => setPaso((paso - 1) as Paso)}>Atrás</button>
        ) : null}
        <span className="spacer" />
        {paso < 5 ? <button className="btn ghost" onClick={() => cerrar(true)}>Omitir por ahora</button> : null}
        {paso < 5 ? (
          <button className="btn primary" disabled={busy !== null} onClick={siguiente}>
            {paso === 0 ? "Empezar" : paso === 4 ? "Terminar" : "Siguiente"}
          </button>
        ) : (
          <button className="btn primary" onClick={() => cerrar(false)}>Empezar a usar la app</button>
        )}
      </div>
    </div>
  );
}

function Probar({ que, busy, prueba, onClick }: { que: string; busy: string | null; prueba?: Prueba; onClick: () => void }) {
  return (
    <div className="form-row" style={{ alignItems: "center", marginTop: 12 }}>
      <button className="btn" disabled={busy !== null} onClick={onClick}>
        {busy === que ? "Probando…" : "Probar conexión"}
      </button>
      <Tick prueba={prueba} />
    </div>
  );
}

function Tick({ prueba }: { prueba?: Prueba }) {
  if (!prueba) return null;
  return (
    <span className={`pill ${prueba.ok ? "good" : "bad"}`} role="status">
      <Icon name={prueba.ok ? "check" : "x"} size={12} /> {prueba.mensaje}
    </span>
  );
}
